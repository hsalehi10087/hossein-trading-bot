"""تصویر «وضعیت ربات‌ها» با فونت B Titr (تیترها) و B Nazanin (متن).

Usage: python weekly_image.py <font_dir> <report.json> <out.png>
ورودی همان دیکشنری‌ای است که weekly_performance.py می‌سازد.
"""
import html
import json
import pathlib
import sys

from option_image import FA, jalali

REC = {'ok': ('خوب کار می‌کند', '#5fe09b'), 'new': ('تازه شروع کرده', '#4fd1ff'), 'review': ('حواست بهش باشد', '#ffd166'),
       'bad': ('ضرر زیاد؛ بررسی کن', '#ff6b6b'), 'idle': ('منتظر فرصت است', '#a9bbd0')}
DOT = {'🟢': '#5fe09b', '🟡': '#ffd166', '🟠': '#ff9f5a', '🔴': '#ff6b6b', '⚪': '#a9bbd0'}


def num(v, d=0, sign=False, money=False, pct=False):
    s = f'{abs(v):,.{d}f}'.translate(FA)
    p = '−' if v < 0 else ('+' if sign and v > 0 else '')
    return f'<bdi dir="ltr">{p}{"$" if money else ""}{s}{"٪" if pct else ""}</bdi>'


def pl(v, d=0, **kw):
    return f'<span class="{"g" if v >= 0 else "r"}">{num(v, d, sign=True, **kw)}</span>'


def row(b):
    label, color = REC[b['rec']]
    name = html.escape(b['name'].split(' ', 1)[1] if ' ' in b['name'] else b['name'])
    icon = html.escape(b['name'].split(' ', 1)[0]) if ' ' in b['name'] else ''
    pct = pl(b['upl_pct'], 1, pct=True) if b['upl_pct'] is not None else '<span class="mut">—</span>'
    if b['in_position']:
        pos = f'الان {num(b["cur_value"], money=True)} در بازار دارد.'
    else:
        pos = 'الان از بازار بیرون است و منتظر سیگنال می‌ماند.'
    days = f'{num(b["days_active"])} روز است که کار می‌کند' if b['days_active'] is not None else 'تازه شروع به کار کرده'
    trades = f'؛ این هفته {num(b["trades_7d"])} بار خرید یا فروش کرده' if b['trades_7d'] else ''
    return (f'<div class="bot" style="border-right-color:{DOT.get(b["dot"], "#a9bbd0")}">'
            f'<div class="top"><span class="nm">{icon} {name}</span><span class="pct">{pct}</span></div>'
            f'<div class="meta"><span>{pos}</span><span class="rec" style="background:{color}">{label}</span></div>'
            f'<div class="meta2">سرمایه‌ی این ربات {num(b["capital"], money=True)} است، {days}{trades}.</div></div>')


