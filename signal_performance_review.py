"""بررسی روزانه عملکرد ربات‌های «سیگنال خرید» و «سیگنال فروش».

هر روز کاری اجرا می‌شود:
  ۱. موقعیت‌های باز هر دو ربات (از Alpaca + state files)
  ۲. معاملات بسته‌شده (از closed در state files)
  ۳. آمار کلی: نرخ برد، میانگین بازده، بیشترین ضرر
  ۴. بررسی کیفیت سیگنال‌ها (از history.csv)
  ۵. پیشنهاد بهبود با دلیل
  ۶. ارسال گزارش فارسی به تلگرام

استفاده:
  python signal_performance_review.py           # اجرای واقعی (ارسال تلگرام)
  DRY_RUN=true python signal_performance_review.py  # فقط چاپ
"""
import datetime as dt
import io
import json
import math
import os
import sys
import csv

import requests
import yaml

ROOT = os.path.dirname(os.path.abspath(__file__))
STORE = os.getenv('DATASTORE', 'datastore')
ENDPOINT = (os.getenv('ALPACA_ENDPOINT') or 'https://paper-api.alpaca.markets/v2').rstrip('/')
if not ENDPOINT.endswith('/v2'):
    ENDPOINT += '/v2'
H = {'APCA-API-KEY-ID': os.getenv('ALPACA_KEY', ''), 'APCA-API-SECRET-KEY': os.getenv('ALPACA_SECRET', '')}
DRY = os.getenv('DRY_RUN', 'false').lower() == 'true'

GROWTH_SIGNAL_HISTORY = 'https://raw.githubusercontent.com/hsalehi10087/stock-scanner/main/data/growth_signal/history.csv'
LOSERS_TODAY = 'https://raw.githubusercontent.com/hsalehi10087/stock-scanner/main/data/losers_signal/today.json'
FUND_DECLINE_TODAY = 'https://raw.githubusercontent.com/hsalehi10087/stock-scanner/main/data/fund_decline_signal/today.json'
GROWTH_TODAY = 'https://raw.githubusercontent.com/hsalehi10087/stock-scanner/main/data/growth_signal/today.json'


def fa(x):
    return str(x).translate(str.maketrans('0123456789.-', '۰۱۲۳۴۵۶۷۸۹٫−'))


def pct(v):
    sign = '+' if v >= 0 else ''
    return f"{sign}{v:.1f}٪"


def fa_pct(v):
    return fa(pct(v))


# ---- Alpaca ----
def get_account():
    try:
        r = requests.get(f'{ENDPOINT}/account', headers=H, timeout=15)
        r.raise_for_status()
        return r.json()
    except Exception as e:
        print('account error:', e)
        return {}


def get_positions():
    try:
        r = requests.get(f'{ENDPOINT}/positions', headers=H, timeout=15)
        r.raise_for_status()
        return {p['symbol']: p for p in r.json()}
    except Exception as e:
        print('positions error:', e)
        return {}


def get_price(sym):
    """قیمت فعلی از Alpaca trades/latest."""
    try:
        r = requests.get(f'https://data.alpaca.markets/v2/stocks/{sym}/trades/latest',
                         headers=H, timeout=10)
        if r.status_code == 200:
            return float(r.json().get('trade', {}).get('p', 0) or 0)
    except Exception:
        pass
    return 0.0


# ---- State files ----
def load_state(path):
    full = os.path.join(STORE, path)
    if os.path.exists(full):
        return json.load(open(full, encoding='utf-8'))
    return {'lots': [], 'closed': [], 'processed': []}


# ---- Signal history ----
def fetch_growth_history():
    """تاریخچه‌ی سیگنال‌های خرید از GitHub."""
    try:
        r = requests.get(GROWTH_SIGNAL_HISTORY, timeout=20)
        r.raise_for_status()
        return list(csv.DictReader(io.StringIO(r.text)))
    except Exception as e:
        print('history fetch error:', e)
        return []


