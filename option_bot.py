"""«ربات آپشن»: اسپرد اختیار ریسک‌محدود (call و put، خرید و فروش) روی سهام/ETFهای نقدشونده.

هر روز: روند و مومنتوم از میله‌های روزانه ← انتخاب استراتژی ← پیدا کردن پاها از زنجیره‌ی واقعی Alpaca ←
دفتر آزمایشی (بدون سفارش واقعی) ← گزارش تصویری تلگرام (option_image.py): هر سیگنال به‌همراه دلیلش + وضعیت دفتر.
SEND=no: فقط تصویر ساخته می‌شود؛ نه ارسال و نه ذخیره‌ی دفتر.
استراتژی‌ها:
  bull_put_credit   روند صعودی + اصلاح کوتاه (RSI ۴۰–۶۵): فروش اسپرد پوت (دریافت پریمیوم)
  bear_call_credit  روند نزولی + برگشت کوتاه (RSI ۳۵–۶۰): فروش اسپرد کال
  bull_call_debit   روند صعودی + مومنتوم قوی: خرید اسپرد کال
  bear_put_debit    روند نزولی + شکست قیمت: خرید اسپرد پوت
وضعیت: datastore/option/state.json {open, closed, signals, started}
"""
import datetime as dt
import json
import os
import re
import struct
import sys
import time

import requests
import yaml

import option_image

ROOT = os.path.dirname(os.path.abspath(__file__))
STORE = os.getenv('DATASTORE', 'datastore')
STATE = os.path.join(STORE, 'option', 'state.json')
DATA = 'https://data.alpaca.markets'
H = {'APCA-API-KEY-ID': os.getenv('ALPACA_KEY', ''), 'APCA-API-SECRET-KEY': os.getenv('ALPACA_SECRET', '')}
NAMES = {'bull_put_credit': 'فروش اسپرد پوت (صعودی)', 'bear_call_credit': 'فروش اسپرد کال (نزولی)',
         'bull_call_debit': 'خرید اسپرد کال (صعودی)', 'bear_put_debit': 'خرید اسپرد پوت (نزولی)'}


def fa(x):
    return str(x).translate(str.maketrans('0123456789.-', '۰۱۲۳۴۵۶۷۸۹٫−'))


def load_rules(path=os.path.join(ROOT, 'rules', 'option_bot.yaml')):
    r = yaml.safe_load(open(path, encoding='utf-8'))
    if not str(r['stage']).startswith('paper'):
        raise ValueError('option_bot: only paper stage')
    if not (0 < r['risk_per_trade_usd'] <= r['capital_usd'] * 0.1 and 1 <= r['max_positions'] <= 20):
        raise ValueError('option_bot rules out of range')
    return r


# ---------------------------------------------------------------- منطق خالص
def sma(v, n):
    return sum(v[-n:]) / n if len(v) >= n else None


def rsi(v, n=14):
    if len(v) < n + 1:
        return None
    g = [max(v[i] - v[i - 1], 0) for i in range(len(v) - n, len(v))]
    l = [max(v[i - 1] - v[i], 0) for i in range(len(v) - n, len(v))]
    ag, al = sum(g) / n, sum(l) / n
    return 100.0 if al == 0 else 100 - 100 / (1 + ag / al)


