"""ربات «سیگنال محتاط BTC» — خرید BTC فقط وقتی چهار فیلتر کیفیتی برقرار باشند.

قاعده (شکارچی روش id=e4eeca06e0-btc-prudential-signal):
  ورود (همه‌ی چهار شرط باید درست باشند):
    ۱. بسته‌شدن روز بالای SMA200
    ۲. RSI14 >= 40 (نه اشباع فروش افراطی)
    ۳. بسته‌شدن امروز از ۷ روز پیش بالاتر است (مومنتوم مثبت کوتاه‌مدت)
    ۴. حجم معامله بالای SMA20 حجم (فعالیت بازار بالاتر از حد معمول)
    + شرط اضافی: دو کندل پشت‌سرهم زیر SMA50 نباشند (فیلتر خروج اولویت دارد)
  خروج: دو بسته‌شدن روزانه‌ی پشت‌سرهم زیر SMA50
وضعیت در datastore/btc_prudential/state.json؛ لاگ در datastore/btc_prudential/log.jsonl.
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
STATE = os.path.join(STORE, 'btc_prudential', 'state.json')
ENDPOINT = (os.getenv('ALPACA_ENDPOINT') or 'https://paper-api.alpaca.markets/v2').rstrip('/')
if not ENDPOINT.endswith('/v2'):
    ENDPOINT += '/v2'
DATA = 'https://data.alpaca.markets/v1beta3/crypto/us/bars'
H = {'APCA-API-KEY-ID': os.getenv('ALPACA_KEY', ''), 'APCA-API-SECRET-KEY': os.getenv('ALPACA_SECRET', '')}
DRY = os.getenv('DRY_RUN', 'false').lower() == 'true'
SLEEVE = 'btc_prudential'


def load_rules(path=os.path.join(ROOT, 'rules', 'btc_prudential_bot.yaml')):
    r = yaml.safe_load(open(path, encoding='utf-8'))
    if not (0 < r['capital_usd'] <= 20000 and 0 < r['rsi_min'] < 100):
        raise ValueError('btc_prudential rules out of range')
    return r


# ---- منطق خالص (قابل آزمون) ----

def compute_sma(values, n):
    s = pd.Series(values, dtype=float)
    return list(s.rolling(n).mean())


def compute_rsi(closes, n=14):
    s = pd.Series(closes, dtype=float)
    delta = s.diff()
    gain = delta.clip(lower=0).ewm(alpha=1/n, adjust=False).mean()
    loss = (-delta.clip(upper=0)).ewm(alpha=1/n, adjust=False).mean()
    rs = gain / loss
    rsi = 100 - 100 / (1 + rs)
    return list(rsi)


def indicators(closes, volumes, sma50_n=50, sma200_n=200, rsi_n=14, vol_n=20):
    sma50 = compute_sma(closes, sma50_n)
    sma200 = compute_sma(closes, sma200_n)
    rsi = compute_rsi(closes, rsi_n)
    vol_ma = compute_sma(volumes, vol_n)
    return {
        'close': closes[-1],
        'close_7ago': closes[-8] if len(closes) >= 8 else closes[0],
        'sma50': sma50[-1],
        'sma200': sma200[-1],
        'rsi': rsi[-1],
        'volume': volumes[-1],
        'vol_ma20': vol_ma[-1],
        # کندل دیروز هم برای بررسی دو-بسته-شدن زیر SMA50
        'close_p1': closes[-2] if len(closes) >= 2 else closes[-1],
        'sma50_p1': sma50[-2] if len(sma50) >= 2 else sma50[-1],
    }


def entry_ok(ind, rules):
    """همه‌ی فیلترهای ورود باید برقرار باشند."""
    two_below_sma50 = (ind['close'] < ind['sma50'] and ind['close_p1'] < ind['sma50_p1'])
    if two_below_sma50:
        return False, 'دو کندل زیر SMA50 → خروج اولویت دارد'
    if ind['close'] <= ind['sma200']:
        return False, f"زیر SMA200 ({ind['sma200']:,.0f})"
    if ind['rsi'] < rules['rsi_min']:
        return False, f"RSI {ind['rsi']:.1f} < {rules['rsi_min']}"
    if ind['close'] <= ind['close_7ago']:
        return False, f"مومنتوم ۷ روزه منفی ({ind['close']:.0f} <= {ind['close_7ago']:.0f})"
    if ind['volume'] <= ind['vol_ma20']:
        return False, f"حجم ({ind['volume']:.0f}) زیر میانگین ۲۰ روزه ({ind['vol_ma20']:.0f})"
    return True, 'همه‌ی فیلترها برقرار'


def exit_ok(ind):
    """خروج: دو کندل پشت‌سرهم زیر SMA50."""
    return ind['close'] < ind['sma50'] and ind['close_p1'] < ind['sma50_p1']


# ---- توابع I/O ----

def daily_bars(days=250):
    """داده از Alpaca crypto (با حجم)؛ اگر نشد Yahoo."""
    try:
        start = (dt.datetime.now(dt.timezone.utc) - dt.timedelta(days=days)).strftime('%Y-%m-%dT00:00:00Z')
        r = requests.get(DATA, headers=H, timeout=30,
                         params={'symbols': 'BTC/USD', 'timeframe': '1Day', 'start': start, 'limit': 1000})
        r.raise_for_status()
        bars = r.json()['bars']['BTC/USD']
        today = dt.datetime.now(dt.timezone.utc).date()
        full = [b for b in bars if dt.date.fromisoformat(b['t'][:10]) < today]
        if len(full) >= 210:
            return ([b['t'][:10] for b in full],
                    [float(b['c']) for b in full],
                    [float(b['v']) for b in full])
    except Exception as e:
        print('alpaca failed, using yahoo:', e, file=sys.stderr)
    df = yf.download('BTC-USD', period=f'{days}d', interval='1d', progress=False, auto_adjust=True)
    if isinstance(df.columns, pd.MultiIndex):
        df.columns = df.columns.get_level_values(0)
    df = df.dropna()
    today = dt.date.today()
    df = df[df.index.date < today]
    return (list(df.index.strftime('%Y-%m-%d')),
            list(float(v) for v in df['Close'].values),
            list(float(v) for v in df['Volume'].values))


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
    dates, cl, vol = daily_bars()
    today = dates[-1]
    price = cl[-1]

    ind = indicators(cl, vol, rules['sma50_n'], rules['sma200_n'], rules['rsi_n'], rules['vol_sma_n'])
    can_enter, entry_msg = entry_ok(ind, rules)
    can_exit = exit_ok(ind)

    state = load_state()
    pos = alpaca_get('/positions')
    held = free_btc(sum(float(p['qty']) for p in pos if p['symbol'] in ('BTCUSD', 'BTC/USD')))

    action, reason, msg = None, '', None
    new_state = state.copy()

    if state.get('in_position') or held > 0:
        if can_exit:
            action = 'sell'
            reason = f'دو کندل زیر SMA50 ({ind["sma50"]:,.0f})'
        elif held <= 0:
            new_state = {'in_position': False, 'closed': today, 'reason': 'خارجی'}
    else:
        if can_enter and not can_exit:
            action = 'buy'
            reason = entry_msg

    log = {
        'date': today, 'price': round(price, 0),
        'sma50': round(ind['sma50'], 0), 'sma200': round(ind['sma200'], 0),
        'rsi': round(ind['rsi'], 1), 'vol_ratio': round(ind['volume'] / max(ind['vol_ma20'], 1), 2),
        'momentum7d_pct': round((ind['close'] / ind['close_7ago'] - 1) * 100, 2),
        'can_enter': can_enter, 'can_exit': can_exit,
        'action': action, 'reason': reason, 'held': held,
    }

    if action == 'buy':
        qty = round(rules['capital_usd'] / price, 6)
        coid = f'btcprud-{today}-buy'
        ok = True
        if not DRY:
            resp = alpaca_order('BTC/USD', 'buy', qty, coid)
            log['order'] = f'{resp.status_code} {resp.text[:120]}'
            ok = resp.status_code in (200, 201) or 'unique' in resp.text
        if ok:
            new_state = {'in_position': True, 'entry_price': price, 'entry_date': today,
                         'qty': qty, 'sleeve': SLEEVE}
            msg = (f'₿ <b>BTC سیگنال محتاط — خرید</b>\n'
                   f'همه‌ی فیلترها برقرار:\n'
                   f'• بالای SMA200 ({ind["sma200"]:,.0f})\n'
                   f'• RSI {ind["rsi"]:.1f} ≥ {rules["rsi_min"]}\n'
                   f'• مومنتوم ۷ روزه: {log["momentum7d_pct"]:+.1f}٪\n'
                   f'• حجم {log["vol_ratio"]:.1f}× میانگین\n'
                   f'خرید {qty} BTC حدود {price:,.0f}$ (حدود {qty*price:,.0f}$)'
                   + (' (آزمایشی)' if DRY else '') + '\n<i>حساب آزمایشی Alpaca</i>')

    elif action == 'sell':
        qty = round(held, 6) if held > 0 else state.get('qty', 0)
        coid = f'btcprud-{today}-sell'
        ok = True
        if not DRY and qty > 0:
            resp = alpaca_order('BTC/USD', 'sell', qty, coid)
            log['order'] = f'{resp.status_code} {resp.text[:120]}'
            ok = resp.status_code in (200, 201) or 'unique' in resp.text
        if ok:
            new_state = {'in_position': False, 'closed': today, 'reason': reason}
            entry_price = state.get('entry_price', price)
            pnl_pct = (price - entry_price) / entry_price * 100 if entry_price else 0
            msg = (f'₿ <b>BTC سیگنال محتاط — فروش</b>\n'
                   f'علت: {reason}\n'
                   f'قیمت {price:,.0f}$ زیر SMA50 ({ind["sma50"]:,.0f}) — دو روز پیاپی\n'
                   f'سود/زیان: {pnl_pct:+.2f}٪'
                   + (' (آزمایشی)' if DRY else '') + '\n<i>حساب آزمایشی Alpaca</i>')

    save_state(new_state)
    os.makedirs(os.path.join(STORE, 'btc_prudential'), exist_ok=True)
    with open(os.path.join(STORE, 'btc_prudential', 'log.jsonl'), 'a', encoding='utf-8') as f:
        f.write(json.dumps(log, ensure_ascii=False) + '\n')
    print(json.dumps(log, ensure_ascii=False))
    if msg:
        print(msg)
        tg(msg)
    return 0


if __name__ == '__main__':
    sys.exit(main())
