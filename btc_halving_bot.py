"""قاعده‌ی هاوینگ ۵۰۰/۵۰۰ برای بیت‌کوین: خرید و فروش واقعی فقط در حساب آزمایشی Alpaca، و گزارش روزانه.

مقدار خریده‌شده در datastore/btc_halving/state.json ثبت می‌شود تا ربات‌های دیگر BTC آن را نفروشند.
هر چرخه فقط یک خرید و یک فروش دارد (client_order_id ثابت).
"""
import datetime as dt
import json
import os
import sys
import time

import requests
import yaml

ROOT = os.path.dirname(os.path.abspath(__file__))
DATA = 'https://data.alpaca.markets/v1beta3/crypto/us/bars'
HALVING_BLOCK = 1_050_000
STORE = os.getenv('DATASTORE', 'datastore')
STATE = os.path.join(STORE, 'btc_halving', 'state.json')


def plan(rules):
    h = dt.date.fromisoformat(rules['halving_date'])
    return (h - dt.timedelta(days=rules['days_before']), h,
            h + dt.timedelta(days=rules['days_after']))


def phase(today, buy, sell):
    if today < buy:
        return 'wait'
    return 'hold' if today < sell else 'done'


def closes_from(start, limit=1):
    r = requests.get(DATA, timeout=30, params={'symbols': 'BTC/USD', 'timeframe': '1Day',
                     'start': f'{start.isoformat()}T00:00:00Z', 'limit': limit, 'sort': 'asc'})
    r.raise_for_status()
    return r.json()['bars']['BTC/USD']


def live_halving_estimate(now):
    """برآورد زنده از ارتفاع بلاک؛ اگر در دسترس نبود None."""
    try:
        tip = int(requests.get('https://mempool.space/api/blocks/tip/height', timeout=20).text)
        return (now + dt.timedelta(minutes=10 * (HALVING_BLOCK - tip))).date() if tip < HALVING_BLOCK else None
    except (requests.RequestException, ValueError):
        return None


def alpaca(method, path, **kw):
    base = (os.getenv('ALPACA_ENDPOINT') or 'https://paper-api.alpaca.markets/v2').rstrip('/')
    base = base if base.endswith('/v2') else base + '/v2'
    if not base.startswith('https://paper-api.alpaca.markets/'):
        raise RuntimeError('only the Alpaca paper endpoint is allowed')
    h = {'APCA-API-KEY-ID': os.environ['ALPACA_KEY'], 'APCA-API-SECRET-KEY': os.environ['ALPACA_SECRET']}
    return requests.request(method, base + path, headers=h, timeout=30, **kw)


def get_json(path):
    r = alpaca('GET', path)
    r.raise_for_status()
    return r.json()


def btc_held():
    return sum(float(p['qty']) for p in get_json('/positions') if p['symbol'] in ('BTCUSD', 'BTC/USD'))


def find_order(coid):
    r = alpaca('GET', '/orders:by_client_order_id', params={'client_order_id': coid})
    if r.status_code == 404:
        return None
    r.raise_for_status()
    return r.json()


def submit(coid, side, qty):
    r = alpaca('POST', '/orders', json={'symbol': 'BTC/USD', 'qty': str(qty), 'side': side,
                                        'type': 'market', 'time_in_force': 'gtc', 'client_order_id': coid})
    r.raise_for_status()
    for _ in range(15):
        o = find_order(coid)
        if o and o['status'] == 'filled':
            return o
        time.sleep(2)
    raise RuntimeError(f'order {coid} not filled yet; next run will pick it up')


def load_state():
    if not os.path.exists(STATE):
        return {}
    with open(STATE, encoding='utf-8') as f:
        return json.load(f)


def save_state(state):
    os.makedirs(os.path.dirname(STATE), exist_ok=True)
    with open(STATE, 'w', encoding='utf-8') as f:
        json.dump(state, f, indent=2)


def buy_blocker(rules):
    """دلیل مجاز نبودن خرید، یا None. قوانین کلی حساب از rules/portfolio.yaml."""
    with open(os.path.join(ROOT, 'rules', 'portfolio.yaml'), encoding='utf-8') as f:
        account = yaml.safe_load(f)['account']
    if account['kill_switch']:
        return 'کلید توقف کل حساب روشن است'
    if float(get_json('/account')['cash']) - account['reserve_cash_usd'] < rules['capital_usd']:
        return 'نقد کافی در حساب نیست'
    return None


