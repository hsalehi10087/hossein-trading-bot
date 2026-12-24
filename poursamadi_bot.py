"""ربات «پورصمدی» — اجرای زنده روی حساب آزمایشی Alpaca (فقط paper).

هر اجرا: کندل‌های بسته‌شده را می‌خواند، سفارش پرنشده‌ی منقضی را لغو می‌کند و اگر روش سیگنال فعال داشته باشد
یک سفارش bracket می‌گذارد؛ حد ضرر و حد سود روی سرور بروکر می‌ماند و به اجرای بعدی GitHub وابسته نیست.
"""
import datetime as dt
import os
import sys

import requests
import yaml

import poursamadi_core as K
from engine import conductor as PC
from engine.audit import Audit
from engine.broker import AlpacaPaper

ROOT = os.path.dirname(os.path.abspath(__file__))
STORE = os.getenv('DATASTORE', 'datastore')
PREFIX = 'poursamadi-'
SLEEVE = 'poursamadi'
WAITING = ('new', 'accepted', 'held', 'pending_new', 'accepted_for_bidding')


def load_rules(path=os.path.join(ROOT, 'rules', 'poursamadi.yaml')):
    r = yaml.safe_load(open(path, encoding='utf-8'))
    k = r['risk']
    if not 0 < k['risk_pct'] <= 0.02:
        raise ValueError('risk_pct out of range')
    for s, c in r['symbols'].items():
        if c['method'] not in ('SP2L', 'MicroMap') or c['target_r'] <= 0:
            raise ValueError(f'invalid rules for {s}')
    return r


def closed_bars(d, now):
    """کندل نیمه‌کاره حذف می‌شود (کندل ۱۵:۳۰ نیویورک نیم‌ساعته است و ساعت ۱۶ بسته می‌شود)."""
    ny = d.index.tz_convert('America/New_York')
    mins = [30 if (t.hour, t.minute) == (15, 30) else 60 for t in ny]
    return d[[t + dt.timedelta(minutes=m) <= now for t, m in zip(d.index, mins)]]


def plan(sym, d, rules, now, last_price):
    """تصمیم خالص (بدون شبکه): (سفارش یا None، توضیح)."""
    cfg, core, risk = rules['symbols'][sym], rules['core'], rules['risk']
    _, o = K.replay(d, cfg, core, simulate=False)
    if o is None:
        return None, 'سیگنالی نیست'
    if now.date() != o['t'].date() or now.hour >= core['cancel_hour_utc']:
        return None, 'خارج از ساعت ورود'
    late = (now - (d.index[-1] + dt.timedelta(hours=1))).total_seconds() / 60
    if late > risk['max_late_minutes']:
        return None, f'اجرا {late:.0f} دقیقه دیر بود'
    lvl, st = round(o['level'], 2), round(o['stop'], 2)
    kind = o['kind']
    if kind == 'stop' and last_price >= lvl:                 # از نقطه‌ی ورود رد شده
        if last_price - lvl > risk['max_chase_r'] * (lvl - st):
            return None, 'قیمت از نقطه‌ی ورود دور شده'
        kind, lvl = 'market', round(last_price, 2)
    if last_price <= st:
        return None, 'قیمت زیر حد ضرر است'
    qty = K.size(lvl, st, risk)
    if qty < 1:
        return None, 'حجم صفر شد'
    return {'symbol': sym, 'side': 'buy', 'type': kind, 'level': lvl, 'stop': st, 'qty': qty, 'leg': o['leg'],
            'target': round(lvl + cfg['target_r'] * (lvl - st), 2),
            'coid': f"{PREFIX}{sym}-{o['t']:%Y%m%d%H%M}"}, f"{cfg['method']} لگ {o['leg']}"


