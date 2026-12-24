"""ربات «ترکیب روند»: ۵۰٪ بیت‌کوین + ۵۰٪ TQQQ با فیلتر روند (حساب آزمایشی Alpaca).

قواعد (rules/trend_combo.yaml):
  بیت‌کوین: ورود وقتی بسته‌شدن روزانه > SMA100 × 1.02، خروج وقتی < SMA100 × 0.98.
  TQQQ:      نگه‌داشتن وقتی QQQ بالای SMA200 بسته شود، وگرنه بیرون (نقد).
هر بخش حساب خودش را دارد (datastore/trend_combo/state.json): فقط مقدار خودش را می‌فروشد تا با
ربات‌های دیگرِ بیت‌کوین در همین حساب قاطی نشود. سود هر بخش در خودش دوباره سرمایه‌گذاری می‌شود.

MODE=daily (پیش‌فرض) → تصمیم و سفارش؛ MODE=weekly → گزارش هفتگی به تلگرام.
DRY_RUN=true → سفارشی ثبت نمی‌شود.
"""
import datetime as dt
import json
import os
import sys

import pandas as pd
import requests
import yaml

ROOT = os.path.dirname(os.path.abspath(__file__))
STORE = os.getenv('DATASTORE', 'datastore')
STATE_PATH = os.path.join(STORE, 'trend_combo', 'state.json')
ENDPOINT = (os.getenv('ALPACA_ENDPOINT') or 'https://paper-api.alpaca.markets/v2').rstrip('/')
if not ENDPOINT.endswith('/v2'):
    ENDPOINT += '/v2'
H = {'APCA-API-KEY-ID': os.getenv('ALPACA_KEY', ''), 'APCA-API-SECRET-KEY': os.getenv('ALPACA_SECRET', '')}
DRY = os.getenv('DRY_RUN', 'false').lower() == 'true'
KILL = os.getenv('KILL_SWITCH', 'false').lower() == 'true'


# ───────────── قواعد و سیگنال (توابع خالص، تست‌شده) ─────────────
def load_rules(path=os.path.join(ROOT, 'rules', 'trend_combo.yaml')):
    r = yaml.safe_load(open(path, encoding='utf-8'))
    assert 0 < r['capital_usd'] <= 50000, 'capital out of range'
    assert abs(r['btc']['weight'] + r['tqqq']['weight'] - 1) < 1e-9, 'weights must sum to 1'
    assert 20 <= r['btc']['sma_days'] <= 300 and 20 <= r['tqqq']['sma_days'] <= 300
    assert 0 <= r['btc']['band'] < 0.2
    return r


def band_signal(closes, n, band):
    """سیگنال با باند: ۱ بعد از بسته‌شدن بالای SMA×(1+band)، ۰ بعد از زیر SMA×(1−band)، بین دو باند = حالت قبلی.
    closes: pd.Series کندل‌های بسته‌شده (قدیمی → جدید). خروجی: (سیگنال، sma آخر)."""
    if len(closes) < n + 1:
        raise ValueError('not enough bars')
    sma = closes.rolling(n).mean()
    state = 0
    for c, m in zip(closes.values, sma.values):
        if m != m:      # NaN
            continue
        if c > m * (1 + band):
            state = 1
        elif c < m * (1 - band):
            state = 0
    return state, float(sma.iloc[-1])


def sma_signal(closes, n):
    if len(closes) < n:
        raise ValueError('not enough bars')
    sma = float(closes.iloc[-n:].mean())
    return (1 if closes.iloc[-1] > sma else 0), sma


def leg_action(sig, own_qty, cash, price, min_usd):
    """خروجی: ('buy', qty) | ('sell', qty) | (None, 0). کل سرمایه‌ی بخش وارد یا کل مقدار خودش خارج می‌شود."""
    if sig == 1 and own_qty * price < min_usd and cash >= min_usd:
        return 'buy', cash * 0.995 / price          # ۰.۵٪ حاشیه برای لغزش قیمت
    if sig == 0 and own_qty * price >= min_usd:
        return 'sell', own_qty
    return None, 0.0


# ───────────── داده ─────────────
def btc_closes(days=400):
    start = (dt.datetime.now(dt.timezone.utc) - dt.timedelta(days=days)).strftime('%Y-%m-%dT00:00:00Z')
    r = requests.get('https://data.alpaca.markets/v1beta3/crypto/us/bars', headers=H, timeout=30,
                     params={'symbols': 'BTC/USD', 'timeframe': '1Day', 'start': start, 'limit': 1000})
    r.raise_for_status()
    today = dt.datetime.now(dt.timezone.utc).date()
    bars = [b for b in r.json()['bars']['BTC/USD'] if dt.date.fromisoformat(b['t'][:10]) < today]
    return pd.Series([float(b['c']) for b in bars], index=pd.to_datetime([b['t'][:10] for b in bars]))


