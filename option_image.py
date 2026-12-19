"""تصویر روزانه‌ی «موقعیت‌های آپشن آمریکا» با فونت B Titr (تیترها) و B Nazanin (متن).

Usage: python option_image.py <font_dir> <report.json> <out.png>
ورودی همان گزارشی است که option_bot.py می‌سازد.
"""
import datetime as dt
import html
import json
import pathlib
import re
import struct
import sys

FA = str.maketrans('0123456789.,', '۰۱۲۳۴۵۶۷۸۹٫٬')
# (عنوان، رنگ، چه زمانی سود می‌دهد)
KIND = {'bull_put_credit': ('فروش اسپرد پوت', 'up', 'سود می‌دهد اگر سهم پایین‌تر از {a} نرود'),
        'bear_call_credit': ('فروش اسپرد کال', 'down', 'سود می‌دهد اگر سهم بالاتر از {a} نرود'),
        'bull_call_debit': ('خرید اسپرد کال', 'up', 'سود می‌دهد اگر سهم بالا برود'),
        'bear_put_debit': ('خرید اسپرد پوت', 'down', 'سود می‌دهد اگر سهم پایین بیاید')}
WHY = {'bull_put_credit': 'روند سهم صعودی است و قیمت کمی استراحت کرده.',
       'bear_call_credit': 'روند سهم نزولی است و قیمت کمی برگشته.',
       'bull_call_debit': 'روند سهم صعودی است و با قدرت نزدیک سقف ۲۰ روزه است.',
       'bear_put_debit': 'روند سهم نزولی است و نزدیک کف ۲۰ روزه است.'}
REASON = {'سود ۵۰٪ حداکثر': 'به نصف بیشترین سود رسید', 'سود ۶۰٪': 'به سود ۶۰٪ رسید',
          'حد ضرر ۵۰٪': 'به حد ضرر رسید', 'حد ضرر (هزینه‌ی بستن ۲ برابر اعتبار)': 'به حد ضرر رسید',
          'نزدیک سررسید (≤۷ روز)': 'به سررسید نزدیک شد'}


def num(v, d=0, sign=False, money=False):
    s = f'{abs(v):,.{d}f}'.translate(FA)
    p = '−' if v < 0 else ('+' if sign and v > 0 else '')
    return f'<bdi dir="ltr">{p}{"$" if money else ""}{s}</bdi>'


def strike(v):
    return num(v, 0 if v == int(v) else 1)


def jalali_plain(iso):
    return re.sub('<[^>]+>', '', jalali(iso))