def fetch_today_signal(url):
    try:
        r = requests.get(url, timeout=15)
        r.raise_for_status()
        d = r.json()
        return d.get('date', ''), d.get('signals', [])
    except Exception:
        return '', []


# ---- تحلیل موقعیت‌های باز ----
def analyze_open_positions(lots, positions, label):
    """جزئیات هر موقعیت باز با سود/زیان فعلی."""
    rows = []
    total_pnl = 0.0
    for lot in lots:
        t = lot['ticker']
        entry = float(lot.get('entry', 0))
        qty = int(lot.get('qty', 0))
        is_short = qty < 0  # برای short decline
        abs_qty = abs(qty)

        # قیمت از Alpaca یا lot
        pos = positions.get(t, {})
        cur_price = float(pos.get('current_price', 0) or 0)
        if not cur_price:
            cur_price = get_price(t)

        if entry and cur_price:
            if is_short:
                ret_pct = (entry - cur_price) / entry * 100  # شورت: سود اگر قیمت افتاد
            else:
                ret_pct = (cur_price - entry) / entry * 100
            pnl = (cur_price - entry) * abs_qty * (-1 if is_short else 1)
        else:
            ret_pct = 0.0
            pnl = 0.0

        total_pnl += pnl
        days_held = (dt.date.today() - dt.date.fromisoformat(lot['date'])).days
        rows.append({
            'ticker': t,
            'entry': entry,
            'cur': cur_price,
            'ret_pct': ret_pct,
            'pnl': pnl,
            'days': days_held,
        })
    return rows, total_pnl


# ---- تحلیل معاملات بسته ----
def analyze_closed(closed, label):
    """آمار معاملات بسته‌شده."""
    if not closed:
        return {'count': 0, 'wins': 0, 'losses': 0, 'avg_ret': 0, 'best': 0, 'worst': 0, 'total_pnl': 0}
    rets = []
    for c in closed:
        entry = float(c.get('entry', 0) or 0)
        exit_p = float(c.get('exit_price', 0) or 0)
        qty = int(c.get('qty', 1))
        is_short = qty < 0
        abs_qty = abs(qty)
        if entry and exit_p:
            if is_short:
                ret_pct = (entry - exit_p) / entry * 100
            else:
                ret_pct = (exit_p - entry) / entry * 100
            pnl = (exit_p - entry) * abs_qty * (-1 if is_short else 1)
            rets.append({'ret': ret_pct, 'pnl': pnl, 'reason': c.get('reason', '')})
    if not rets:
        return {'count': len(closed), 'wins': 0, 'losses': 0, 'avg_ret': 0, 'best': 0, 'worst': 0, 'total_pnl': 0}

    wins = sum(1 for r in rets if r['ret'] > 0)
    losses = sum(1 for r in rets if r['ret'] <= 0)
    return {
        'count': len(rets),
        'wins': wins,
        'losses': losses,
        'win_rate': wins / len(rets) * 100 if rets else 0,
        'avg_ret': sum(r['ret'] for r in rets) / len(rets),
        'best': max(r['ret'] for r in rets),
        'worst': min(r['ret'] for r in rets),
        'total_pnl': sum(r['pnl'] for r in rets),
        'by_reason': _count_reasons(rets),
    }


def _count_reasons(rets):
    from collections import Counter
    return dict(Counter(r['reason'] for r in rets if r['reason']).most_common(5))