def payload(o):
    p = {'symbol': o['symbol'], 'side': 'buy', 'qty': str(o['qty']), 'type': o['type'], 'time_in_force': 'gtc',
         'order_class': 'bracket', 'client_order_id': o['coid'],
         'take_profit': {'limit_price': f"{o['target']:.2f}"}, 'stop_loss': {'stop_price': f"{o['stop']:.2f}"}}
    if o['type'] == 'limit':
        p['limit_price'] = f"{o['level']:.2f}"
    if o['type'] == 'stop':
        p['stop_price'] = f"{o['level']:.2f}"
    return p


def our_orders(broker, symbols):
    """همه‌ی سفارش‌های ورود این ربات (با پاهای خروج)، از خود بروکر."""
    out, until = {}, None
    while True:
        q = {'status': 'all', 'limit': 500, 'nested': 'true', 'symbols': ','.join(symbols), 'direction': 'desc'}
        if until:
            q['until'] = until
        r = broker._req('GET', '/orders', params=q)
        r.raise_for_status()
        page = r.json()
        fresh = [o for o in page if o['id'] not in out]
        out.update({o['id']: o for o in fresh})
        if len(page) < 500 or not fresh:
            break
        until = page[-1]['submitted_at']
    return [o for o in out.values() if (o.get('client_order_id') or '').startswith(PREFIX)]


def to_trades(orders):
    """سفارش‌های پرشده → معاملات باز و بسته، با سود دلاری و R."""
    res = []
    for o in orders:
        q = float(o.get('filled_qty') or 0)
        if q <= 0:
            continue
        entry, legs = float(o['filled_avg_price']), o.get('legs') or []
        out = [(float(x['filled_qty']), float(x['filled_avg_price']), x['filled_at']) for x in legs if float(x.get('filled_qty') or 0) > 0]
        stop = next((float(x['stop_price']) for x in legs if x.get('stop_price')), None)
        done = sum(x[0] for x in out)
        t = {'coid': o['client_order_id'], 'symbol': o['symbol'], 'qty': q, 'entry': entry, 'stop': stop,
             'opened': o['filled_at'], 'open_qty': q - done, 'pl': sum(a * (b - entry) for a, b, _ in out),
             'closed': max(x[2] for x in out) if out and done >= q else None}
        t['R'] = t['pl'] / (q * (entry - stop)) if t['closed'] and stop and entry > stop else None
        res.append(t)
    return sorted(res, key=lambda t: t['opened'] or '')


def tg(text):
    tok = os.getenv('TELEGRAM_BOT_TOKEN', '')
    for c in [c.strip() for c in os.getenv('TELEGRAM_CHAT_ID', '').split(',') if c.strip() not in ('', 'none')]:
        r = requests.post(f'https://api.telegram.org/bot{tok}/sendMessage',
                          data={'chat_id': c, 'text': text, 'parse_mode': 'HTML'}, timeout=20)
        if r.status_code != 200:
            print('telegram error', r.status_code, file=sys.stderr)


