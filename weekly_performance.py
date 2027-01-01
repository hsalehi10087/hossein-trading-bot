"""ارزیابی عملکرد همه‌ی ربات‌های سبد معاملاتی (گزارش تصویری روزانه).

هر روز اجرا می‌شود:
  ۱. ارزش کل حساب و موقعیت‌های باز از Alpaca
  ۲. سود/زیان باز هر ربات (از موقعیت‌های Alpaca + state files)
  ۳. فعالیت هفته‌ی گذشته (از log.jsonl هر ربات)
  ۴. رتبه‌بندی و توصیه: ادامه ✅ / بررسی بیشتر ⚠️ / حذف پیشنهادی ❌
وضعیت در datastore/weekly/log.jsonl؛ ارسال به تلگرام (تصویر با weekly_image.py).
"""
import datetime as dt
import json
import os
import sys

import requests
import yaml

ROOT = os.path.dirname(os.path.abspath(__file__))
STORE = os.getenv('DATASTORE', 'datastore')
ENDPOINT = (os.getenv('ALPACA_ENDPOINT') or 'https://paper-api.alpaca.markets/v2').rstrip('/')
if not ENDPOINT.endswith('/v2'):
    ENDPOINT += '/v2'
H = {'APCA-API-KEY-ID': os.getenv('ALPACA_KEY', ''), 'APCA-API-SECRET-KEY': os.getenv('ALPACA_SECRET', '')}
DRY = os.getenv('DRY_RUN', 'false').lower() == 'true'