# ---- تحلیل کیفیت سیگنال‌های خرید ----
def analyze_signal_quality(history_rows):
    """بررسی توزیع و کیفیت سیگنال‌های خرید."""
    us = [r for r in history_rows if r.get('market') == 'us']
    if not us:
        return {}

    from collections import Counter
    qual = Counter(r.get('quality', '0') for r in us)
    setups = Counter(r.get('setups', '') for r in us)
    funds = Counter(r.get('fundamentals', '') for r in us)
    dates = sorted(set(r['date'] for r in us), reverse=True)
    per_day = Counter(r['date'] for r in us)
    avg_per_day = sum(per_day.values()) / len(per_day) if per_day else 0

    return {
        'total': len(us),
        'distinct_days': len(dates),
        'avg_per_day': round(avg_per_day, 1),
        'quality_dist': dict(sorted(qual.items())),
        'top_setups': setups.most_common(3),
        'top_funds': funds.most_common(3),
        'latest_date': dates[0] if dates else '',
        'signals_last_week': sum(per_day[d] for d in dates if d >= str(dt.date.today() - dt.timedelta(days=7))),
    }


# ---- پیشنهاد بهبود ----
def generate_improvements(growth_closed, short_closed, growth_open, short_open, sig_quality, today_growth, today_losers):
    """تولید پیشنهادات بهبود بر اساس داده‌های واقعی."""
    issues = []
    fixes = []

    today = dt.date.today().isoformat()

    # ۱. بررسی تعداد سیگنال
    avg_per_day = sig_quality.get('avg_per_day', 0)
    if avg_per_day < 3:
        issues.append(f"تعداد سیگنال خرید کم است (میانگین {avg_per_day:.1f} در روز)")
        fixes.append("🔧 کاهش آستانه‌ی quality از ۳ به ۲؛ یا گسترش به بازارهای کانادا و آلمان")

    if not today_growth:
        issues.append("امروز هیچ سیگنال خریدی وجود ندارد")
        fixes.append("🔧 بررسی اینکه آیا growth_signal workflow به‌درستی اجرا شده")

    if not today_losers:
        issues.append("امروز هیچ سیگنال فروشی وجود ندارد")
        fixes.append("🔧 بررسی اینکه آیا us_losers و us_fund_decline workflow اجرا شده")

    # ۲. بررسی نرخ برد
    gc = growth_closed
    if gc.get('count', 0) >= 5:
        wr = gc.get('win_rate', 0)
        if wr < 40:
            issues.append(f"نرخ برد ربات خرید پایین است ({wr:.0f}٪)")
            fixes.append("🔧 افزایش min_profit_streak از ۲ به ۳؛ یا افزایش min_price_usd به ۱۰ دلار")
        avg_r = gc.get('avg_ret', 0)
        if avg_r < -2:
            issues.append(f"میانگین بازده ربات خرید منفی است ({avg_r:.1f}٪)")
            fixes.append("🔧 کاهش stop_loss_pct از ۱۵٪ به ۱۰٪ تا ضررها کوچک‌تر شوند")

    sc = short_closed
    if sc.get('count', 0) >= 5:
        wr = sc.get('win_rate', 0)
        if wr < 40:
            issues.append(f"نرخ برد ربات فروش پایین است ({wr:.0f}٪)")
            fixes.append("🔧 افزایش min_decline_streak از ۱ به ۲؛ یا محدود کردن به سهام با حجم بالا")

    # ۳. بررسی توزیع کیفیت سیگنال
    qual = sig_quality.get('quality_dist', {})
    low_q = sum(int(v) for k, v in qual.items() if str(k) in ('1', '2'))
    total_q = sum(int(v) for v in qual.values()) or 1
    if low_q / total_q > 0.2:
        issues.append(f"سیگنال‌های کم‌کیفیت (quality ≤ ۲) زیاد هستند ({low_q}/{total_q})")
        fixes.append("🔧 اضافه کردن فیلتر min_quality: 3 به growth_bot.yaml")

    # ۴. موقعیت‌های باز با ضرر زیاد
    bad_open = [p for p in growth_open if p['ret_pct'] < -10]
    if bad_open:
        tickers = ', '.join(p['ticker'] for p in bad_open[:3])
        issues.append(f"موقعیت‌های باز با ضرر بیش از ۱۰٪: {tickers}")
        fixes.append("🔧 بررسی دستی این سهم‌ها — اگر بنیاد تغییر کرده زودتر خارج شوید")

    # ۵. موقعیت‌های شورت باز با ضرر
    bad_short = [p for p in short_open if p['ret_pct'] < -8]
    if bad_short:
        tickers = ', '.join(p['ticker'] for p in bad_short[:3])
        issues.append(f"شورت‌های باز در ضرر بیش از ۸٪: {tickers}")
        fixes.append("🔧 کاهش stop_loss_pct ربات فروش از ۱۵٪ به ۱۰٪")

    # ۶. اگر هیچ مشکلی نبود
    if not issues:
        issues.append("مشکل خاصی یافت نشد — هنوز داده کافی نیست")
        fixes.append("🔧 ادامه‌ی جمع‌آوری داده — حداقل ۲۰ معامله بسته برای قضاوت")

    return issues, fixes