def main():
    dry = os.getenv('DRY_RUN', 'false').lower() == 'true'
    kill = os.getenv('KILL_SWITCH', 'false').lower() == 'true'
    rules, prules = load_rules(), PC.load()
    broker = AlpacaPaper(os.getenv('ALPACA_ENDPOINT'), os.getenv('ALPACA_KEY', ''), os.getenv('ALPACA_SECRET', ''))
    audit = Audit(os.path.join(STORE, 'poursamadi', 'audit.sqlite'))
    pr = broker._req('GET', '/positions')
    pr.raise_for_status()
    cond = PC.Conductor(prules, broker.account(), pr.json(), os.path.join(STORE, 'portfolio', 'state.json'), kill_env=kill)
    orders, events = our_orders(broker, rules['symbols']), []

    # خبر پرشدن/بسته‌شدن‌هایی که قبلاً گفته نشده‌اند
    for t in to_trades(orders):
        for tag, on in (('in', True), ('out', bool(t['closed']))):
            if not on or audit.db.execute('SELECT 1 FROM fill WHERE client_order_id=?', (f"{t['coid']}-{tag}",)).fetchone():
                continue
            name = rules['symbols'][t['symbol']]['name']
            if tag == 'in':
                events.append(f"🟢 خرید {name}: {t['qty']:g} سهم {t['symbol']} در {t['entry']:.2f} | حد ضرر {t['stop'] or 0:.2f}")
                audit.record_fill(f"{t['coid']}-in", 'filled', t['qty'], t['entry'], t['opened'])
            else:
                r = f" ({t['R']:+.1f}R)" if t['R'] is not None else ''
                events.append(f"{'✅' if t['pl'] > 0 else '🔴'} بسته شد {name}: {t['pl']:+.2f}$" + r)
                audit.record_fill(f"{t['coid']}-out", 'closed', t['qty'], t['entry'] + t['pl'] / t['qty'], t['closed'])

    for sym, cfg in rules['symbols'].items():
        now = dt.datetime.now(dt.timezone.utc)
        o, why = None, ''
        try:
            raw = K.load_bars(sym, '60d')
            d = closed_bars(raw, now)
            o, why = plan(sym, d, rules, now, float(raw.Close.iloc[-1]))
            stamp = str(d.index[-1])
        except Exception as e:                                # داده نبود: ورود تازه نه، ولی سفارش قدیمی لغو می‌شود
            why, stamp = f'خطای داده: {e}', str(now)
            events.append(f'⚠️ {sym}: {why}')
        mine = [x for x in orders if x['symbol'] == sym]
        for x in mine:
            if x['status'] in WAITING and not (o and x['client_order_id'] == o['coid']) and not dry:
                broker._req('DELETE', f"/orders/{x['id']}")
        held = broker.position(sym)
        if o and any(x['client_order_id'] == o['coid'] for x in mine):
            o, why = None, 'سفارش همین سیگنال قبلاً ثبت شده'
        if o and (held or any(x['status'] == 'partially_filled' for x in mine)):
            o, why = None, 'موضع باز داریم'
        checks, outcome, resp, bid = [], 'no_action', '', None
        if o:
            if rules['risk']['kill_switch']:
                outcome = 'blocked:kill_switch'
            else:
                o['qty'], checks = cond.approve(SLEEVE, {'symbol': sym, 'side': 'buy', 'qty': o['qty'], 'price': o['level']})
                outcome = 'dry_run' if o['qty'] else 'blocked:conductor'
                if o['qty'] and not dry:
                    r = broker._req('POST', '/orders', json=payload(o))
                    ok, resp = r.status_code in (200, 201), f'{r.status_code} {r.text[:500]}'
                    bid, outcome = (r.json().get('id') if ok else None), 'submitted' if ok else 'rejected'
            events.append(f"{'📝' if outcome in ('submitted', 'dry_run') else '⛔'} سفارش خرید {cfg['name']} ({sym}) — {why}\n"
                          f"ورود {o['level']:.2f} | ضرر {o['stop']:.2f} | سود {o['target']:.2f} | {o['qty']} سهم | {outcome}"
                          + (f"\n{requests.utils.quote(resp[:150], safe=' :,.{}')}" if outcome == 'rejected' else ''))
        did = audit.unique_id(f'{PREFIX}{sym}-{stamp}')
        audit.record_decision({'decision_id': did, 'strategy': SLEEVE, 'rule_version': rules['version'],
                               'code_commit': (os.getenv('GITHUB_SHA') or 'local')[:7], 'data_date': stamp, 'symbol': sym,
                               'signal': int(bool(o)), 'action': 'buy' if o else 'none', 'qty': o['qty'] if o else 0,
                               'dry_run': dry, 'reason': {'note': why, **(o or {})}}, checks, outcome)
        if o:
            audit.record_order(o['coid'], did, sym, 'buy', o['qty'], outcome, bid, resp)
        print(sym, stamp, why, outcome, resp)
    if events:
        tg('<b>🎯 پورصمدی</b> (آزمایشی)\n' + '\n'.join(events))


if __name__ == '__main__':
    main()