def pick_strategy(closes):
    """(استراتژی, دلیل فارسی) یا (None, دلیل ردشدن). فقط از قیمت‌های تا امروز استفاده می‌کند."""
    if len(closes) < 205:
        return None, 'تاریخچه کافی نیست'
    c = closes[-1]
    s50, s200, r = sma(closes, 50), sma(closes, 200), rsi(closes)
    ret20 = c / closes[-21] - 1
    hi20 = max(closes[-20:])
    up = c > s50 > s200
    down = c < s50 < s200
    info = f'قیمت {c:.2f}، میانگین۵۰ {s50:.2f}، میانگین۲۰۰ {s200:.2f}، RSI {r:.0f}، ۲۰روزه {ret20 * 100:+.1f}٪'
    if up and r > 60 and ret20 > 0.05 and c >= hi20 * 0.98:
        return 'bull_call_debit', 'روند صعودی + مومنتوم قوی نزدیک سقف ۲۰روزه — ' + info
    if up and 40 <= r <= 65:
        return 'bull_put_credit', 'روند صعودی و اصلاح کوتاه؛ فروش پوت دورتر از قیمت برای دریافت پریمیوم — ' + info
    if down and r < 40 and ret20 < -0.05 and c <= min(closes[-20:]) * 1.02:
        return 'bear_put_debit', 'روند نزولی + شکست قیمت نزدیک کف ۲۰روزه — ' + info
    if down and 35 <= r <= 60:
        return 'bear_call_credit', 'روند نزولی و برگشت کوتاه؛ فروش کال دورتر از قیمت — ' + info
    return None, 'سیگنال واضح نیست — ' + info


OCC = re.compile(r'^([A-Z]{1,6})(\d{6})([CP])(\d{8})$')


def parse_occ(sym):
    m = OCC.match(sym)
    if not m:
        return None
    return {'root': m.group(1), 'expiry': dt.datetime.strptime(m.group(2), '%y%m%d').date(),
            'type': m.group(3), 'strike': int(m.group(4)) / 1000}


def mid(q):
    b, a = q.get('bp') or 0, q.get('ap') or 0
    return (a + b) / 2 if a > 0 and b > 0 else None


def liquid(snap, rules):
    q = snap.get('latestQuote') or {}
    m = mid(q)
    return m is not None and m >= rules.get('min_leg_mid', 0) and (q['ap'] - q['bp']) / m <= rules['max_rel_spread']


def build_spread(strategy, chain, today, rules):
    """chain: {occ: snapshot(dict با latestQuote, greeks.delta)}. خروجی: دیکشنری معامله یا None."""
    kind = 'P' if strategy in ('bull_put_credit', 'bear_put_debit') else 'C'
    credit = strategy.endswith('credit')
    rows = []
    for occ, sn in chain.items():
        o = parse_occ(occ)
        d = (sn.get('greeks') or {}).get('delta')
        if not o or o['type'] != kind or d is None or not liquid(sn, rules):
            continue
        dte = (o['expiry'] - today).days
        if rules['min_dte'] <= dte <= rules['max_dte']:
            rows.append((o, abs(float(d)), mid(sn['latestQuote']), occ, dte, sn.get('impliedVolatility')))
    if not rows:
        return None
    exp = min({r[0]['expiry'] for r in rows}, key=lambda e: abs((e - today).days - 36))
    rows = [r for r in rows if r[0]['expiry'] == exp]
    tgt_short = rules['short_delta'] if credit else rules['short_delta_debit']
    tgt_a = tgt_short if credit else rules['long_delta_debit']
    near = lambda t: min(rows, key=lambda r: abs(r[1] - t))
    a = near(tgt_a)                                   # پای اصلی: فروخته (اعتباری) یا خریده (بدهکار)
    b_t = tgt_short if not credit else None
    if credit:                                        # پای محافظ: خریده‌شده دورتر از پول
        cand = [r for r in rows if (r[0]['strike'] < a[0]['strike'] if kind == 'P' else r[0]['strike'] > a[0]['strike'])]
        if not cand:
            return None
        width_t = max(1.0, a[0]['strike'] * 0.03)
        b = min(cand, key=lambda r: abs(abs(r[0]['strike'] - a[0]['strike']) - width_t))
    else:                                             # پای فروخته‌شده دورتر برای کاهش هزینه
        b = near(b_t)
        cap = rules['risk_per_trade_usd'] / 100
        far = (lambda r: r[0]['strike'] > a[0]['strike']) if kind == 'C' else (lambda r: r[0]['strike'] < a[0]['strike'])

        def fits(r):
            w, n = abs(r[0]['strike'] - a[0]['strike']), a[2] - r[2]
            return far(r) and w > 0 and 0 < n <= cap and n <= rules['debit_max_frac'] * w
        if not fits(b):                               # گران بود: باریک‌ترین اسپردی که در سقف ریسک جا شود
            alt = sorted([r for r in rows if fits(r)], key=lambda r: abs(r[1] - b_t))
            if alt:
                b = alt[0]
        if b[0]['strike'] == a[0]['strike']:
            return None
    width = abs(a[0]['strike'] - b[0]['strike'])
    if width <= 0:
        return None
    if credit:
        net = a[2] - b[2]                             # اعتبار دریافتی هر سهم
        if net <= 0 or net < rules['credit_min_frac'] * width:
            return None
        max_loss, max_gain = width - net, net
    else:
        net = a[2] - b[2]                             # هزینه‌ی پرداختی
        if net <= 0 or net > rules['debit_max_frac'] * width or (kind == 'P') != (a[0]['strike'] > b[0]['strike']):
            return None
        max_loss, max_gain = net, width - net
    ka, kb = a[0]['strike'], b[0]['strike']
    be = ka - net if kind == 'P' else ka + net        # قیمت سربه‌سر سهم در سررسید
    d_be = min(max(a[1] + (b[1] - a[1]) * (be - ka) / (kb - ka), 0.0), 1.0)   # احتمال تقریبی رسیدن به سربه‌سر (از دلتا)
    pop = (1 - d_be) if credit else d_be
    if max_loss <= 0 or max_gain <= 0 or max_gain / max_loss > rules.get('max_reward_risk', 1e9):
        return None
    score = (pop * max_gain - (1 - pop) * max_loss) / max_loss
    atm = min(rows, key=lambda r: abs(r[1] - 0.5))[5]
    return {'strategy': strategy, 'expiry': str(exp), 'be': round(be, 2), 'pop': round(pop * 100), 'delta_b': round(b[1], 2),
            'score': round(score, 3), 'iv_atm': atm, 'dte': a[4], 'kind': kind, 'width': round(width, 2),
            'leg_a': a[3], 'leg_b': b[3], 'sell_a': credit, 'entry_net': round(net, 3),
            'max_loss': round(max_loss, 3), 'max_gain': round(max_gain, 3), 'delta_a': round(a[1], 2)}


