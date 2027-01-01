"""گزارش هفتگی ربات آپشن آمریکا (هر جمعه بعد از بسته‌شدن بازار) — متن فارسی به تلگرام.

از datastore/option/state.json می‌خواند (فقط موقعیت‌های واقعی حساب Paper)، قیمت امروز موقعیت‌های باز را از Alpaca می‌گیرد.
SEND=yes: ارسال به تلگرام؛ در غیر این‌صورت فقط چاپ می‌شود. هیچ سفارشی ثبت نمی‌کند.
"""
import datetime as dt
import json
import os
import sys

import requests

import option_bot as O


def pl(x):
    return f"{'+' if x >= 0 else '−'}{O.fa(f'{abs(x):,.0f}')}$"


def week_report(state, rules, quotes, today, spy=None):
    """متن گزارش هفتگی. فقط موقعیت‌های mode=alpaca؛ دفتر آزمایشی قدیمی شمرده نمی‌شود."""
    start = dt.date.fromisoformat(state.get('orders_started', state['started']))
    closed = [c for c in state['closed'] if O.real(c)]
    wk = [c for c in closed if (today - dt.date.fromisoformat(c['date_out'])).days < 7]
    opens = [p for p in state['open'] if O.real(p)]
    live = [p for p in opens if p.get('status') in ('open', 'closing')]
    pending = [p for p in opens if p.get('status') == 'pending']
    unreal = 0.0
    rows = []
    for p in live:
        v = O.spread_value(p, quotes)
        u = None if v is None else O.pnl_per_share(p, v) * 100 * p['qty']
        unreal += u or 0
        rows.append(f"• {p['underlying']} — {O.NAMES[p['strategy']]} — {O.fa(p['qty'])} قرارداد — "
                    f"{pl(u) if u is not None else 'بدون قیمت'}")
    realized_w = sum(c['pnl_usd'] for c in wk)
    realized_all = sum(c['pnl_usd'] for c in closed)
    wins = sum(c['pnl_usd'] > 0 for c in wk)
    cap = rules['capital_usd']
    risk = O.total_risk(live + pending)
    days = (today - start).days
    L = [f"🎯 گزارش هفتگی ربات آپشن آمریکا — {O.fa(str(today))}",
         f"حساب Paper آلپاکا · سرمایه‌ی تخصیصی {O.fa(f'{cap:,.0f}')}$ · ریسک متوسط ({O.fa(round(rules['risk_per_trade_usd'] / cap * 100))}٪ هر معامله، "
         f"حداکثر {O.fa(rules['max_positions'])} موقعیت)", '',
         f"این هفته: {O.fa(len(wk))} معامله بسته شد" + (f"، {O.fa(wins)} سودده — سود/زیان محقق‌شده {pl(realized_w)}" if wk else ' — معامله‌ی بسته‌شده‌ای نداشتیم')]
    for c in sorted(wk, key=lambda c: c['date_out']):
        L.append(f"  - {c['underlying']}: {pl(c['pnl_usd'])} ({c.get('reason', '—')})")
    L += ['', f"موقعیت‌های باز: {O.fa(len(live))}" + (f" · سود/زیان باز {pl(unreal)}" if live else '')] + rows
    if pending:
        L.append(f"در انتظار پرشدن سفارش: {O.fa(len(pending))}")
    total = realized_all + unreal
    L += ['', f"از شروع ({O.fa(str(start))}، {O.fa(days)} روز): {O.fa(len(closed))} معامله‌ی بسته، سود/زیان محقق‌شده {pl(realized_all)}، "
              f"با احتساب باز {pl(total)} ≈ {O.fa(f'{total / cap * 100:+.1f}')}٪ سرمایه",
          f"ریسک در معرض: {O.fa(f'{risk:,.0f}')}$ از سقف {O.fa(f'{rules['max_total_risk_usd']:,.0f}')}$"]
    if spy is not None:
        L.append(f"مقایسه: شاخص SPY در همین مدت {O.fa(f'{spy:+.1f}')}٪")
    if state.get('failed'):
        recent = [f for f in state['failed'] if (today - dt.date.fromisoformat(f['date'])).days < 7]
        if recent:
            L.append(f"سفارش‌های پرنشده این هفته: {O.fa(len(recent))}")
    if days < 20 or len(closed) < 10:
        L += ['', '⚠️ هنوز داده‌ی کافی برای قضاوت نیست (کمتر از ۲۰ روز یا ۱۰ معامله‌ی بسته). این گزارش توصیه‌ی خرید نیست.']
    return '\n'.join(L)


def send_text(text):
    tok = os.getenv('TELEGRAM_BOT_TOKEN', '')
    chats = [c.strip() for c in os.getenv('TELEGRAM_CHAT_ID', '').split(',') if c.strip() and c.strip() != 'none']
    if not tok or not chats:
        raise RuntimeError('option_weekly: Telegram secrets are missing')
    for c in chats:
        r = requests.post(f'https://api.telegram.org/bot{tok}/sendMessage', timeout=30, data={'chat_id': c, 'text': text})
        if not r.ok:
            raise RuntimeError(f'Telegram HTTP {r.status_code}: {r.text[:200]}')


def main():
    rules = O.load_rules()
    today = dt.date.today()
    if not os.path.exists(O.STATE):
        print('option_weekly: no state yet')
        return 0
    state = json.load(open(O.STATE, encoding='utf-8'))
    legs = [s for p in state['open'] if O.real(p) for s in (p['leg_a'], p['leg_b'])]
    quotes = O.quotes_for(legs) if legs else {}
    start = state.get('orders_started', state['started'])
    text = week_report(state, rules, quotes, today, O.spy_since(start))
    print(text)
    if os.getenv('SEND', 'no') == 'yes':
        send_text(text)
    return 0


if __name__ == '__main__':
    sys.exit(main())
