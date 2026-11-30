"""ربات «FSLR ۴ روز نزولی» — خرید بعد از ۴ بسته‌شدن متوالی پایین‌تر، با حد سود ۳٪ و توقف زمانی ۱۰ روزه.

قاعده (شکارچی روش id=03d7549868-fslr-4-down-days):
  ورود: ۴ کندل روزانه‌ی پشت‌سرهم پایین‌تر از روز قبل (نزول مداوم) ← خرید در بازگشایی روز بعد
  خروج: حد سود ۳٫۰۶٪ از قیمت بسته‌شدن روز ورود، یا توقف زمانی ۱۰ روز معاملاتی.
  بدون حد ضرر (مطابق با مشخصات اصلی). یک پوزیشن در هر بار.
وضعیت در datastore/fslr/state.json؛ لاگ در datastore/fslr/log.jsonl.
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
STATE = os.path.join(STORE, 'fslr', 'state.json')
ENDPOINT = (os.getenv('ALPACA_ENDPOINT') or 'https://paper-api.alpaca.markets/v2').rstrip('/')
if not ENDPOINT.endswith('/v2'):
    ENDPOINT += '/v2'
H = {'APCA-API-KEY-ID': os.getenv('ALPACA_KEY', ''), 'APCA-API-SECRET-KEY': os.getenv('ALPACA_SECRET', '')}
DRY = os.getenv('DRY_RUN', 'false').lower() == 'true'
SLEEVE = 'fslr_4down'


def load_rules(path=os.path.join(ROOT, 'rules', 'fslr_4down_bot.yaml')):
    r = yaml.safe_load(open(path, encoding='utf-8'))
    if not (0 < r['capital_usd'] <= 20000 and 0 < r['take_profit_pct'] < 0.2 and r['max_hold_bars'] > 0):
        raise ValueError('fslr rules out of range')
    return r


# ---- منطق خالص (قابل آزمون) ----

def four_down(closes):
    """آیا ۴ کندل اخیر پشت‌سرهم پایین‌تر از روز قبل بوده‌اند؟ (نیاز به دست‌کم ۵ عنصر)"""
    if len(closes) < 5:
        return False
    return closes[-1] < closes[-2] < closes[-3] < closes[-4] < closes[-5]


def bars_since(dates, entry_date):
    """تعداد کندل‌های بسته‌شده از روز ورود (ورود خودش نمی‌شمارد)."""
    return sum(1 for d in dates if d > entry_date)


# ---- توابع I/O ----

def daily_closes(symbol, days=25):
    df = yf.download(symbol, period=f'{days}d', interval='1d', progress=False, auto_adjust=True)
    if isinstance(df.columns, pd.MultiIndex):
        df.columns = df.columns.get_level_values(0)
    s = df['Close'].dropna()
    today = dt.date.today()
    s = s[s.index.date < today]  # فقط کندل‌های بسته‌شده
    return list(s.index.strftime('%Y-%m-%d')), list(float(v) for v in s.values)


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
    sym = rules['symbol']
    dates, cl = daily_closes(sym)
    today = dates[-1]
    price = cl[-1]
    state = load_state()

    pos = alpaca_get('/positions')
    held = sum(float(p['qty']) for p in pos if p['symbol'] == sym)

    action, reason, msg = None, '', None
    new_state = state.copy()

    if state.get('in_position'):
        entry_price = state.get('entry_price', price)
        entry_date = state.get('entry_date', today)
        bars_held = bars_since(dates, entry_date)

        if held <= 0:
            # پوزیشن از راه دیگری (حد سود فیزیکی یا دستی) بسته شده
            new_state = {'in_position': False, 'closed': today, 'reason': 'خارجی'}
        elif price >= entry_price * (1 + rules['take_profit_pct']):
            action, reason = 'sell', f'حد سود {rules["take_profit_pct"]*100:.2f}٪'
        elif bars_held >= rules['max_hold_bars']:
            action, reason = 'sell', f'توقف زمانی {rules["max_hold_bars"]} روزه'
    else:
        if held <= 0 and four_down(cl):
            action, reason = 'buy', '۴ کندل نزولی پشت‌سرهم (بازگشت به میانگین)'

    log = {'date': today, 'price': round(price, 2), 'action': action, 'reason': reason,
           'held': held, 'bars_held': bars_since(dates, state.get('entry_date', today)) if state.get('in_position') else 0}

    if action == 'buy':
        qty = max(1, int(rules['capital_usd'] / price))
        coid = f'fslr-{today}-buy'
        ok = True
        if not DRY:
            resp = alpaca_order(sym, 'buy', qty, coid)
            log['order'] = f'{resp.status_code} {resp.text[:120]}'
            ok = resp.status_code in (200, 201) or 'unique' in resp.text
        if ok:
            new_state = {'in_position': True, 'entry_price': price, 'entry_date': today, 'qty': qty, 'sleeve': SLEEVE}
            msg = (f'🌟 <b>FSLR — ۴ روز نزولی: خرید</b>\n'
                   f'علت: {reason}\n'
                   f'خرید {qty} سهم <b>FSLR</b> حدود {price:.2f}$\n'
                   f'حد سود: {price*(1+rules["take_profit_pct"]):.2f}$ | توقف: {rules["max_hold_bars"]} روز'
                   + (' (آزمایشی)' if DRY else '') + '\n<i>حساب آزمایشی Alpaca</i>')

    elif action == 'sell':
        qty = max(1, int(held)) if held > 0 else state.get('qty', 1)
        coid = f'fslr-{today}-sell'
        ok = True
        if not DRY:
            resp = alpaca_order(sym, 'sell', qty, coid)
            log['order'] = f'{resp.status_code} {resp.text[:120]}'
            ok = resp.status_code in (200, 201) or 'unique' in resp.text
        if ok:
            new_state = {'in_position': False, 'closed': today, 'reason': reason}
            entry_price = state.get('entry_price', price)
            pnl_pct = (price - entry_price) / entry_price * 100
            msg = (f'💰 <b>FSLR — ۴ روز نزولی: فروش</b>\n'
                   f'علت: {reason}\n'
                   f'فروش {qty} سهم <b>FSLR</b> حدود {price:.2f}$ | سود/زیان: {pnl_pct:+.2f}٪'
                   + (' (آزمایشی)' if DRY else '') + '\n<i>حساب آزمایشی Alpaca</i>')

    save_state(new_state)
    os.makedirs(os.path.join(STORE, 'fslr'), exist_ok=True)
    with open(os.path.join(STORE, 'fslr', 'log.jsonl'), 'a', encoding='utf-8') as f:
        f.write(json.dumps(log, ensure_ascii=False) + '\n')
    print(json.dumps(log, ensure_ascii=False))
    if msg:
        print(msg)
        tg(msg)
    return 0


if __name__ == '__main__':
    sys.exit(main())