# ---- فرمت گزارش تلگرام ----
def build_message(today, account, growth_open_rows, growth_total_pnl, growth_closed_stats,
                  short_open_rows, short_total_pnl, short_closed_stats,
                  sig_quality, issues, fixes):
    equity = float(account.get('equity', 0))
    day_pnl = float(account.get('unrealized_pl', 0) or 0)

    lines = [
        f"📊 *گزارش روزانه ربات‌های سیگنال*",
        f"📅 {fa(today)}",
        "",
        f"💼 *حساب کل:* {fa(f'{equity:,.0f}')} دلار",
        "",
    ]

    # ---- سیگنال خرید ----
    lines.append("🟢 *ربات سیگنال خرید*")
    if growth_open_rows:
        lines.append(f"  موقعیت‌های باز: {fa(len(growth_open_rows))}")
        for p in sorted(growth_open_rows, key=lambda x: x['ret_pct']):
            emoji = '🔴' if p['ret_pct'] < 0 else '🟢'
            lines.append(f"  {emoji} {p['ticker']}: {fa_pct(p['ret_pct'])} ({fa(p['days'])} روز)")
        lines.append(f"  سود/زیان باز: {fa(f'{growth_total_pnl:+.0f}')} دلار")
    else:
        lines.append("  هیچ موقعیت بازی ندارد")

    gc = growth_closed_stats
    if gc.get('count', 0) > 0:
        wr_g = f"{gc.get('win_rate', 0):.0f}"
        avg_g = f"{gc.get('total_pnl', 0):+.0f}"
        lines.append(f"  معاملات بسته: {fa(gc['count'])} تا — نرخ برد: {fa(wr_g)}٪")
        lines.append(f"  میانگین بازده: {fa_pct(gc.get('avg_ret', 0))} | بهترین: {fa_pct(gc.get('best', 0))} | بدترین: {fa_pct(gc.get('worst', 0))}")
        lines.append(f"  جمع سود/زیان بسته: {fa(avg_g)} دلار")
    else:
        lines.append("  هنوز معامله‌ای بسته نشده")
    lines.append("")

    # ---- سیگنال فروش ----
    lines.append("🔴 *ربات سیگنال فروش (شورت)*")
    if short_open_rows:
        lines.append(f"  موقعیت‌های باز: {fa(len(short_open_rows))}")
        for p in sorted(short_open_rows, key=lambda x: x['ret_pct']):
            emoji = '🔴' if p['ret_pct'] < 0 else '🟢'
            lines.append(f"  {emoji} {p['ticker']}: {fa_pct(p['ret_pct'])} ({fa(p['days'])} روز)")
        lines.append(f"  سود/زیان باز: {fa(f'{short_total_pnl:+.0f}')} دلار")
    else:
        lines.append("  هیچ موقعیت بازی ندارد")

    sc = short_closed_stats
    if sc.get('count', 0) > 0:
        wr_s = f"{sc.get('win_rate', 0):.0f}"
        avg_s = f"{sc.get('total_pnl', 0):+.0f}"
        lines.append(f"  معاملات بسته: {fa(sc['count'])} تا — نرخ برد: {fa(wr_s)}٪")
        lines.append(f"  میانگین بازده: {fa_pct(sc.get('avg_ret', 0))} | بهترین: {fa_pct(sc.get('best', 0))} | بدترین: {fa_pct(sc.get('worst', 0))}")
        lines.append(f"  جمع سود/زیان بسته: {fa(avg_s)} دلار")
    else:
        lines.append("  هنوز معامله‌ای بسته نشده")
    lines.append("")

    # ---- کیفیت سیگنال‌ها ----
    lines.append("📈 *کیفیت سیگنال‌ها (تاریخی)*")
    lines.append(f"  کل سیگنال خرید آمریکا: {fa(sig_quality.get('total', 0))} تا در {fa(sig_quality.get('distinct_days', 0))} روز")
    lines.append(f"  میانگین روزانه: {fa(str(sig_quality.get('avg_per_day', 0)))} سیگنال")
    lines.append(f"  هفته‌ی گذشته: {fa(sig_quality.get('signals_last_week', 0))} سیگنال")
    lines.append("")

    # ---- مشکلات و پیشنهادات ----
    lines.append("⚠️ *مشکلات شناسایی‌شده*")
    for i, issue in enumerate(issues, 1):
        lines.append(f"  {fa(str(i))}. {issue}")
    lines.append("")
    lines.append("🛠 *پیشنهاد بهبود*")
    for fix in fixes:
        lines.append(f"  {fix}")

    return '\n'.join(lines)


