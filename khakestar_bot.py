"""ایجنت «خاکستر»: سیگنال و معامله‌ی مجازی یورو/دلار با روش تیرکس. هیچ سفارشی به بروکر نمی‌فرستد.

روزی یک بار اجرا می‌شود؛ فقط اگر خبری باشد پیام می‌دهد، و شنبه‌ها گزارش هفتگی.
env: TELEGRAM_BOT_TOKEN, TELEGRAM_CHAT_ID, DRY_RUN, KHAKESTAR_STORE
"""
import datetime as dt
import json
import os
import sys

import pandas as pd
import requests
import yaml

import khakestar_core as K

HERE = os.path.dirname(os.path.abspath(__file__))
STORE = os.getenv('KHAKESTAR_STORE', os.path.join(HERE, 'datastore', 'khakestar'))
MIN_TRADES = 100                                        # حداقلی که خود خاکستر برای قضاوت می‌گوید (جلسه‌ی ۱۵)
MAX_STALE = pd.Timedelta('4D')


def load_rules(path=os.path.join(HERE, 'rules', 'khakestar.yaml')):
    with open(path, encoding='utf-8') as f:
        return yaml.safe_load(f)


def jalali(d):
    """میلادی → شمسی، مثل ۱۴۰۵/۱۰/۰۴."""
    y, m, day = d.year, d.month, d.day
    cum = [0, 31, 59, 90, 120, 151, 181, 212, 243, 273, 304, 334]
    y2 = y + 1 if m > 2 else y
    n = 355666 + 365 * y + (y2 + 3) // 4 - (y2 + 99) // 100 + (y2 + 399) // 400 + day + cum[m - 1]
    jy = -1595 + 33 * (n // 12053)
    n %= 12053
    jy += 4 * (n // 1461)
    n %= 1461
    if n > 365:
        jy += (n - 1) // 365
        n = (n - 1) % 365
    jm, jd = (1 + n // 31, 1 + n % 31) if n < 186 else (7 + (n - 186) // 30, 1 + (n - 186) % 30)
    return f'{jy}/{jm:02d}/{jd:02d}'


def tidy(raw):
    if isinstance(raw.columns, pd.MultiIndex):
        raw.columns = raw.columns.get_level_values(0)
    b = raw[['Open', 'High', 'Low', 'Close']].dropna()
    b.columns = list('ohlc')
    b.index = K.broker_time(b.index)
    b = b[~b.index.duplicated()].sort_index()
    b = b[b.index.dayofweek < 5]
    ref = b.c.rolling(25, center=True, min_periods=1).median()       # تیک‌های خراب یاهو
    return b[(b.h / ref < 1.03) & (b.l / ref > .97)]


def load_bars(ticker):
    """یک‌ساعته‌ی دو سال (ساختار) + ۵ دقیقه‌ای دو ماه اخیر (اجرای دقیق‌تر)."""
    import yfinance as yf
    h = tidy(yf.download(ticker, period='729d', interval='1h', auto_adjust=True, progress=False))
    m = tidy(yf.download(ticker, period='59d', interval='5m', auto_adjust=True, progress=False))
    if len(h) < 5000 or len(m) < 1000:
        raise RuntimeError(f'داده‌ی {ticker} ناقص است: {len(h)} ساعت، {len(m)} کندل ۵ دقیقه‌ای')
    cut = m.index[0].normalize() + K.DAY
    return pd.concat([h[h.index < cut], m[m.index >= cut]])


def sync(ledger, trades, sym):
    """معامله‌های تازه را وارد دفتر می‌کند و خبرهای جدید را برمی‌گرداند. معامله‌ی بسته دیگر عوض نمی‌شود."""
    news = []
    for t in trades:
        key = f"{sym}:{t['id']}"
        old = ledger.get(key)
        if old and old['status'] == 'closed':
            continue
        if t['status'] == 'pending' and t['setup'] == 'N':
            continue                                    # سطح‌های در انتظار زیادند؛ فقط ورودشان خبر است
        rec = {k: (v.isoformat() if isinstance(v, pd.Timestamp) else v) for k, v in t.items()}
        if old and old.get('opened'):                   # قیمت و زمان ورود ثبت‌شده ثابت می‌ماند
            if t['status'] == 'pending':
                continue
            rec.update({k: old[k] for k in ('entry', 'stop', 'tp1', 'tp2', 'opened')})
        was = old['status'] if old else None
        if t['status'] == 'pending' and was is None:
            news.append(('order', sym, rec))
        if t['status'] in ('open', 'closed') and was in (None, 'pending'):
            news.append(('in', sym, rec))
        if t['status'] == 'closed':
            news.append(('out', sym, rec))
        rec['sym'] = sym
        ledger[key] = rec
    live = {f"{sym}:{t['id']}" for t in trades}
    for key in [k for k, v in ledger.items() if v['sym'] == sym and v['status'] == 'pending' and k not in live]:
        news.append(('expired', sym, ledger.pop(key)))
    return news


def describe(kind, sym, t, rules):
    s, usd = rules['symbols'][sym], rules['risk']['capital_usd'] * rules['risk']['risk_pct']
    f = lambda x: f"{x:.{s['digits']}f}"
    act, name = ('خرید' if t['side'] == 1 else 'فروش'), s['name']
    if kind == 'order':
        return (f"📌 <b>سفارش {act} {name}</b> ({K.SETUPS[t['setup']]})\nقیمت {f(t['entry'])} | حد ضرر {f(t['stop'])}\n"
                f"هدف ۱: {f(t['tp1'])} | هدف ۲: {f(t['tp2'])}")
    if kind == 'in':
        return f"🟢 <b>{act} {name} فعال شد</b> ({K.SETUPS[t['setup']]})\nورود {f(t['entry'])} | حد ضرر {f(t['stop'])} | اهداف {f(t['tp1'])} و {f(t['tp2'])}"
    if kind == 'expired':
        return f"⌛️ سفارش {act} {name} در {f(t['entry'])} بدون فعال‌شدن باطل شد"
    return f"{'✅' if t['R'] > 0 else '🔴'} <b>{act} {name} بسته شد</b> ({t['why']}): {t['R'] * usd:+.0f}$ مجازی ({t['R']:+.1f}R)"


def weekly(ledger, rules, today):
    usd, cap = rules['risk']['capital_usd'] * rules['risk']['risk_pct'], rules['risk']['capital_usd']
    done = [t for t in ledger.values() if t['status'] == 'closed']
    since = (today - dt.timedelta(days=7)).isoformat()
    new, total = [t for t in done if t['closed'] >= since], sum(t['R'] for t in done) * usd
    L = [f'<b>📊 خاکستر: گزارش هفتگی</b> ({jalali(today)})',
         f"این هفته: {len(new)} معامله بسته شد، {sum(t['R'] for t in new) * usd:+.0f}$",
         f'از شروع: {total:+.0f}$ = {total / cap:+.1%} از {cap:,}$ مجازی']
    if done:
        L.append(f"{len(done)} معامله، برد {sum(t['R'] > 0 for t in done) / len(done):.0%}، میانگین {sum(t['R'] for t in done) / len(done):+.2f}R")
    n_open = sum(t['status'] == 'open' for t in ledger.values())
    if n_open:
        L.append(f'معامله‌ی باز: {n_open}')
    L.append(f'تا {MIN_TRADES} معامله برای قضاوت: {MIN_TRADES - len(done)} مانده' if len(done) < MIN_TRADES else
             ('نتیجه بعد از ۱۰۰ معامله: ' + ('مثبت' if total > 0 else 'منفی؛ پیشنهاد: خاموش شود')))
    return '\n'.join(L)


def send(text):
    tok, ok = os.getenv('TELEGRAM_BOT_TOKEN', ''), True
    for c in [c.strip() for c in os.getenv('TELEGRAM_CHAT_ID', '').split(',') if c.strip() not in ('', 'none')]:
        r = requests.post(f'https://api.telegram.org/bot{tok}/sendMessage',
                          data={'chat_id': c, 'text': text, 'parse_mode': 'HTML'}, timeout=20)
        ok &= r.status_code == 200
    return ok


def main():
    dry, rules = os.getenv('DRY_RUN', 'false').lower() == 'true', load_rules()
    now_utc = pd.Timestamp.now('UTC')
    now = K.broker_time(pd.DatetimeIndex([now_utc]))[0]
    path = os.path.join(STORE, 'ledger.json')
    state = json.load(open(path, encoding='utf-8')) if os.path.exists(path) else {'trades': {}, 'weekly': ''}
    news = []
    for sym, s in rules['symbols'].items():
        b = load_bars(s['yahoo'])
        if now - b.index[-1] > MAX_STALE:
            raise RuntimeError(f'داده‌ی {sym} قدیمی است: {b.index[-1]}')
        live = pd.Timestamp(rules['live_from'])
        trades = K.run(b, s, rules['core'], now, live)
        trades = [t for t in trades if t['status'] != 'pending' or now >= live]
        print(sym, len(b), 'bars to', b.index[-1], '|', len(trades), 'trades/orders')
        news += sync(state['trades'], trades, sym)
    today = now_utc.tz_convert('Asia/Tehran').date()
    parts = [describe(k, s, t, rules) for k, s, t in news]
    if parts:
        parts.insert(0, f'<b>🔥 خاکستر</b> | {jalali(today)} | معامله‌ی مجازی')
    is_week = today.weekday() == 5 and state['weekly'] != today.isoformat() and now >= pd.Timestamp(rules['live_from'])
    if is_week:
        parts.append(weekly(state['trades'], rules, today))
    msg = '\n\n'.join(parts)
    print(msg or 'خبری نیست')
    if dry:
        return
    if msg and not send(msg):
        sys.exit('ارسال تلگرام ناموفق بود؛ دفتر ذخیره نشد تا دفعه‌ی بعد دوباره گفته شود')
    if is_week:
        state['weekly'] = today.isoformat()
    os.makedirs(STORE, exist_ok=True)
    with open(path, 'w', encoding='utf-8') as f:
        json.dump(state, f, ensure_ascii=False, indent=1)


if __name__ == '__main__':
    main()