# ---- تعریف همه‌ی ربات‌ها ----
# log_path: مسیر log.jsonl نسبت به STORE؛ date_field: نام فیلد تاریخ در log؛
# state_path: مسیر state.json (برای خواندن entry_price وقتی موقعیت باز است)
BOTS = {
    'btc_momentum': {
        'name': '₿ مومنتوم BTC (۲۸ روزه)',
        'basis': 'خرید اگر بازده ۲۸ روزه مثبت؛ فروش اگر منفی',
        'symbols': {'BTCUSD', 'BTC/USD'},
        'capital': 5000,
        'log': 'btc/log.jsonl',
        'state': None,
        'date_field': 'date',
        'action_field': 'action',
    },
    'eth_weekend': {
        'name': '⟠ اتریوم آخر هفته',
        'basis': 'خرید جمعه‌شب با EMA55+RSI14؛ SL 4.5٪ / TP 7.5٪ / خروج دوشنبه',
        'symbols': {'ETHUSD', 'ETH/USD'},
        'capital': 5000,
        'log': 'eth/log.jsonl',
        'state': 'eth/state.json',
        'date_field': 'bar',
        'action_field': 'action',
    },
    'qqq_trend': {
        'name': '📈 هسته‌ی روند QQQ',
        'basis': 'نگه‌داشتن QQQ وقتی بالای SMA200+۲٪؛ رفتن به IEF وقتی زیر SMA200−۲٪',
        'symbols': {'QQQ', 'IEF'},
        'capital': 20000,
        'log': None,
        'state': None,
        'date_field': None,
        'action_field': None,
    },
    'dbmf_band': {
        'name': '📐 DBMF (روند آتی‌ها ±۲٪)',
        'basis': 'نگه‌داشتن DBMF وقتی بالای SMA200+۲٪',
        'symbols': {'DBMF'},
        'capital': 5000,
        'log': 'ma_timing/log.jsonl',
        'state': None,
        'date_field': 'session',
        'action_field': 'action',
        'log_filter': ('sleeve', 'dbmf_band'),
    },
    'spy_10m': {
        'name': '📐 SPY → VOO (میانگین ۱۰ ماهه)',
        'basis': 'نگه‌داشتن VOO وقتی SPY بالای میانگین ۲۱۰ روزه',
        'symbols': {'VOO'},
        'capital': 5000,
        'log': 'ma_timing/log.jsonl',
        'state': None,
        'date_field': 'session',
        'action_field': 'action',
        'log_filter': ('sleeve', 'spy_10m'),
    },
    'qqq_200': {
        'name': '📐 QQQ → QQQM (میانگین ۲۰۰ روزه)',
        'basis': 'نگه‌داشتن QQQM وقتی QQQ بالای SMA200',
        'symbols': {'QQQM'},
        'capital': 5000,
        'log': 'ma_timing/log.jsonl',
        'state': None,
        'date_field': 'session',
        'action_field': 'action',
        'log_filter': ('sleeve', 'qqq_200'),
    },
    'fslr_4down': {
        'name': '🌟 FSLR ۴ کندل نزولی',
        'basis': 'خرید FSLR بعد از ۴ کندل نزولی پشت‌سرهم؛ TP 3٪ یا توقف ۱۰ روزه',
        'symbols': {'FSLR'},
        'capital': 3000,
        'log': 'fslr/log.jsonl',
        'state': 'fslr/state.json',
        'date_field': 'date',
        'action_field': 'action',
    },
    'btc_ema_spread': {
        'name': '₿ BTC EMA11/EMA29 (فاصله)',
        'basis': 'نگه‌داشتن BTC وقتی EMA11 بیش از ۰.۱۵٪ از EMA29 بالاتر باشد',
        'symbols': {'BTCUSD', 'BTC/USD'},
        'capital': 3000,
        'log': 'btc_ema/log.jsonl',
        'state': 'btc_ema/state.json',
        'date_field': 'date',
        'action_field': 'action',
    },
    'tech_ema9': {
        'name': '📈 EMA9 روزانه (۱۵ فناوری)',
        'basis': 'خرید هر سهم وقتی بالای EMA9 روزانه؛ فروش وقتی دو روز پشت‌سرهم زیر EMA9',
        'symbols': {'NVDA', 'MU', 'LRCX', 'MRVL', 'INTC', 'GOOGL', 'AVGO', 'KLAC',
                    'AMAT', 'ARM', 'TSM', 'STX', 'SMH', 'SOXX'},
        'capital': 7500,
        'log': 'tech_ema9/log.jsonl',
        'state': 'tech_ema9/state.json',
        'date_field': 'date',
        'action_field': None,
    },
    'btc_prudential': {
        'name': '₿ BTC سیگنال محتاط',
        'basis': 'خرید BTC فقط با چهار فیلتر: بالای SMA200، RSI≥40، مومنتوم ۷ روزه، حجم بالا',
        'symbols': {'BTCUSD', 'BTC/USD'},
        'capital': 3000,
        'log': 'btc_prudential/log.jsonl',
        'state': 'btc_prudential/state.json',
        'date_field': 'date',
        'action_field': 'action',
    },
}

# نمادهایی که چند ربات روی آن‌ها کار می‌کنند (BTC)
# برای این‌ها از state.json هر ربات برای تخمین ارزش استفاده می‌شود
BTC_SLEEVE_CAPITALS = {'btc_momentum', 'btc_ema_spread', 'btc_prudential'}


def alpaca_get(path):
    r = requests.get(ENDPOINT + path, headers=H, timeout=30)
    r.raise_for_status()
    return r.json()


def load_state(rel_path):
    """خواندن state.json ربات؛ None اگر نبود."""
    p = os.path.join(STORE, rel_path)
    if not os.path.exists(p):
        return None
    try:
        return json.load(open(p, encoding='utf-8'))
    except Exception:
        return None


def read_log_last_7days(rel_path, date_field, log_filter=None):
    """آخرین ۷ روز از log.jsonl؛ لیست رکوردها."""
    p = os.path.join(STORE, rel_path)
    if not os.path.exists(p):
        return []
    cutoff = (dt.date.today() - dt.timedelta(days=7)).isoformat()
    rows = []
    try:
        with open(p, encoding='utf-8') as f:
            for line in f:
                line = line.strip()
                if not line:
                    continue
                try:
                    r = json.loads(line)
                except Exception:
                    continue
                if log_filter:
                    k, v = log_filter
                    if r.get(k) != v:
                        continue
                if date_field and r.get(date_field, '') >= cutoff:
                    rows.append(r)
    except Exception:
        pass
    return rows