def send_telegram(msg):
    tok = os.getenv('TELEGRAM_TOKEN', '')
    cid = os.getenv('TELEGRAM_CHAT_ID', '')
    if not tok or not cid:
        print('No TELEGRAM_TOKEN/CHAT_ID')
        return
    try:
        r = requests.post(f'https://api.telegram.org/bot{tok}/sendMessage',
                          json={'chat_id': cid, 'text': msg, 'parse_mode': 'Markdown'},
                          timeout=20)
        r.raise_for_status()
        print('Telegram sent ✓')
    except Exception as e:
        print('Telegram error:', e)


# ---- main ----
def main():
    today = dt.date.today().isoformat()
    print(f'=== signal_performance_review {today} ===')

    account = get_account()
    positions = get_positions()

    # state files
    growth_state = load_state('growth/state.json')
    short_state = load_state('decline_short/state.json')

    # موقعیت‌های باز
    growth_open, growth_total_pnl = analyze_open_positions(
        growth_state['lots'], positions, 'سیگنال خرید')
    short_open, short_total_pnl = analyze_open_positions(
        [dict(l, qty=-abs(l.get('qty', 1))) for l in short_state['lots']],
        positions, 'سیگنال فروش')

    # معاملات بسته
    growth_closed_stats = analyze_closed(growth_state['closed'], 'سیگنال خرید')
    short_closed_stats = analyze_closed(short_state['closed'], 'سیگنال فروش')

    # کیفیت سیگنال
    history = fetch_growth_history()
    sig_quality = analyze_signal_quality(history)

    # سیگنال‌های امروز
    _, today_growth = fetch_today_signal(GROWTH_TODAY)
    _, today_losers = fetch_today_signal(LOSERS_TODAY)

    # پیشنهاد
    issues, fixes = generate_improvements(
        growth_closed_stats, short_closed_stats,
        growth_open, short_open,
        sig_quality, today_growth, today_losers)

    # گزارش
    msg = build_message(
        today, account,
        growth_open, growth_total_pnl, growth_closed_stats,
        short_open, short_total_pnl, short_closed_stats,
        sig_quality, issues, fixes)

    print(msg)

    if not DRY:
        send_telegram(msg)
    else:
        print('\n[DRY_RUN — پیام ارسال نشد]')


if __name__ == '__main__':
    main()