def build(r, font_dir):
    font = pathlib.Path(font_dir).resolve().as_uri()
    bots = ''.join(row(b) for b in r['bots'])
    groups = [('ok', '✅ این‌ها خوب کار می‌کنند و همین‌طور ادامه بدهند', 'c1'),
              ('review', '⚠️ این‌ها کمی ضرر کرده‌اند؛ حواست بهشان باشد', 'c2'),
              ('bad', '❌ این‌ها بیشتر از ۵٪ ضرر کرده‌اند؛ بهتر است بررسی شوند', 'c3'),
              ('new', '🆕 این‌ها تازه شروع کرده‌اند؛ هنوز برای قضاوت زود است', 'c4'),
              ('idle', '⏳ این‌ها الان سیگنالی نداشته‌اند و بیرون از بازارند', 'c5')]
    adv = ''
    for k, title, cls in groups:
        names = [html.escape(b['short']) for b in r['bots'] if b['rec'] == k]
        if names:
            adv += f'<div class="adv {cls}"><b>{title}:</b><br>{"، ".join(names)}</div>'
    return f"""<!doctype html><html lang="fa" dir="rtl"><meta charset="utf-8"><style>
@font-face{{font-family:T;src:url({font}/Titr.bold.ttf)}}
@font-face{{font-family:N;src:url({font}/Nazanin.regular.ttf)}}
body{{margin:0;width:760px;padding:24px;box-sizing:border-box;color:#eef3f9;font-family:N;font-size:26px;line-height:1.5;
background:linear-gradient(170deg,#1b1145,#0f2a4a 55%,#0d3b3f)}}
h1,h2{{font-family:T;font-weight:400;margin:0}} h1{{font-size:38px}} h2{{font-size:28px;margin:22px 0 10px;border-radius:12px;padding:4px 16px;color:#10131f}}
header{{background:linear-gradient(100deg,#7b2ff7,#f107a3,#ff8a00);border-radius:20px;padding:14px 20px}}
.sub{{font-size:23px;color:#fff}}
.sum{{display:grid;grid-template-columns:repeat(3,1fr);gap:10px;margin:14px 0}}
.sum div{{background:#1e2a4a;border:2px solid #4fd1ff55;border-radius:16px;text-align:center;padding:8px 4px}}
.sum small{{display:block;font-size:20px;color:#a9bbd0}} .sum b{{font-family:T;font-weight:400;font-size:32px}}
.bot{{background:#1e2a4a;border-radius:16px;border-right:8px solid;padding:10px 18px;margin-bottom:12px}}
.top,.meta{{display:flex;justify-content:space-between;align-items:center;gap:12px}}
.nm{{font-family:T;font-size:28px;color:#ffd166}} .pct{{font-family:T;font-size:32px}}
.meta{{font-size:23px;color:#cfdbea;margin-top:2px}} .meta2{{font-size:21px;color:#a9bbd0;margin-top:2px}} .rec{{color:#10131f;border-radius:10px;padding:0 12px;white-space:nowrap;font-size:21px}}
.g{{color:#5fe09b}} .r{{color:#ff8a8a}} .mut{{color:#a9bbd0}}
.adv{{background:#1e2a4a;border-radius:12px;padding:6px 16px;margin-bottom:8px;font-size:24px}}
.adv.c1{{border-right:7px solid #5fe09b}} .adv.c2{{border-right:7px solid #ffd166}} .adv.c3{{border-right:7px solid #ff6b6b}} .adv.c4{{border-right:7px solid #4fd1ff}} .adv.c5{{border-right:7px solid #a9bbd0}}
.c-b{{background:linear-gradient(90deg,#38ef7d,#a8ff78)}} .c-a{{background:linear-gradient(90deg,#b794ff,#e0c3ff)}} .c-g{{background:linear-gradient(90deg,#2ee6d6,#9ff5e4)}}
.foot{{background:#1e2a4a;border:2px solid #4fd1ff55;border-radius:16px;padding:10px 18px;font-size:22px;color:#dbe6ff}}
.dot{{display:inline-block;width:16px;height:16px;border-radius:50%;margin-left:6px;vertical-align:middle}}
</style><body><header><h1>📊 وضعیت ربات‌های من امروز</h1>
<div class="sub">{jalali(r['date'])} · هفته‌ی {num(r['week'])} · حساب آزمایشی، پول واقعی نیست</div></header>
<div class="sum"><div><small>کل پول حساب</small><b>{num(r['equity'], money=True)}</b></div>
<div><small>سود یا ضرر فعلی ربات‌ها</small><b>{pl(r['total_upl'], money=True)}</b></div>
<div><small>پولی که به ربات‌ها داده‌ایم</small><b>{num(r['total_allocated'], money=True)}</b></div></div>
<h2 class="c-b">🏆 هر ربات چه کار کرده؟ (از بهترین)</h2>{bots}
<h2 class="c-a">🧭 حالا چه کار کنیم؟</h2>{adv}
<h2 class="c-g">💡 رنگ کنار هر کارت یعنی چه؟</h2><div class="foot">
<span class="dot" style="background:#5fe09b"></span>سبز: سود ۳٪ یا بیشتر
<span class="dot" style="background:#ffd166"></span>زرد: سود کم
<span class="dot" style="background:#ff9f5a"></span>نارنجی: ضرر کم
<span class="dot" style="background:#ff6b6b"></span>قرمز: ضرر بیش از ۵٪<br>
این سود و ضررها هنوز نهایی نیستند، چون ربات‌ها هنوز سهام را نفروخته‌اند. حساب آزمایشی است و این گزارش توصیه‌ی خرید و فروش نیست.</div></body></html>"""


def render(r, font_dir, out):
    from playwright.sync_api import sync_playwright
    out = pathlib.Path(out).resolve()
    page = out.with_suffix('.html')
    page.write_text(build(r, font_dir), encoding='utf-8')
    with sync_playwright() as p:
        b = p.chromium.launch()
        pg = b.new_page(viewport={'width': 760, 'height': 600}, device_scale_factor=2, java_script_enabled=False)
        pg.goto(page.as_uri(), wait_until='load')
        pg.wait_for_timeout(800)
        pg.screenshot(path=str(out), full_page=True)
        b.close()


if __name__ == '__main__':
    render(json.loads(pathlib.Path(sys.argv[2]).read_text(encoding='utf-8')), sys.argv[1], sys.argv[3])
