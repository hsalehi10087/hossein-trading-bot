"""ربات «EMA9 روزانه‌ی سهام فناوری» — خرید وقتی کندل روزانه بالای EMA9 بسته می‌شود؛
فروش وقتی دو کندل پشت‌سرهم زیر EMA9 بسته شوند.

قاعده (شکارچی روش id=17e3424e9b-ema9-daily-close-2-below):
  نمادها: ۱۵ سهام و ETF فناوری (NVDA, MU, LRCX, MRVL, INTC, GOOGL, AVGO, KLAC, AMAT, ARM, TSM, STX, QQQ, SMH, SOXX)
  ورود: کندل روزانه بالای EMA9 بسته شود (در حالی که بیرون از موقعیت هستیم)
  خروج: دو کندل روزانه‌ی پشت‌سرهم زیر EMA9 بسته شوند
  هر نماد مستقل؛ سرمایه مساوی تقسیم می‌شود.
وضعیت در datastore/tech_ema9/state.json؛ لاگ در datastore/tech_ema9/log.jsonl.
"""
import datetime as dt
import json
import os
import sys

import pandas as pd
import requests
import yaml
import yfinance as yf

ROOT = os.path.dirname(os.path.abspath(__file__))
STORE = os.getenv('DATASTORE', 'datastore')
STATE = os.path.join(STORE, 'tech_ema9', 'state.json')
ENDPOINT = (os.getenv('ALPACA_ENDPOINT') or 'https://paper-api.alpaca.markets/v2').rstrip('/')
if not ENDPOINT.endswith('/v2'):
    ENDPOINT += '/v2'
H = {'APCA-API-KEY-ID': os.getenv('ALPACA_KEY', ''), 'APCA-API-SECRET-KEY': os.getenv('ALPACA_SECRET', '')}
DRY = os.getenv('DRY_RUN', 'false').lower() == 'true'
SLEEVE = 'tech_ema9'


def load_rules(path=os.path.join(ROOT, 'rules', 'tech_ema9_bot.yaml')):
    r = yaml.safe_load(open(path, encoding='utf-8'))
    if not (0 < r['per_symbol_usd'] <= 5000 and r['ema_n'] > 0):
        raise ValueError('tech_ema9 rules out of range')
    return r


# ---- منطق خالص (قابل آزمون) ----

def compute_ema9(closes, n):
    s = pd.Series(closes, dtype=float)
    return list(s.ewm(span=n, adjust=False).mean())


def entry_signal(closes, ema_vals):
    """ورود: بسته‌شدن آخرین کندل بالای EMA9."""
    if len(closes) < 2:
        return False
    return closes[-1] > ema_vals[-1]


def exit_signal(closes, ema_vals):
    """خروج: دو کندل پشت‌سرهم زیر EMA9."""
    if len(closes) < 2 or len(ema_vals) < 2:
        return False
    return closes[-1] < ema_vals[-1] and closes[-2] < ema_vals[-2]


# ---- توابع I/O ----

def daily_bars(symbols, days=30):
    """دریافت قیمت‌های روزانه‌ی همه‌ی نمادها با یک بار درخواست."""
    tickers = ' '.join(symbols)
    df = yf.download(tickers, period=f'{days}d', interval='1d',
                     progress=False, auto_adjust=True, group_by='ticker')
    today = dt.date.today()
    result = {}
    for sym in symbols:
        try:
            if len(symbols) == 1:
                col = df['Close']
            else:
                col = df[sym]['Close'] if (sym, 'Close') not in df.columns else df[(sym, 'Close')]
            col = col.dropna()
            col = col[col.index.date < today]
            result[sym] = {'dates': list(col.index.strftime('%Y-%m-%d')),
                           'closes': list(float(v) for v in col.values)}
        except Exception as e:
            print(f'warn: {sym} data error: {e}', file=sys.stderr)
            result[sym] = None
    return result


def alpaca_get(path):
    r = requests.get(ENDPOINT + path, headers=H, timeout=30)
    r.raise_for_status()
    return r.json()