def spread_value(pos, quotes):
    """ارزش فعلی اسپرد هر سهم (هزینه‌ی بستن برای اعتباری، ارزش فروش برای بدهکار) از قیمت میانه."""
    ma, mb = mid(quotes.get(pos['leg_a']) or {}), mid(quotes.get(pos['leg_b']) or {})
    return None if ma is None or mb is None else round(ma - mb, 3)


def exit_reason(pos, val, today, rules):
    if val is None:
        return None
    n = pos['entry_net']
    if pos['sell_a']:                                 # اعتباری: val = هزینه‌ی بستن
        if val <= n * (1 - rules['credit_take_profit']):
            return 'سود ۵۰٪ حداکثر'
        if val >= n * rules['credit_stop_mult']:
            return 'حد ضرر (هزینه‌ی بستن ۲ برابر اعتبار)'
    else:                                             # بدهکار: val = ارزش فروش
        if val >= n * (1 + rules['debit_take_profit']):
            return 'سود ۶۰٪'
        if val <= n * (1 - rules['debit_stop']):
            return 'حد ضرر ۵۰٪'
    if (dt.date.fromisoformat(pos['expiry']) - today).days <= rules['exit_dte']:
        return 'نزدیک سررسید (≤۷ روز)'
    return None


def pnl_per_share(pos, val):
    return (pos['entry_net'] - val) if pos['sell_a'] else (val - pos['entry_net'])


