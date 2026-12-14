"""گزارش روزانه‌ی قاعده‌ی هاوینگ ۵۰۰/۵۰۰ برای بیت‌کوین (خرید و فروش فرضی، بدون سفارش).

سفارش ثبت نمی‌شود چون همه‌ی ربات‌های BTC یک موقعیت مشترک در حساب Alpaca دارند
و خروج ربات‌های دیگر، خرید بلندمدت این قاعده را هم می‌فروشد.
"""
import datetime as dt
import os
import sys

import requests
import yaml

ROOT = os.path.dirname(os.path.abspath(__file__))
DATA = 'https://data.alpaca.markets/v1beta3/crypto/us/bars'
HALVING_BLOCK = 1_050_000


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


def message(rules, today, price, entry, live=None):
    buy, halving, sell = plan(rules)
    p = phase(today, buy, sell)
    lines = ['₿ <b>قاعده‌ی هاوینگ ۵۰۰ روز</b> — ' + today.isoformat(),
             f'قیمت آخرین بسته‌شدن روزانه: {price:,.0f}$']
    if p == 'wait':
        lines.append(f'سیگنال: <b>صبر</b> — {(buy - today).days} روز تا خرید ({buy})')
    elif p == 'hold':
        pnl = price / entry - 1
        lines += [f'سیگنال: <b>نگه‌داری</b> (خرید فرضی {buy} به قیمت {entry:,.0f}$)',
                  f'سود/زیان: {pnl * 100:+.1f}٪ ({rules["capital_usd"] * pnl:+,.0f}$ روی {rules["capital_usd"]:,}$)',
                  f'{(sell - today).days} روز تا فروش ({sell})']
    else:
        lines.append(f'سیگنال: <b>بیرون</b> — تاریخ فروش ({sell}) گذشته است')
    if today < halving:
        lines.append(f'هاوینگ: حدود {halving} ({(halving - today).days} روز دیگر)')
    if live and abs((live - halving).days) > 7:
        lines.append(f'⚠️ برآورد زنده‌ی هاوینگ {live} است؛ تاریخ فایل قواعد را به‌روز کن')
    lines.append('<i>فقط سیگنال؛ سفارشی ثبت نشده. این قاعده فقط ۴ نمونه‌ی تاریخی دارد.</i>')
    return '\n'.join(lines)


def main():
    rules = yaml.safe_load(open(os.path.join(ROOT, 'rules', 'btc_halving.yaml'), encoding='utf-8'))
    now = dt.datetime.now(dt.timezone.utc)
    today = now.date()
    buy, _, sell = plan(rules)
    recent = [b for b in closes_from(today - dt.timedelta(days=5), 10) if b['t'][:10] < today.isoformat()]
    price = float(recent[-1]['c'])
    entry = float(closes_from(buy)[0]['c']) if phase(today, buy, sell) == 'hold' and buy < today else price
    msg = message(rules, today, price, entry, live_halving_estimate(now))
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