def trade(rules, today, price, state):
    """سفارش لازم امروز را اجرا می‌کند. خروجی: (وضعیت تازه، یادداشت)."""
    buy, halving, sell = plan(rules)
    p = phase(today, buy, sell)
    cycle = f'btc-halving-{halving.year}'
    if p == 'hold' and 'entry_price' not in state:
        order = find_order(cycle + '-buy')
        if order is None:
            why = buy_blocker(rules)
            if why:
                return state, f'خرید انجام نشد: {why}'
            before = btc_held()
            order = submit(cycle + '-buy', 'buy', round(rules['capital_usd'] / price, 6))
            qty = round(btc_held() - before, 9)     # کارمزد از خود بیت‌کوین کم می‌شود
        else:
            qty = float(order['filled_qty'])
        if order['status'] != 'filled':
            return state, f'سفارش خرید در وضعیت {order["status"]} است'
        state = {'qty': qty, 'entry_price': float(order['filled_avg_price']),
                 'entry_date': order['filled_at'][:10]}
        return state, f'✅ خرید انجام شد: {qty:.6f} BTC به قیمت {state["entry_price"]:,.0f}$'
    if p == 'done' and state.get('qty', 0) > 0:
        qty = round(min(state['qty'], btc_held()), 6)
        order = find_order(cycle + '-sell') or submit(cycle + '-sell', 'sell', qty)
        if order['status'] != 'filled':
            return state, f'سفارش فروش در وضعیت {order["status"]} است'
        state = {**state, 'qty': 0, 'exit_price': float(order['filled_avg_price'])}
        return state, f'✅ فروش انجام شد به قیمت {state["exit_price"]:,.0f}$'
    return state, None


def message(rules, today, price, entry, live=None, note=None):
    buy, halving, sell = plan(rules)
    p = phase(today, buy, sell)
    lines = ['₿ <b>قاعده‌ی هاوینگ ۵۰۰ روز</b> — ' + today.isoformat(),
             f'قیمت آخرین بسته‌شدن روزانه: {price:,.0f}$']
    if p == 'wait':
        lines.append(f'سیگنال: <b>صبر</b> — {(buy - today).days} روز تا خرید ({buy})')
    elif p == 'hold':
        pnl = price / entry - 1
        lines += [f'سیگنال: <b>نگه‌داری</b> (قیمت خرید {entry:,.0f}$)',
                  f'سود/زیان: {pnl * 100:+.1f}٪ ({rules["capital_usd"] * pnl:+,.0f}$ روی {rules["capital_usd"]:,}$)',
                  f'{(sell - today).days} روز تا فروش ({sell})']
    else:
        lines.append(f'سیگنال: <b>بیرون</b> — تاریخ فروش ({sell}) گذشته است')
    if today < halving:
        lines.append(f'هاوینگ: حدود {halving} ({(halving - today).days} روز دیگر)')
    if live and abs((live - halving).days) > 7:
        lines.append(f'⚠️ برآورد زنده‌ی هاوینگ {live} است؛ تاریخ فایل قواعد را به‌روز کن')
    if note:
        lines.append(note)
    lines.append('<i>حساب آزمایشی Alpaca. این قاعده فقط ۴ نمونه‌ی تاریخی دارد.</i>')
    return '\n'.join(lines)


def main():
    rules = yaml.safe_load(open(os.path.join(ROOT, 'rules', 'btc_halving.yaml'), encoding='utf-8'))
    now = dt.datetime.now(dt.timezone.utc)
    today = now.date()
    recent = [b for b in closes_from(today - dt.timedelta(days=5), 10) if b['t'][:10] < today.isoformat()]
    price = float(recent[-1]['c'])
    state, note = load_state(), None
    if os.getenv('DRY_RUN', 'false').lower() != 'true':
        state, note = trade(rules, today, price, state)
        save_state(state)
    entry = state.get('entry_price', price)
    msg = message(rules, today, price, entry, live_halving_estimate(now), note)
    print(msg)
    if os.getenv('DRY_RUN', 'false').lower() == 'true':
        return 0
    token = os.environ['TELEGRAM_BOT_TOKEN']
    chats = [c.strip() for c in os.environ['TELEGRAM_CHAT_ID'].split(',') if c.strip() and c.strip() != 'none']
    if not chats:
        print('no telegram chat configured', file=sys.stderr)
        return 1
    failed = 0
    for c in chats:
        r = requests.post(f'https://api.telegram.org/bot{token}/sendMessage', timeout=20,
                          data={'chat_id': c, 'text': msg, 'parse_mode': 'HTML'})
        failed += not r.ok
    return 1 if failed else 0


if __name__ == '__main__':
    sys.exit(main())