def stock_closes(sym, days=450):
    start = (dt.date.today() - dt.timedelta(days=days)).isoformat()
    try:
        sys.path.insert(0, ROOT)
        from engine import data as D
        s = D.daily_closes([sym], start=start)[sym].dropna()
        if len(s) > 50:
            return s, 'Alpaca'
    except Exception as e:
        print('alpaca stock data failed, using Yahoo:', e, file=sys.stderr)
    import yfinance as yf
    df = yf.download(sym, start=start, interval='1d', progress=False, auto_adjust=True)
    if isinstance(df.columns, pd.MultiIndex):
        df.columns = df.columns.get_level_values(0)
    return df['Close'].dropna(), 'Yahoo'


# ───────────── حساب ─────────────
def api(method, path, **kw):
    r = requests.request(method, ENDPOINT + path, headers=H, timeout=30, **kw)
    return r


def load_state(rules):
    if os.path.exists(STATE_PATH):
        return json.load(open(STATE_PATH, encoding='utf-8'))
    cap = rules['capital_usd']
    return {'legs': {'btc': {'qty': 0.0, 'cash': cap * rules['btc']['weight']},
                     'tqqq': {'qty': 0.0, 'cash': cap * rules['tqqq']['weight']}},
            'history': [], 'trades': []}


def save_state(st):
    os.makedirs(os.path.dirname(STATE_PATH), exist_ok=True)
    json.dump(st, open(STATE_PATH, 'w', encoding='utf-8'), ensure_ascii=False, indent=1)


def tg(text):
    tok = os.getenv('TELEGRAM_BOT_TOKEN', '')
    for c in [c.strip() for c in os.getenv('TELEGRAM_CHAT_ID', '').split(',') if c.strip() and c.strip() != 'none']:
        try:
            requests.post(f'https://api.telegram.org/bot{tok}/sendMessage', timeout=20,
                          data={'chat_id': c, 'text': text, 'parse_mode': 'HTML'})
        except Exception as e:
            print('telegram error', e, file=sys.stderr)


def submit(symbol, side, qty, coid, crypto):
    if crypto:
        q = f'{qty:.6f}'
        body = {'symbol': symbol, 'qty': q, 'side': side, 'type': 'market', 'time_in_force': 'gtc'}
    else:
        q = str(int(qty))
        body = {'symbol': symbol, 'qty': q, 'side': side, 'type': 'market', 'time_in_force': 'day'}
    if float(q) <= 0:
        return False, 'qty rounds to 0'
    body['client_order_id'] = coid
    if DRY:
        return True, 'dry_run'
    r = api('POST', '/orders', json=body)
    ok = r.status_code in (200, 201) or 'client_order_id must be unique' in r.text
    return ok, f'{r.status_code} {r.text[:160]}'


def leg_value(leg, price):
    return leg['qty'] * price + leg['cash']


