"""ربات «BTC فاصله EMA 11/29» — نگه‌داشتن بیت‌کوین تا زمانی که EMA سریع بالاتر از EMA کند است.

قاعده (شکارچی روش id=0d0247425f-btc-ema11-29-spread):
  ورود: فاصله‌ی درصدی = (EMA11 − EMA29) / میانگین(EMA11, EMA29) × ۱۰۰ > ۰٫۱۵٪
        (EMA11 با شتاب بالاتر از EMA29 است → روند صعودی تأیید‌شده)
  خروج: همان فاصله < −۰٫۰۰۶٪
        (EMA11 به زیر EMA29 رسیده → روند نزولی)
  بدون اهرم، بدون فروش استقراضی، بدون حد ضرر (مطابق با ادعای اصلی).
وضعیت در datastore/btc_ema/state.json؛ لاگ در datastore/btc_ema/log.jsonl.
"""
import datetime as dt
import json
import os
import sys

import pandas as pd
import requests
import yaml
import yfinance as yf

from engine.reserved import free_btc

ROOT = os.path.dirname(os.path.abspath(__file__))
STORE = os.getenv('DATASTORE', 'datastore')
STATE = os.path.join(STORE, 'btc_ema', 'state.json')
ENDPOINT = (os.getenv('ALPACA_ENDPOINT') or 'https://paper-api.alpaca.markets/v2').rstrip('/')
if not ENDPOINT.endswith('/v2'):
    ENDPOINT += '/v2'
DATA = 'https://data.alpaca.markets/v1beta3/crypto/us/bars'
H = {'APCA-API-KEY-ID': os.getenv('ALPACA_KEY', ''), 'APCA-API-SECRET-KEY': os.getenv('ALPACA_SECRET', '')}
DRY = os.getenv('DRY_RUN', 'false').lower() == 'true'
SLEEVE = 'btc_ema_spread'


def load_rules(path=os.path.join(ROOT, 'rules', 'btc_ema_spread_bot.yaml')):
    r = yaml.safe_load(open(path, encoding='utf-8'))
    if not (0 < r['capital_usd'] <= 20000):
        raise ValueError('btc_ema rules out of range')
    return r


# ---- منطق خالص (قابل آزمون) ----

def ema_series(values, n):
    """محاسبه‌ی EMA روی یک لیست عددی. خروجی: لیست به همان اندازه (ابتدا NaN)."""
    s = pd.Series(values, dtype=float)
    return list(s.ewm(span=n, adjust=False).mean())


def spread_pct(ema11, ema29):
    """فاصله‌ی درصدی EMA11 نسبت به EMA29."""
    mid = (ema11 + ema29) / 2
    return (ema11 - ema29) / mid * 100 if mid != 0 else 0.0


def signal(closes, n1=11, n2=29, entry_thr=0.15, exit_thr=-0.006):
    """
    خروجی: (spread_last, in_signal)
    in_signal=True → در موقعیت بمان/وارد شو
    in_signal=False → خارج شو
    """
    if len(closes) < n2 + 5:
        raise ValueError('too few bars')
    e11 = ema_series(closes, n1)
    e29 = ema_series(closes, n2)
    sp = spread_pct(e11[-1], e29[-1])
    # ورود وقتی spread از زیر آستانه ورود گذشته؛ خروج وقتی از آستانه خروج پایین‌تر رفته
    in_signal = sp > exit_thr  # در موقعیت بمان اگر هنوز بالای آستانه‌ی خروج است
    return sp, e11[-1], e29[-1], in_signal


# ---- توابع I/O ----

def daily_closes(symbol='BTC/USD', days=90):
    """داده از Alpaca crypto؛ اگر نشد Yahoo."""
    try:
        start = (dt.datetime.now(dt.timezone.utc) - dt.timedelta(days=days)).strftime('%Y-%m-%dT00:00:00Z')
        r = requests.get(DATA, headers=H, timeout=30,
                         params={'symbols': symbol, 'timeframe': '1Day', 'start': start, 'limit': 1000})
        r.raise_for_status()
        bars = r.json()['bars'][symbol]
        today = dt.datetime.now(dt.timezone.utc).date()
        full = [b for b in bars if dt.date.fromisoformat(b['t'][:10]) < today]
        dates = [b['t'][:10] for b in full]
        closes = [float(b['c']) for b in full]
        if len(closes) >= 60:
            return dates, closes
    except Exception as e:
        print('alpaca failed, using yahoo:', e, file=sys.stderr)
    df = yf.download('BTC-USD', period=f'{days}d', interval='1d', progress=False, auto_adjust=True)
    if isinstance(df.columns, pd.MultiIndex):
        df.columns = df.columns.get_level_values(0)
    s = df['Close'].dropna()
    today = dt.date.today()
    s = s[s.index.date < today]
    return list(s.index.strftime('%Y-%m-%d')), list(float(v) for v in s.values)


def alpaca_get(path):
    r = requests.get(ENDPOINT + path, headers=H, timeout=30)
    r.raise_for_status()
    return r.json()