def tg(text):
    tok = os.getenv('TELEGRAM_BOT_TOKEN', '')
    for c in [c.strip() for c in os.getenv('TELEGRAM_CHAT_ID', '').split(',') if c.strip() and c.strip() != 'none']:
        try:
            requests.post(f'https://api.telegram.org/bot{tok}/sendMessage', timeout=20,
                          data={'chat_id': c, 'text': text, 'parse_mode': 'HTML'})
        except Exception as e:
            print('telegram error', e, file=sys.stderr)


def send_photo(path, caption):
    tok = os.getenv('TELEGRAM_BOT_TOKEN', '')
    chats = [c.strip() for c in os.getenv('TELEGRAM_CHAT_ID', '').split(',') if c.strip() and c.strip() != 'none']
    if not tok or not chats:
        raise RuntimeError('Telegram secrets are missing')
    for c in chats:
        with open(path, 'rb') as f:
            r = requests.post(f'https://api.telegram.org/bot{tok}/sendPhoto', timeout=60,
                              data={'chat_id': c, 'caption': caption}, files={'photo': f})
        if not r.ok:                                  # پیام خطا بدون URL (توکن در آن است)
            raise RuntimeError(f'Telegram HTTP {r.status_code}: {r.text[:200]}')


def star(pct):
    """نشانگر بصری بازدهی."""
    if pct is None:
        return '⚪'
    if pct >= 3:
        return '🟢'
    if pct >= 0:
        return '🟡'
    if pct >= -5:
        return '🟠'
    return '🔴'


def recommend(pct, days_active, in_position, trades_7d):
    """توصیه بر اساس عملکرد."""
    if days_active is not None and days_active < 20:
        return '🆕 جدید — منتظر داده‌ی بیشتر'
    if pct is None:
        return '⚪ بدون موقعیت باز — در انتظار سیگنال'
    if pct >= 5:
        return '✅ ادامه — عملکرد خوب'
    if pct >= 0:
        return '✅ ادامه — عملکرد مثبت'
    if pct >= -5:
        return '⚠️ بررسی بیشتر — ضرر محدود'
    return '❌ بررسی جدی — ضرر قابل توجه'


