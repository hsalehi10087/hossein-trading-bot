"""گزارش هفتگی «پورصمدی»: بازده واقعی از سفارش‌های پرشده‌ی خود بروکر، در برابر خرید و نگه‌داری."""
import datetime as dt
import os
import sqlite3

import poursamadi_bot as B

MIN_TRADES = 50                                    # حداقلی که خود پورصمدی برای قضاوت لازم می‌داند


def build(trades, prices, week_ago, capital, names, decisions=None, hold=None):
    new = [t for t in trades if t['closed'] and t['closed'] >= week_ago]
    done = [t for t in trades if t['closed']]
    upl = sum(t['open_qty'] * (prices[t['symbol']] - t['entry']) for t in trades if t['open_qty'] > 0)
    total = sum(t['pl'] for t in trades) + upl
    L = ['<b>🎯 پورصمدی — گزارش هفتگی</b>', f'{dt.date.today():%Y-%m-%d} | حساب آزمایشی', '',
         f"<b>این هفته:</b> {len(new)} معامله بسته شد، سود/زیان {sum(t['pl'] for t in new):+.2f}$",
         f'<b>از شروع:</b> {total:+.2f}$ = {total / capital:+.2%} از {capital:,.0f}$ (با موضع باز)']
    if done:
        rs = [t['R'] for t in done if t['R'] is not None]
        L.append(f"معاملات بسته: {len(done)} | برد {sum(t['pl'] > 0 for t in done) / len(done):.0%}"
                 + (f' | میانگین {sum(rs) / len(rs):+.2f}R' if rs else ''))
    L.append('')
    for s, n in names.items():
        ts = [t for t in trades if t['symbol'] == s]
        op = [t for t in ts if t['open_qty'] > 0]
        L.append(f"<b>{n} ({s})</b>: {sum(1 for t in ts if t['closed'])} بسته، {sum(t['pl'] for t in ts):+.2f}$"
                 + (f" | باز: {op[-1]['open_qty']:g} سهم از {op[-1]['entry']:.2f}، حالا {prices[s]:.2f}" if op else ' | موضع باز ندارد')
                 + (f' | خرید و نگه‌داری: {hold[s]:+.1%}' if hold and s in hold else ''))
    if decisions is not None:
        L += ['', f"بررسی بازار این هفته: {decisions[0]} بار | سیگنال: {decisions[1]} | رد/مسدود: {decisions[2]}"]
        if not decisions[0]:
            L.append('⚠️ ربات این هفته اصلاً اجرا نشده؛ GitHub Actions را بررسی کنید.')
    L += ['', f'تا رسیدن به {MIN_TRADES} معامله برای قضاوت: {max(0, MIN_TRADES - len(done))} مانده.']
    return '\n'.join(L)


def main():
    rules = B.load_rules()
    broker = B.AlpacaPaper(os.getenv('ALPACA_ENDPOINT'), os.getenv('ALPACA_KEY', ''), os.getenv('ALPACA_SECRET', ''))
    trades = B.to_trades(B.our_orders(broker, rules['symbols']))
    ago = (dt.datetime.now(dt.timezone.utc) - dt.timedelta(days=7)).strftime('%Y-%m-%dT%H:%M:%S')
    dec, start = (0, 0, 0), None
    db = os.path.join(B.STORE, 'poursamadi', 'audit.sqlite')
    if os.path.exists(db):
        c = sqlite3.connect(db)
        dec = tuple(x or 0 for x in c.execute(
            "SELECT COUNT(*), SUM(signal), SUM(outcome LIKE 'blocked%' OR outcome='rejected') FROM decision "
            'WHERE ts_utc>=? AND dry_run=0', (ago,)).fetchone())
        start = c.execute('SELECT MIN(ts_utc) FROM decision WHERE dry_run=0').fetchone()[0]
    prices, hold = {}, {}
    for s in rules['symbols']:
        d = B.K.load_bars(s)
        prices[s] = float(d.Close.iloc[-1])
        if start:
            since = d[d.index >= start + '+00:00']
            if len(since):
                hold[s] = prices[s] / float(since.Open.iloc[0]) - 1
    msg = build(trades, prices, ago, rules['risk']['capital_per_symbol_usd'] * len(prices),
                {s: c['name'] for s, c in rules['symbols'].items()}, dec, hold)
    print(msg)
    B.tg(msg)


if __name__ == '__main__':
    main()