def alpaca_order(sym, side, qty, coid):
    return requests.post(ENDPOINT + '/orders', headers=H, timeout=30,
                         json={'symbol': sym, 'qty': str(qty), 'side': side,
                               'type': 'market', 'time_in_force': 'gtc',
                               'client_order_id': coid})


def load_state():
    try:
        return json.load(open(STATE, encoding='utf-8'))
    except (FileNotFoundError, json.JSONDecodeError):
        return {'in_position': False}


def save_state(s):
    os.makedirs(os.path.dirname(STATE), exist_ok=True)
    json.dump(s, open(STATE, 'w', encoding='utf-8'), ensure_ascii=False, indent=2)


def tg(text):
    tok = os.getenv('TELEGRAM_BOT_TOKEN', '')
    for c in [c.strip() for c in os.getenv('TELEGRAM_CHAT_ID', '').split(',') if c.strip() and c.strip() != 'none']:
        try:
            requests.post(f'https://api.telegram.org/bot{tok}/sendMessage', timeout=20,
                          data={'chat_id': c, 'text': text, 'parse_mode': 'HTML'})
        except Exception as e:
            print('telegram error', e, file=sys.stderr)


def main():
    rules = load_rules()
    dates, cl = daily_closes()
    today = dates[-1]
    price = cl[-1]

    sp, e11, e29, in_sig = signal(cl, rules['ema_fast'], rules['ema_slow'],
                                   rules['entry_threshold_pct'], rules['exit_threshold_pct'])

    state = load_state()
    pos = alpaca_get('/positions')
    held = free_btc(sum(float(p['qty']) for p in pos if p['symbol'] in ('BTCUSD', 'BTC/USD')))

    action, reason, msg = None, '', None
    new_state = state.copy()

    if state.get('in_position'):
        if not in_sig:
            action = 'sell'
            reason = f'فاصله EMA {sp:.4f}٪ — به زیر آستانه‌ی خروج ({rules["exit_threshold_pct"]}٪) رسید'
        elif held <= 0:
            # پوزیشن از راه دیگری بسته شده
            new_state = {'in_position': False, 'closed': today, 'reason': 'خارجی'}
    else:
        if sp > rules['entry_threshold_pct'] and held <= 0:
            action = 'buy'
            reason = f'فاصله EMA {sp:.4f}٪ > {rules["entry_threshold_pct"]}٪ (EMA{rules["ema_fast"]}={e11:,.0f} بالاتر از EMA{rules["ema_slow"]}={e29:,.0f})'

    log = {'date': today, 'price': round(price, 0), 'spread_pct': round(sp, 5),
           'ema11': round(e11, 0), 'ema29': round(e29, 0), 'in_signal': in_sig,
           'action': action, 'reason': reason, 'held': held}

    if action == 'buy':
        qty = round(rules['capital_usd'] / price, 6)
        coid = f'btcema-{today}-buy'
        ok = True
        if not DRY:
            resp = alpaca_order('BTC/USD', 'buy', qty, coid)
            log['order'] = f'{resp.status_code} {resp.text[:120]}'
            ok = resp.status_code in (200, 201) or 'unique' in resp.text
        if ok:
            new_state = {'in_position': True, 'entry_price': price, 'entry_date': today,
                         'qty': qty, 'sleeve': SLEEVE}
            msg = (f'₿ <b>BTC EMA 11/29 — خرید (روند صعودی تأیید‌شده)</b>\n'
                   f'علت: {reason}\n'
                   f'خرید {qty} BTC حدود {price:,.0f}$ (حدود {qty*price:,.0f}$)'
                   + (' (آزمایشی)' if DRY else '') + '\n<i>حساب آزمایشی Alpaca</i>')

    elif action == 'sell':
        qty = round(held, 6) if held > 0 else state.get('qty', 0)
        coid = f'btcema-{today}-sell'
        ok = True
        if not DRY and qty > 0:
            resp = alpaca_order('BTC/USD', 'sell', qty, coid)
            log['order'] = f'{resp.status_code} {resp.text[:120]}'
            ok = resp.status_code in (200, 201) or 'unique' in resp.text
        if ok:
            new_state = {'in_position': False, 'closed': today, 'reason': reason}
            entry_price = state.get('entry_price', price)
            pnl_pct = (price - entry_price) / entry_price * 100 if entry_price else 0
            msg = (f'₿ <b>BTC EMA 11/29 — فروش (روند ضعیف شد)</b>\n'
                   f'علت: {reason}\n'
                   f'فروش {qty} BTC حدود {price:,.0f}$ | سود/زیان: {pnl_pct:+.2f}٪'
                   + (' (آزمایشی)' if DRY else '') + '\n<i>حساب آزمایشی Alpaca</i>')

    save_state(new_state)
    os.makedirs(os.path.join(STORE, 'btc_ema'), exist_ok=True)
    with open(os.path.join(STORE, 'btc_ema', 'log.jsonl'), 'a', encoding='utf-8') as f:
        f.write(json.dumps(log, ensure_ascii=False) + '\n')
    print(json.dumps(log, ensure_ascii=False))
    if msg:
        print(msg)
        tg(msg)
    return 0


if __name__ == '__main__':
    sys.exit(main())