# ───────────── اجرای روزانه ─────────────
def daily():
    rules, st = load_rules(), None
    st = load_state(rules)
    b, t = rules['btc'], rules['tqqq']

    bc = btc_closes()
    btc_sig, btc_sma = band_signal(bc, b['sma_days'], b['band'])
    btc_px = float(bc.iloc[-1])

    qqq, src = stock_closes(t['signal_symbol'])
    tq, _ = stock_closes(t['symbol'], days=30)
    tq_sig, qqq_sma = sma_signal(qqq, t['sma_days'])
    tq_px = float(tq.iloc[-1])

    legs = st['legs']
    notes = []
    for name, sig, px, sym, crypto in (('btc', btc_sig, btc_px, b['symbol'], True),
                                       ('tqqq', tq_sig, tq_px, t['symbol'], False)):
        leg = legs[name]
        side, qty = leg_action(sig, leg['qty'], leg['cash'], px, rules['min_trade_usd'])
        if not crypto:
            qty = int(qty)
        if side == 'buy' and KILL:
            notes.append(f'{sym}: خرید با کلید توقف مسدود شد ⛔')
            continue
        if side and qty > 0:
            coid = f"tc-{name}-{dt.date.today().isoformat()}-{side}"
            ok, resp = submit(sym, side, qty, coid, crypto)
            if ok:
                # حساب داخلی بخش با قیمت آخر به‌روز می‌شود (پر شدن واقعی نزدیک به همین قیمت است)
                if side == 'buy':
                    leg['qty'] += qty; leg['cash'] -= qty * px
                else:
                    leg['cash'] += qty * px; leg['qty'] = 0.0
                st['trades'].append({'date': dt.date.today().isoformat(), 'leg': name, 'side': side,
                                     'qty': round(qty, 6), 'price': round(px, 2), 'dry': DRY})
            act = 'خرید' if side == 'buy' else 'فروش'
            unit = 'بیت‌کوین' if crypto else 'سهم'
            q_txt = f'{qty:.6f}' if crypto else str(int(qty))
            notes.append(f"{act} {q_txt} {unit} {sym} حدود {qty * px:,.0f}$ " + ('✅' if ok else f'❌ {resp}'))

    vb, vt = leg_value(legs['btc'], btc_px), leg_value(legs['tqqq'], tq_px)
    total = vb + vt
    today = dt.date.today().isoformat()
    st['history'] = [h for h in st['history'] if h['date'] != today] + [
        {'date': today, 'total': round(total, 2), 'btc': round(vb, 2), 'tqqq': round(vt, 2),
         'btc_px': btc_px, 'qqq_px': float(qqq.iloc[-1])}]
    save_state(st)

    cap = rules['capital_usd']
    lines = [f"<b>🧭 ترکیب روند (BTC + TQQQ) — حساب آزمایشی</b> — {today}",
             f"₿ بیت‌کوین: <b>{btc_px:,.0f}$</b> | SMA{b['sma_days']}: {btc_sma:,.0f}$ ({(btc_px / btc_sma - 1) * 100:+.1f}٪) → "
             + ('<b>داخل 🟢</b>' if btc_sig else '<b>بیرون (نقد) 🛡</b>'),
             f"📈 QQQ: <b>{qqq.iloc[-1]:,.2f}</b> | SMA{t['sma_days']}: {qqq_sma:,.2f} ({(qqq.iloc[-1] / qqq_sma - 1) * 100:+.1f}٪) → TQQQ "
             + ('<b>داخل 🟢</b>' if tq_sig else '<b>بیرون (نقد) 🛡</b>'),
             'اقدام: ' + (' | '.join(notes) if notes else '<b>بدون تغییر</b>'),
             f"ارزش: بیت‌کوین {vb:,.0f}$ + TQQQ {vt:,.0f}$ = <b>{total:,.0f}$</b> ({(total / cap - 1) * 100:+.1f}٪ از شروع)",
             f"<i>قانون نسخه‌ی {rules['version']} | داده‌ی سهام: {src}" + (' | آزمایشی، بدون سفارش' if DRY else '') + '</i>']
    msg = '\n'.join(lines)
    print(msg)
    tg(msg)
    return 0


# ───────────── گزارش هفتگی ─────────────
def weekly():
    rules = load_rules()
    st = load_state(rules)
    h = st['history']
    if not h:
        tg('🧭 ترکیب روند: هنوز تاریخچه‌ای برای گزارش هفتگی ثبت نشده.')
        return 0
    last = h[-1]
    cut = (dt.date.fromisoformat(last['date']) - dt.timedelta(days=7)).isoformat()
    prev = ([x for x in h if x['date'] <= cut] or h[:1])[-1]
    cap = rules['capital_usd']
    wk = (last['total'] / prev['total'] - 1) * 100
    bb = (last['btc_px'] / prev['btc_px'] - 1) * 100
    qb = (last['qqq_px'] / prev['qqq_px'] - 1) * 100
    trades = [x for x in st['trades'] if x['date'] > prev['date']]
    lines = [f"<b>📊 گزارش هفتگی «ترکیب روند»</b> ({prev['date']} تا {last['date']})",
             f"بازده هفته: <b>{wk:+.2f}٪</b> | ارزش: <b>{last['total']:,.0f}$</b>",
             f"از شروع: <b>{(last['total'] / cap - 1) * 100:+.2f}٪</b> (سرمایه‌ی اولیه {cap:,.0f}$)",
             f"مقایسه هفته: بیت‌کوین {bb:+.2f}٪ | QQQ {qb:+.2f}٪",
             f"بخش‌ها: بیت‌کوین {last['btc']:,.0f}$ | TQQQ {last['tqqq']:,.0f}$",
             'معاملات هفته: ' + ('، '.join(f"{'خرید' if x['side'] == 'buy' else 'فروش'} {x['leg'].upper()} @ {x['price']:,.0f}$"
                                       for x in trades) if trades else 'بدون معامله'),
             '<i>انتظار واقع‌بینانه از بک‌تست: حدود ۲۰ تا ۳۰٪ در سال، با افت‌های ۳۰ تا ۴۵ درصدی</i>']
    msg = '\n'.join(lines)
    print(msg)
    tg(msg)
    return 0


if __name__ == '__main__':
    sys.exit(weekly() if os.getenv('MODE', 'daily') == 'weekly' else daily())