def reject_reason(strategy, chain, today, rules):
    """چرا اسپرد ساخته نشد (فقط برای توضیح در گزارش؛ قانون‌ها عوض نمی‌شوند)."""
    loose = build_spread(strategy, chain, today, {**rules, 'credit_min_frac': 0, 'debit_max_frac': 1})
    if not loose:
        return 'قرارداد نقدشونده پیدا نشد'
    frac = round(loose['entry_net'] / loose['width'] * 100)
    if strategy.endswith('credit'):
        return f"پول دریافتی کم بود: {fa(frac)}٪ فاصله‌ی دو قیمت (حداقل {fa(round(rules['credit_min_frac'] * 100))}٪)"
    return f"گران بود: {fa(frac)}٪ فاصله‌ی دو قیمت (حداکثر {fa(round(rules['debit_max_frac'] * 100))}٪)"


def qty_for(spread, rules):
    return int(rules['risk_per_trade_usd'] // (spread['max_loss'] * 100))


# ---------------------------------------------------------------- Alpaca
def get(path, **params):
    for i in range(4):
        r = requests.get(DATA + path, headers=H, params=params, timeout=40)
        if r.status_code != 429:
            break
        time.sleep(3 * (i + 1))
    r.raise_for_status()
    return r.json()


def daily_closes(sym, n=260):
    start = str(dt.date.today() - dt.timedelta(days=int(n * 1.6)))
    js = get('/v2/stocks/bars', symbols=sym, timeframe='1Day', start=start, limit=1000, feed='iex', adjustment='split')
    return [float(b['c']) for b in (js.get('bars') or {}).get(sym, [])]


def load_universe(rules):
    """همه‌ی سهام/ETF آپشن‌دار Alpaca؛ اگر نشد، فهرست ثابت قانون‌ها."""
    base = list(rules['universe'])
    if not rules.get('dynamic_universe'):
        return base
    try:
        r = requests.get('https://paper-api.alpaca.markets/v2/assets', headers=H, timeout=90,
                         params={'status': 'active', 'asset_class': 'us_equity', 'attributes': 'options_enabled'})
        r.raise_for_status()
        syms = [a['symbol'] for a in r.json() if a.get('tradable') and re.fullmatch(r'[A-Z]{1,5}', a['symbol'])]
    except Exception as e:
        print('⚠️ assets', type(e).__name__)
        return base
    return sorted(set(syms) | set(base)) if len(syms) > 100 else base


def bulk_bars(symbols, n=260):
    """{sym: (closes, avg20 dollar volume)} با درخواست‌های گروهی (۲۰۰ نماد در هر درخواست)."""
    start = str(dt.date.today() - dt.timedelta(days=int(n * 1.6)))
    raw = {}
    for i in range(0, len(symbols), 200):
        tok = None
        for _ in range(40):
            p = {'symbols': ','.join(symbols[i:i + 200]), 'timeframe': '1Day', 'start': start, 'limit': 10000,
                 'feed': 'iex', 'adjustment': 'split'}
            if tok:
                p['page_token'] = tok
            js = get('/v2/stocks/bars', **p)
            for sym, bars in (js.get('bars') or {}).items():
                raw.setdefault(sym, []).extend(bars)
            tok = js.get('next_page_token')
            if not tok:
                break
    out = {}
    for sym, bars in raw.items():
        c = [float(b['c']) for b in bars]
        dv = [float(b['c']) * float(b.get('v') or 0) for b in bars[-20:]]
        out[sym] = (c, sum(dv) / len(dv) if dv else 0)
    return out


def option_chain(sym, kind, today, rules):
    lo = str(today + dt.timedelta(days=rules['min_dte'] - 2))
    hi = str(today + dt.timedelta(days=rules['max_dte'] + 2))
    out, tok = {}, None
    for _ in range(6):
        p = {'feed': 'indicative', 'type': 'put' if kind == 'P' else 'call', 'expiration_date_gte': lo,
             'expiration_date_lte': hi, 'limit': 1000}
        if tok:
            p['page_token'] = tok
        js = get(f'/v1beta1/options/snapshots/{sym}', **p)
        out.update(js.get('snapshots') or {})
        tok = js.get('next_page_token')
        if not tok:
            break
    return out


def quotes_for(syms):
    out = {}
    syms = sorted(set(syms))
    for i in range(0, len(syms), 100):
        js = get('/v1beta1/options/snapshots', symbols=','.join(syms[i:i + 100]), feed='indicative')
        for s, sn in (js.get('snapshots') or {}).items():
            out[s] = sn.get('latestQuote') or {}
    return out


def send_photo(path):
    tok = os.getenv('TELEGRAM_BOT_TOKEN', '')
    chats = [c.strip() for c in os.getenv('TELEGRAM_CHAT_ID', '').split(',') if c.strip() and c.strip() != 'none']
    if not tok or not chats:
        raise RuntimeError('option_bot: Telegram secrets are missing')
    with open(path, 'rb') as f:
        w, h = struct.unpack('>II', f.read(24)[16:24])
    big = w + h > 9500
    root, ext = os.path.splitext(path)
    hq = root + '_hq' + ext                           # نسخه‌ی اصلی بدون فشرده‌سازی تلگرام
    for c in chats:
        with open(path, 'rb') as f:
            r = requests.post(f'https://api.telegram.org/bot{tok}/' + ('sendDocument' if big else 'sendPhoto'), timeout=60,
                              data={'chat_id': c, 'caption': '🎯 موقعیت‌های آپشن آمریکا'},
                              files={'document' if big else 'photo': f})
        if not r.ok:                                  # پیام خطا بدون URL (توکن در آن است)
            raise RuntimeError(f'Telegram HTTP {r.status_code}: {r.text[:200]}')
        if os.path.exists(hq) and os.path.getsize(hq) < 45_000_000:
            with open(hq, 'rb') as f:                 # شکست این فایل نباید ثبت دفتر را خراب کند
                r = requests.post(f'https://api.telegram.org/bot{tok}/sendDocument', timeout=120,
                                  data={'chat_id': c, 'caption': '🖼 نسخه‌ی با کیفیت بالا (برای بزرگ‌نمایی)'},
                                  files={'document': ('options_hq.png', f)})
            if not r.ok:
                print(f'option_bot: hq document failed HTTP {r.status_code}')


def market_open():
    r = requests.get('https://paper-api.alpaca.markets/v2/clock', headers=H, timeout=30)
    r.raise_for_status()
    return bool(r.json()['is_open'])


FH = 'https://finnhub.io/api/v1'


def fh(path, **params):
    key = os.getenv('FINNHUB_KEY', '')
    if not key:
        return None
    time.sleep(1.1)                                   # سقف رایگان: ۶۰ درخواست در دقیقه
    try:
        r = requests.get(FH + path, params={**params, 'token': key}, timeout=20)
        r.raise_for_status()
        return r.json()
    except Exception as e:                            # آدرس (و توکن) چاپ نشود
        print('finnhub', path, type(e).__name__)
        return None


def next_earnings(sym, today, until):
    """تاریخ نزدیک‌ترین گزارش سود تا سررسید؛ None = ندارد؛ 'n/a' = نتوانستیم بفهمیم."""
    js = fh('/calendar/earnings', **{'from': str(today), 'to': str(until), 'symbol': sym})
    if js is None:
        return 'n/a'
    ds = sorted(e['date'] for e in (js.get('earningsCalendar') or []) if e.get('date'))
    return ds[0] if ds else None


def fundamentals(sym):
    """(قبول؟, توضیح). ETF یا داده‌ی ناموجود: قبول بدون توضیح."""
    m = ((fh('/stock/metric', symbol=sym, metric='all') or {}).get('metric')) or {}
    g, mg = m.get('revenueGrowthTTMYoy'), m.get('netProfitMarginTTM')
    if g is None or mg is None:
        return True, None
    txt = f'رشد فروش {fa(round(g))}٪ و حاشیه سود {fa(round(mg))}٪'
    return (g > 0 and mg > 0), txt


def iv_rank(state, sym, today, iv):
    if iv is None:
        return None
    h = state.setdefault('iv_hist', {}).setdefault(sym, [])
    if not h or h[-1][0] != str(today):
        h.append([str(today), round(float(iv), 4)])
        del h[:-252]
    vals = [v for _, v in h]
    if len(vals) < 20 or max(vals) == min(vals):
        return None
    return round((float(iv) - min(vals)) / (max(vals) - min(vals)) * 100)


def spy_since(start):
    try:
        js = get('/v2/stocks/bars', symbols='SPY', timeframe='1Day', start=start, limit=1000, feed='iex', adjustment='split')
        bars = (js.get('bars') or {}).get('SPY', [])
        return round((float(bars[-1]['c']) / float(bars[0]['c']) - 1) * 100, 1) if len(bars) >= 2 else None
    except Exception:
        return None


def scorecard(state, rules, older, today):
    cl = state['closed']
    pl = [c['pnl_usd'] for c in cl]
    pnl = sum(pl)
    return {'n': len(cl), 'win': round(sum(x > 0 for x in pl) / len(cl) * 100) if cl else None, 'pnl': round(pnl, 1),
            'pnl_pct': round(pnl / rules['capital_usd'] * 100, 2), 'open_n': len(older),
            'open_pnl': round(sum(p['pnl_usd'] or 0 for p in older), 1),
            'spy': spy_since(state['started']), 'days': (today - dt.date.fromisoformat(state['started'])).days}


def main():
    rules = load_rules()
    today = dt.date.today()
    send = os.getenv('SEND', 'yes') == 'yes'
    state = json.load(open(STATE, encoding='utf-8')) if os.path.exists(STATE) else \
        {'open': [], 'closed': [], 'signals': [], 'started': str(today)}
    if send and state.get('last_sent') == str(today):
        print('option_bot: already sent today')
        return 0
    if send and not market_open():
        print('option_bot: US market is closed; option quotes are not usable, nothing sent')
        return 0
    closed_today = []

    # ۱) مدیریت پوزیشن‌های باز (دفتر آزمایشی)
    q = quotes_for([s for p in state['open'] for s in (p['leg_a'], p['leg_b'])]) if state['open'] else {}
    keep = []
    for p in state['open']:
        val = spread_value(p, q)
        why = exit_reason(p, val, today, rules)
        if why:
            pnl = pnl_per_share(p, val) * 100 * p['qty']
            done = {**p, 'exit': val, 'date_out': str(today), 'reason': why,
                    'pnl_usd': round(pnl, 2), 'risk_usd': round(p['max_loss'] * 100 * p['qty'], 2)}
            state['closed'].append(done)
            closed_today.append(done)
        else:
            p['last_val'] = val
            keep.append(p)
    state['open'] = keep

    # ۲) نامزدها: همه‌ی فهرست بررسی می‌شود، بعد بهترین‌ها (امتیاز ارزش مورد انتظار) انتخاب می‌شوند
    held = {p['underlying'] for p in state['open']}
    cands, rejected, sparks, found, checked, unchecked = [], [], {}, 0, 0, 0
    universe = [x for x in load_universe(rules) if x not in held]
    bars = bulk_bars(universe)
    scanned = len(bars)
    todo = []
    for sym, (closes, dvol) in bars.items():
        if closes[-1] < rules.get('min_price', 0) or dvol < rules.get('min_iex_dollar_volume', 0):
            continue
        strat, why = pick_strategy(closes)
        if strat:
            todo.append((dvol, sym, strat, why, closes))
    found = len(todo)
    todo.sort(key=lambda t: -t[0])                    # نقدشونده‌ترین‌ها اول
    t0 = time.monotonic()

    def reject(sym, strat, why):
        rejected.append({'underlying': sym, 'strategy': strat, 'reason': why})
    for _, sym, strat, why, closes in todo:
        if time.monotonic() - t0 > rules.get('time_budget_min', 25) * 60:
            unchecked += 1
            continue
        checked += 1
        try:
            kind = 'P' if strat in ('bull_put_credit', 'bear_put_debit') else 'C'
            chain = option_chain(sym, kind, today, rules)
            sp = build_spread(strat, chain, today, rules)
            if not sp:
                reject(sym, strat, reject_reason(strat, chain, today, rules))
                continue
            expiry = dt.date.fromisoformat(sp['expiry'])
            if rules.get('earnings_filter'):
                e = next_earnings(sym, today, expiry)
                if e not in (None, 'n/a'):
                    reject(sym, strat, f'گزارش سود شرکت {option_image.jalali_plain(e)} قبل از سررسید است')
                    continue
                sp['earn'] = 'none' if e is None else 'n/a'
            fund = None
            if rules.get('fundamental_filter') and strat in ('bull_put_credit', 'bull_call_debit'):
                ok, fund = fundamentals(sym)
                if not ok:
                    reject(sym, strat, 'بنیادی ضعیف: ' + fund)
                    continue
            qty = qty_for(sp, rules)
            if qty < 1:
                reject(sym, strat, f"ضرر احتمالی هر قرارداد {fa(round(sp['max_loss'] * 100))}$ بیشتر از سقف {fa(rules['risk_per_trade_usd'])}$")
                continue
            cands.append({**sp, 'underlying': sym, 'qty': qty, 'date_in': str(today), 'why': why, 'price': closes[-1],
                          'strike_a': parse_occ(sp['leg_a'])['strike'], 'strike_b': parse_occ(sp['leg_b'])['strike'],
                          'iv_rank': iv_rank(state, sym, today, sp.get('iv_atm')), 'fund': fund})
            sparks[sym] = [round(c, 2) for c in closes[-126:][::2]]
        except Exception as e:
            print('⚠️', sym, type(e).__name__, str(e)[:120])
    cands.sort(key=lambda p: (-p['pop'], -p['score']))      # بیشترین احتمال سود اول
    slots = max(0, min(rules['max_positions'] - len(state['open']), rules['max_new_per_day']))
    new = cands[:slots]
    for p in cands[slots:]:
        reject(p['underlying'], p['strategy'], 'احتمال سود کمتر از موقعیت‌های برتر امروز بود')
    state['open'] += new
    for p in new:
        state['signals'].append({'date': str(today), 'underlying': p['underlying'], 'strategy': p['strategy'], 'why': p['why'],
                                 'legs': f"{p['leg_a']} / {p['leg_b']}", 'net': p['entry_net'], 'pop': p['pop']})

    # ۳) گزارش تصویری
    new_syms = {p['underlying'] for p in new}
    older = [{**p, 'pnl_usd': None if p.get('last_val') is None else
              round(pnl_per_share(p, p['last_val']) * 100 * p['qty'], 1)}
             for p in state['open'] if p['underlying'] not in new_syms]
    week = [c for c in state['closed'] if (today - dt.date.fromisoformat(c['date_out'])).days < 7]
    report = {'date': str(today), 'scanned': scanned, 'signals': found, 'checked': checked, 'unchecked': unchecked,
              'new': [{**p, 'spark': sparks.get(p['underlying'])} for p in new],
              'rejected': rejected[:30], 'rejected_total': len(rejected), 'closed': closed_today, 'open': older,
              'summary': scorecard(state, rules, older, today), 'friday': today.weekday() == 4, 'week': week,
              'week_open': older + [{**q, 'pnl_usd': 0.0} for q in new]}
    print('REPORT ' + json.dumps({k: v for k, v in report.items() if k not in ('new', 'rejected')}, ensure_ascii=False))
    print('NEW ' + json.dumps([{k: p[k] for k in ('underlying', 'strategy', 'pop', 'score', 'qty', 'earn', 'fund')} for p in new], ensure_ascii=False))
    if not scanned:
        raise RuntimeError('option_bot: no price data for any symbol')
    out = os.getenv('IMAGE_OUT', '/tmp/option.png')
    option_image.render(report, os.getenv('FONT_DIR', '/tmp/font/package'), out)
    if send:
        send_photo(out)
        state['last_sent'] = str(today)
        os.makedirs(os.path.dirname(STATE), exist_ok=True)
        json.dump(state, open(STATE, 'w', encoding='utf-8'), ensure_ascii=False, indent=1)
    return 0


if __name__ == '__main__':
    sys.exit(main())