def main():
    today = dt.date.today()
    today_str = today.isoformat()

    # ---- داده از Alpaca ----
    try:
        acct = alpaca_get('/account')
        positions = alpaca_get('/positions')
    except Exception as e:
        print('alpaca error:', e, file=sys.stderr)
        tg(f'⚠️ <b>گزارش هفتگی — خطا</b>\nدسترسی به Alpaca ممکن نبود:\n<code>{e}</code>')
        sys.exit(1)

    equity = float(acct.get('equity', 0))
    cash = float(acct.get('cash', 0))
    total_upl = float(acct.get('unrealized_pl', 0))

    # ایجاد نقشه: symbol → position
    pos_map = {}
    for p in positions:
        sym = p['symbol']
        pos_map[sym] = p

    # ---- ارزیابی هر ربات ----
    report_rows = []  # (name, capital, cur_value, upl, upl_pct, in_pos, trades_7d, days_active, rec)
    total_allocated = sum(b['capital'] for b in BOTS.values())

    for sleeve_id, bot in BOTS.items():
        capital = bot['capital']
        name = bot['name']
        basis = bot['basis']

        # موقعیت‌های مرتبط با این ربات
        # برای BTC sleeves: از state.json تخمین می‌زنیم
        # برای بقیه: از pos_map مستقیم

        cur_value = 0.0
        upl = 0.0
        entry_price = None
        in_position = False

        if sleeve_id in BTC_SLEEVE_CAPITALS:
            # از state.json ربات BTC بخوان
            st = load_state(bot['state']) if bot.get('state') else None
            if st and st.get('in_position'):
                in_position = True
                entry_price = st.get('entry_price')
                qty = st.get('qty', 0)
                # قیمت فعلی از Alpaca
                btc_pos = pos_map.get('BTCUSD') or pos_map.get('BTC/USD')
                if btc_pos and qty:
                    cur_price = float(btc_pos['current_price'])
                    cur_value = qty * cur_price
                    upl = cur_value - qty * entry_price if entry_price else 0
                elif entry_price and qty:
                    cur_value = capital  # تخمین
        elif sleeve_id == 'qqq_trend':
            # QQQ + IEF هر دو در موقعیت هستند — جمع مارکت ولیو
            for sym in ('QQQ', 'IEF'):
                p = pos_map.get(sym)
                if p:
                    cur_value += float(p.get('market_value', 0))
                    upl += float(p.get('unrealized_pl', 0))
                    in_position = True
        else:
            for sym in bot['symbols']:
                p = pos_map.get(sym)
                if p:
                    cur_value += float(p.get('market_value', 0))
                    upl += float(p.get('unrealized_pl', 0))
                    in_position = True

        upl_pct = (upl / capital * 100) if capital else None

        # لاگ ۷ روز اخیر
        trades_7d = 0
        days_active = None
        if bot.get('log'):
            rows = read_log_last_7days(
                bot['log'], bot['date_field'],
                bot.get('log_filter')
            )
            # تعداد معاملات (action=buy یا action=sell در ۷ روز گذشته)
            if bot.get('action_field'):
                af = bot['action_field']
                trades_7d = sum(1 for r in rows if r.get(af) in ('buy', 'sell'))

            # برآورد روزهای فعال (از قدیمی‌ترین رکورد لاگ)
            full_log_path = os.path.join(STORE, bot['log'])
            if os.path.exists(full_log_path):
                try:
                    with open(full_log_path, encoding='utf-8') as f:
                        first_line = f.readline().strip()
                    if first_line:
                        first_rec = json.loads(first_line)
                        df = bot['date_field']
                        if df and first_rec.get(df):
                            first_date = dt.date.fromisoformat(str(first_rec[df])[:10])
                            days_active = (today - first_date).days
                except Exception:
                    pass

        report_rows.append({
            'sleeve': sleeve_id,
            'name': name,
            'basis': basis,
            'capital': capital,
            'cur_value': cur_value,
            'upl': upl,
            'upl_pct': upl_pct,
            'in_position': in_position,
            'trades_7d': trades_7d,
            'days_active': days_active,
        })

    # ---- مرتب‌سازی بر اساس بازدهی (بهترین اول) ----
    report_rows.sort(key=lambda x: (x['upl_pct'] is None, -(x['upl_pct'] or 0)))

    # ---- ساخت پیام تلگرام ----
    total_cur = sum(r['cur_value'] for r in report_rows)
    total_upl_bots = sum(r['upl'] for r in report_rows)
    week_num = today.isocalendar()[1]

    lines = [
        f'📊 <b>گزارش ربات‌ها — هفته‌ی {week_num} | {today_str}</b>',
        '',
        f'💰 حساب Alpaca: <b>{equity:,.0f}$</b> (نقد: {cash:,.0f}$)',
        f'📐 سرمایه‌ی تخصیص‌یافته: {total_allocated:,.0f}$ | ارزش فعلی موقعیت‌ها: {total_cur:,.0f}$',
        f'📈 سود/زیان باز ربات‌ها: <b>{total_upl_bots:+,.0f}$</b>',
        '',
        '━━━ هر ربات چه کار کرده؟ (از بهترین) ━━━',
    ]

    for r in report_rows:
        pct = r['upl_pct']
        emoji = star(pct)
        pos_txt = f"{r['cur_value']:,.0f}$ موقعیت" if r['in_position'] else 'خارج از بازار'
        pct_txt = f"{pct:+.1f}٪" if pct is not None else '—'
        days_txt = f"{r['days_active']}ر" if r['days_active'] is not None else '?ر'
        trades_txt = f" | {r['trades_7d']} معامله هفته" if r['trades_7d'] > 0 else ''
        lines.append(
            f"{emoji} <b>{r['name']}</b>\n"
            f"   {pos_txt} | سود/زیان: {pct_txt} | سرمایه: {r['capital']:,.0f}$ | {days_txt} فعال{trades_txt}"
        )

    lines += ['', '━━━ حالا چه کار کنیم؟ ━━━']
    continue_list, review_list, remove_list, new_list = [], [], [], []
    for r in report_rows:
        pct = r['upl_pct']
        da = r['days_active']
        ip = r['in_position']
        t7 = r['trades_7d']
        rec = recommend(pct, da, ip, t7)
        short_name = r['name'].split(' ', 1)[1] if ' ' in r['name'] else r['name']
        if rec.startswith('✅'):
            continue_list.append(short_name)
        elif rec.startswith('⚠️'):
            review_list.append(f"{short_name} ({pct:+.1f}٪)" if pct else short_name)
        elif rec.startswith('❌'):
            remove_list.append(f"{short_name} ({pct:+.1f}٪)" if pct else short_name)
        else:
            new_list.append(short_name)

    if continue_list:
        lines.append('✅ خوب کار می‌کنند: ' + '، '.join(continue_list))
    if new_list:
        lines.append('🆕 تازه شروع کرده‌اند: ' + '، '.join(new_list))
    if review_list:
        lines.append('⚠️ حواست بهشان باشد: ' + '، '.join(review_list))
    if remove_list:
        lines.append('❌ بیشتر از ۵٪ ضرر کرده‌اند: ' + '، '.join(remove_list))

    lines += [
        '',
        '━━━ راهنما ━━━',
        '🟢 بازدهی ≥ 3٪ | 🟡 بازدهی 0–3٪ | 🟠 ضرر 0–5٪ | 🔴 ضرر >5٪',
        f'<i>گزارش خودکار روزانه | حساب آزمایشی Alpaca</i>',
    ]

    msg = '\n'.join(lines)
    print(msg)

    # ---- لاگ ----
    log_entry = {
        'date': today_str,
        'week': week_num,
        'equity': equity,
        'cash': cash,
        'total_allocated': total_allocated,
        'total_cur_value': total_cur,
        'total_upl': total_upl_bots,
        'bots': [
            {k: v for k, v in r.items() if k != 'basis'}
            for r in report_rows
        ],
    }
    os.makedirs(os.path.join(STORE, 'weekly'), exist_ok=True)
    with open(os.path.join(STORE, 'weekly', 'log.jsonl'), 'a', encoding='utf-8') as f:
        f.write(json.dumps(log_entry, ensure_ascii=False) + '\n')

    # ---- گزارش تصویری (فونت B Titr / B Nazanin)؛ اگر ساخت تصویر خراب شد پیام متنی می‌رود ----
    REC_KEY = {'🆕': 'new', '⚪': 'idle', '✅': 'ok', '⚠': 'review', '❌': 'bad'}
    img_bots = []
    for r in report_rows:
        rec = recommend(r['upl_pct'], r['days_active'], r['in_position'], r['trades_7d'])
        img_bots.append({**{k: v for k, v in r.items() if k != 'basis'}, 'rec': REC_KEY.get(rec[0], 'idle'),
                         'dot': star(r['upl_pct']),
                         'short': r['name'].split(' ', 1)[1] if ' ' in r['name'] else r['name']})
    image_report = {'date': today_str, 'week': week_num, 'equity': equity, 'total_upl': total_upl_bots,
                    'total_allocated': total_allocated, 'bots': img_bots}
    if DRY:
        return 0
    try:
        import weekly_image
        out = os.path.join(os.getenv('RUNNER_TEMP', '/tmp'), 'bots_report.png')
        weekly_image.render(image_report, os.getenv('FONT_DIR', '/tmp/font/package'), out)
        send_photo(out, '📊 وضعیت ربات‌های من امروز')
    except Exception as e:
        print('image report failed, sending text:', type(e).__name__, str(e)[:200], file=sys.stderr)
        tg(msg)
    return 0


if __name__ == '__main__':
    sys.exit(main())