def alpaca_order(sym, side, qty, coid):
    return requests.post(ENDPOINT + '/orders', headers=H, timeout=30,
                         json={'symbol': sym, 'qty': str(qty), 'side': side,
                               'type': 'market', 'time_in_force': 'day',
                               'client_order_id': coid})


def load_state():
    try:
        return json.load(open(STATE, encoding='utf-8'))
    except (FileNotFoundError, json.JSONDecodeError):
        return {}  # {symbol: {'in_position': True/False, 'entry_price': float, ...}}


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
    symbols = rules['symbols']
    n = rules['ema_n']
    per_sym = rules['per_symbol_usd']
    today_str = dt.date.today().strftime('%Y-%m-%d')

    bars = daily_bars(symbols)
    state = load_state()
    new_state = {s: state.get(s, {'in_position': False}) for s in symbols}

    pos_resp = alpaca_get('/positions')
    held = {p['symbol']: float(p['qty']) for p in pos_resp}

    buys, sells, skips = [], [], []

    for sym in symbols:
        data = bars.get(sym)
        if not data or len(data['closes']) < n + 2:
            skips.append(f'{sym}: کم‌داده')
            continue

        cl = data['closes']
        ema_vals = compute_ema9(cl, n)
        price = cl[-1]
        sym_held = held.get(sym, 0.0)
        sym_state = new_state.get(sym, {'in_position': False})

        if sym_state.get('in_position') and sym_held < 1:      # پوزیشن از راه دیگری بسته شده
            new_state[sym] = {'in_position': False, 'closed': today_str}
        elif sym_state.get('in_position'):
            # چک خروج
            if exit_signal(cl, ema_vals):
                qty = min(int(sym_held), int(sym_state.get('qty', 1)))   # فقط سهم خود این ربات
                coid = f'techema9-{sym.lower()}-{today_str}-sell'
                ok = True
                if not DRY:
                    resp = alpaca_order(sym, 'sell', qty, coid)
                    ok = resp.status_code in (200, 201) or 'unique' in resp.text
                if ok:
                    entry_price = sym_state.get('entry_price', price)
                    pnl = (price - entry_price) / entry_price * 100 if entry_price else 0
                    sells.append(f'{sym} {qty}سهم | {pnl:+.1f}٪')
                    new_state[sym] = {'in_position': False, 'closed': today_str}
        else:
            # چک ورود
            if entry_signal(cl, ema_vals) and sym_held <= 0:
                qty = max(1, int(per_sym / price))
                coid = f'techema9-{sym.lower()}-{today_str}-buy'
                ok = True
                if not DRY:
                    resp = alpaca_order(sym, 'buy', qty, coid)
                    ok = resp.status_code in (200, 201) or 'unique' in resp.text
                if ok:
                    buys.append(f'{sym} {qty}سهم @ {price:.2f}$')
                    new_state[sym] = {'in_position': True, 'entry_price': price,
                                      'entry_date': today_str, 'qty': qty}

    save_state(new_state)

    log = {'date': today_str, 'buys': buys, 'sells': sells, 'skips': skips}
    os.makedirs(os.path.join(STORE, 'tech_ema9'), exist_ok=True)
    with open(os.path.join(STORE, 'tech_ema9', 'log.jsonl'), 'a', encoding='utf-8') as f:
        f.write(json.dumps(log, ensure_ascii=False) + '\n')
    print(json.dumps(log, ensure_ascii=False))

    if buys or sells:
        lines = []
        if buys:
            lines.append(f'📈 <b>خرید ({len(buys)} نماد):</b> ' + '، '.join(buys))
        if sells:
            lines.append(f'📉 <b>فروش ({len(sells)} نماد):</b> ' + '، '.join(sells))
        msg = ('<b>ربات EMA9 روزانه‌ی فناوری</b>\n'
               + '\n'.join(lines)
               + ('\n(آزمایشی)' if DRY else '')
               + '\n<i>حساب آزمایشی Alpaca</i>')
        tg(msg)
        print(msg)
    return 0


if __name__ == '__main__':
    sys.exit(main())