def jalali(iso):
    g = dt.date.fromisoformat(iso)
    gdm = [0, 31, 59, 90, 120, 151, 181, 212, 243, 273, 304, 334]
    gy2 = g.year + 1 if g.month > 2 else g.year
    days = 355666 + 365 * g.year + (gy2 + 3) // 4 - (gy2 + 99) // 100 + (gy2 + 399) // 400 + g.day + gdm[g.month - 1]
    jy = -1595 + 33 * (days // 12053)
    days %= 12053
    jy += 4 * (days // 1461)
    days %= 1461
    if days > 365:
        jy += (days - 1) // 365
        days = (days - 1) % 365
    jm, jd = (1 + days // 31, 1 + days % 31) if days < 186 else (7 + (days - 186) // 30, 1 + (days - 186) % 30)
    return f'<bdi dir="ltr">{f"{jy}/{jm:02d}/{jd:02d}".translate(FA)}</bdi>'


def sym(s):
    return f'<bdi dir="ltr">{html.escape(s)}</bdi>'


def chip(s):
    color = ('#ff7ab6', '#4fd1ff', '#ffd166', '#b794ff', '#5fe09b', '#ff9f5a')[sum(map(ord, s)) % 6]
    return f'<span class="chip" style="background:{color}">{sym(s)}</span>'


def legs(p):
    what = 'پوت' if p['kind'] == 'P' else 'کال'
    a, b = ('بفروش', 'بخر') if p['sell_a'] else ('بخر', 'بفروش')
    return (f'<div class="legs"><span>{a}: {what} {strike(p["strike_a"])}</span>'
            f'<span>{b}: {what} {strike(p["strike_b"])}</span></div>')


def spark(p):
    pts = p.get('spark') or []
    if len(pts) < 2:
        return ''
    lo, hi = min(pts + [p['strike_a']]), max(pts + [p['strike_a']])
    w, h = 300, 56

    def y(v):
        return h - 4 - (v - lo) / ((hi - lo) or 1) * (h - 8)
    line = ' '.join(f'{i * w / (len(pts) - 1):.1f},{y(v):.1f}' for i, v in enumerate(pts))
    ya = y(p['strike_a'])
    return (f'<svg class="sp" viewBox="0 0 {w} {h}" width="{w}" height="{h}"><line x1="0" x2="{w}" y1="{ya:.1f}" y2="{ya:.1f}" '
            f'stroke="#ffd166" stroke-dasharray="5 4"/><polyline points="{line}" fill="none" stroke="#4fd1ff" stroke-width="2.5"/></svg>')


def card(p):
    title, side, when = KIND[p['strategy']]
    gain, loss = p['max_gain'] * 100 * p['qty'], p['max_loss'] * 100 * p['qty']

    def cell(label, value):
        return f'<div><small>{label}</small><b>{value}</b></div>'

    iv = (f'رتبه {num(p["iv_rank"])}٪' if p.get('iv_rank') is not None
          else (f'{num((p["iv_atm"] or 0) * 100)}٪' if p.get('iv_atm') else '—'))
    notes = ''
    if p.get('earn') == 'none':
        notes += '<span class="ok">✓ گزارش سود تا سررسید ندارد</span> '
    elif p.get('earn') == 'n/a':
        notes += '<span class="warn">⚠ تاریخ گزارش سود نامشخص</span> '
    if p.get('fund'):
        notes += f'<span class="ok">✓ بنیادی: {p["fund"]}</span>'
    return (f'<div class="card {side}"><div class="top"><span class="sym">{sym(p["underlying"])}</span>'
            f'<span class="tag">{title}</span></div>'
            f'<div class="why">{WHY[p["strategy"]]} قیمت سهم: {num(p["price"], 2, money=True)}</div>{legs(p)}'
            '<div class="grid">'
            + cell('سررسید', jalali(p['expiry']))
            + cell('تعداد قرارداد', num(p['qty']))
            + cell('بیشترین سود', f'<span class="g">{num(gain, money=True)}</span>')
            + cell('بیشترین ضرر', f'<span class="r">{num(loss, money=True)}</span>')
            + '</div><div class="grid g2">'
            + cell('احتمال سود (تقریبی)', f'{num(p["pop"])}٪')
            + cell('قیمت سربه‌سر', num(p['be'], 2, money=True))
            + cell('سود نسبت به ضرر', f'{num(gain / loss, 2)} برابر')
            + cell('نوسان ضمنی', iv)
            + f'</div><div class="when {side}">{when.format(a=strike(p["strike_a"]))}</div>'
            f'<div class="row2">{spark(p)}<div class="notes">{notes}<small>نمودار ۶ ماهه · خط زرد: قیمت اعمال</small></div></div></div>')


def pl(v):
    return f'<span class="{"g" if v >= 0 else "r"}">{num(v, sign=True, money=True)}</span>'


def build(r, font_dir):
    cov = (f'<div class="foot2">{num(r["scanned"])} نماد بررسی شد · {num(r["signals"])} نماد روند مناسب داشتند · '
           f'قرارداد {num(r.get("checked", 0))} نماد بررسی شد'
           + (f' · {num(r["unchecked"])} نماد به خاطر کمبود وقت بررسی نشد' if r.get('unchecked') else '') + '</div>')
    new = ''.join(card(p) for p in r['new']) or (
        '<div class="box">امروز موقعیت تازه‌ای نداریم.</div>')
    body = f'<h2 class="c1">✨ موقعیت‌های تازه</h2>{new}{cov}'
    if r.get('rejected'):
        rej = sorted(r['rejected'], key=lambda c: 'نقدشونده' in c['reason'])   # قرارداد نقدشونده‌نیافتن آخر
        rows = ''.join(f'<tr><td>{chip(c["underlying"])}</td><td class="{KIND[c["strategy"]][1]}">{KIND[c["strategy"]][0]}</td><td class="why2">{c["reason"]}</td></tr>'
                       for c in rej[:8])
        if r.get('rejected_total', len(rej)) > 8:
            rows += f'<tr><td colspan="3" class="why2">و {num(r.get("rejected_total", len(rej)) - 8)} مورد دیگر (بیشتر: قرارداد نقدشونده نبود)</td></tr>'
        body += f'<h2 class="c2">🟠 نزدیک بودند، ولی رد شدند</h2><table><tr><th>سهم</th><th>نوع</th><th>چرا</th></tr>{rows}</table>'
    if r['closed']:
        rows = ''.join(f'<tr><td>{sym(c["underlying"])}</td><td>{KIND[c["strategy"]][0]}</td>'
                       f'<td>{REASON.get(c["reason"], c["reason"])}</td><td>{pl(c["pnl_usd"])}</td></tr>' for c in r['closed'])
        body += f'<h2 class="c3">🔒 امروز ببندید</h2><table><tr><th>سهم</th><th>نوع</th><th>دلیل</th><th>سود/زیان</th></tr>{rows}</table>'
    if r['open']:
        rows = ''.join(f'<tr><td>{sym(p["underlying"])}</td><td>{KIND[p["strategy"]][0]}</td><td>{jalali(p["date_in"])}</td>'
                       f'<td>{pl(p["pnl_usd"]) if p["pnl_usd"] is not None else "بدون قیمت"}</td></tr>' for p in r['open'])
        body += f'<h2 class="c4">📂 موقعیت‌های باز قبلی</h2><table><tr><th>سهم</th><th>نوع</th><th>تاریخ ورود</th><th>سود/زیان</th></tr>{rows}</table>'
    s = r['summary']
    if r.get('friday') and (r.get('week') or r.get('week_open')):
        wk = [(c, True) for c in r.get('week', [])] + [(p, False) for p in r.get('week_open', []) if p.get('pnl_usd') is not None]
        rows = ''.join(f'<tr><td>{chip(c["underlying"])}</td><td>{KIND[c["strategy"]][0]}</td>'
                       f'<td>{REASON.get(c["reason"], c["reason"]) if done else "هنوز باز است"}</td>'
                       f'<td>{pl(c["pnl_usd"])}</td><td>{"✅ سود" if c["pnl_usd"] > 0 else ("❌ ضرر" if c["pnl_usd"] < 0 else "➖ صفر")}</td></tr>'
                       for c, done in sorted(wk, key=lambda t: -t[0]['pnl_usd']))
        win_n = sum(c['pnl_usd'] > 0 for c, _ in wk)
        lose_n = sum(c['pnl_usd'] < 0 for c, _ in wk)
        tot = round(sum(c['pnl_usd'] for c, _ in wk), 1)
        body += (f'<h2 class="c4">📅 نتیجه‌ی سیگنال‌های این هفته</h2>'
                 f'<table><tr><th>سهم</th><th>نوع</th><th>وضعیت</th><th>سود/زیان</th><th>نتیجه</th></tr>{rows}</table>'
                 f'<div class="box foot2">✅ سودده: <b>{num(win_n)}</b> · ❌ زیان‌ده: <b>{num(lose_n)}</b> · جمع (بسته‌شده + باز): {pl(tot)}</div>')

    def cell(label, value):
        return f'<div><small>{label}</small><b>{value}</b></div>'
    win = f'{num(s["win"])}٪' if s['win'] is not None else '—'
    spy = pl(s['spy']).replace('$', '٪') if s['spy'] is not None else '—'
    small = ('<div class="warn">تعداد معامله هنوز کم است؛ نتیجه قابل اتکا نیست.</div>' if s['n'] < 10 else '')
    body += ('<h2 class="c5">📊 کارنامه از شروع</h2><div class="box"><div class="grid">'
             + cell('معامله بسته', num(s['n'])) + cell('درصد سودده', win)
             + cell('سود/زیان بسته', f'{pl(s["pnl"])}<br><small>{num(s["pnl_pct"], 2)}٪ سرمایه</small>')
             + cell('باز (فعلی)', f'{pl(s["open_pnl"])}<br><small>{num(s["open_n"])} موقعیت</small>')
             + f'</div><div class="foot2">SPY از شروع ({num(s["days"])} روز): {spy}</div>{small}</div>')
    font = pathlib.Path(font_dir).resolve().as_uri()
    return f"""<!doctype html><html lang="fa" dir="rtl"><meta charset="utf-8"><style>
@font-face{{font-family:T;src:url({font}/Titr.bold.ttf)}}
@font-face{{font-family:N;src:url({font}/Nazanin.regular.ttf)}}
body{{margin:0;width:760px;padding:24px;box-sizing:border-box;background:#0f1722;color:#eef3f9;font-family:N;font-size:26px;line-height:1.5}}
h1,h2{{font-family:T;font-weight:400;margin:0}} h1{{font-size:36px}} h2{{font-size:28px;margin:22px 0 10px}}
.sub,small,th{{color:#a9bbd0}} .sub{{font-size:23px}}
.card,.box,table{{background:#1a2635;border-radius:16px;margin-bottom:14px}}
.card,.box{{padding:12px 18px}}
.card.up{{border-right:7px solid #5fe09b}} .card.down{{border-right:7px solid #ff6b6b}}
.top,.legs{{display:flex;justify-content:space-between;align-items:center;gap:12px}}
.sym,.tag{{font-family:T}} .sym{{font-size:34px;color:#ffd166}} .tag{{font-size:26px}}
.why{{font-size:24px;color:#cfdbea}}
.legs{{margin:8px 0}} .legs span{{flex:1;text-align:center;background:#24344a;border-radius:10px;padding:4px;font-size:28px}}
.grid{{display:grid;grid-template-columns:repeat(4,1fr);text-align:center}}
small{{display:block;font-size:20px}} .grid b{{font-size:28px}}
.when{{border-radius:10px;padding:4px 12px;margin-top:8px}} .when.up{{background:#15432f}} .when.down{{background:#4d1f26}}
table{{width:100%;border-collapse:collapse;text-align:center;font-size:23px}} th,td{{padding:6px}} th{{font-weight:400;font-size:20px}}
.g{{color:#5fe09b}} .r{{color:#ff8a8a}} .foot{{font-size:22px;color:#a9bbd0}}
body{{background:linear-gradient(170deg,#1b1145,#0f2a4a 55%,#0d3b3f)}}
header{{background:linear-gradient(100deg,#7b2ff7,#f107a3,#ff8a00);border-radius:20px;padding:14px 20px}}
header .sub{{color:#fff}}
h2{{border-radius:12px;padding:4px 16px;color:#10131f}}
.c1{{background:linear-gradient(90deg,#38ef7d,#a8ff78)}} .c2{{background:linear-gradient(90deg,#ffb347,#ffdd55)}}
.c3{{background:linear-gradient(90deg,#ff6b6b,#ff9bb3)}} .c4{{background:linear-gradient(90deg,#4fd1ff,#8ee7ff)}}
.c5{{background:linear-gradient(90deg,#b794ff,#e0c3ff)}} .c6{{background:linear-gradient(90deg,#2ee6d6,#9ff5e4)}}
.card,.box,table{{background:#1e2a4a}}
.box{{border:2px solid #4fd1ff55}}
table{{overflow:hidden}} th{{background:#34407a;color:#fff}}
tr:nth-child(odd) td{{background:#26335c}}
.chip{{display:inline-block;border-radius:10px;padding:0 12px;color:#10131f;font-weight:700}}
td.up{{color:#6dffae}} td.down{{color:#ff9bb3}} td.why2{{color:#ffe08a}}
.legs span:first-child{{background:#5b2a86}} .legs span:last-child{{background:#14608a}}
.grid.g2{{margin-top:6px}} .row2{{display:flex;align-items:center;gap:12px;margin-top:8px;direction:ltr}}
.row2 .notes{{direction:rtl;flex:1;font-size:21px}} .notes small{{display:block}} .ok{{color:#6dffae}} .warn{{color:#ffd166;font-size:22px}}
.foot2{{margin-top:6px;color:#dbe6ff}} .foot{{color:#dbe6ff}} .foot b{{color:#ffd166}}
</style><body><header><h1>🎯 موقعیت‌های آپشن آمریکا</h1>
<div class="sub">{jalali(r['date'])} · دفتر آزمایشی، سفارش واقعی ثبت نشده است</div></header>
{body}
<h2 class="c6">💡 راهنما</h2><div class="box foot"><b>اسپرد:</b> خرید و فروش هم‌زمان دو قرارداد تا بیشترین ضرر از قبل معلوم باشد.<br>
<b>احتمال سود:</b> تخمین از دلتای قرارداد‌ها، نه تضمین.<br>
<b>خروج:</b> با سود یا ضرر تعیین‌شده، یا یک هفته مانده به سررسید.<br>
<b>هشدار:</b> این روش هنوز سودده بودنش ثابت نشده و توصیه‌ی خرید نیست.</div></body></html>"""


def render(r, font_dir, out):
    """دو فایل می‌سازد: out (پیش‌نمایش تلگرام، مجموع طول و عرض ≤ ۹۵۰۰) و <out>_hq (کیفیت کامل، ضریب ۳)."""
    from playwright.sync_api import sync_playwright
    out = pathlib.Path(out).resolve()
    hq = out.with_name(out.stem + '_hq' + out.suffix)
    page = out.with_suffix('.html')
    page.write_text(build(r, font_dir), encoding='utf-8')
    with sync_playwright() as p:
        b = p.chromium.launch()

        def shot(scale, path):
            pg = b.new_page(viewport={'width': 760, 'height': 600}, device_scale_factor=scale, java_script_enabled=False)
            pg.goto(page.as_uri(), wait_until='load')
            pg.wait_for_timeout(800)
            pg.screenshot(path=str(path), full_page=True)
            pg.close()
            w, h = struct.unpack('>II', path.read_bytes()[16:24])
            return w + h

        shot(3, hq)                                   # نسخه‌ی با کیفیت بالا (به‌صورت فایل فرستاده می‌شود)
        for scale in (3, 2.5, 2, 1.5, 1.2):           # تلگرام: مجموع طول و عرض عکس ≤ ۱۰۰۰۰ پیکسل
            if shot(scale, out) <= 9500:
                break
        b.close()


if __name__ == '__main__':
    render(json.loads(pathlib.Path(sys.argv[2]).read_text(encoding='utf-8')), sys.argv[1], sys.argv[3])
