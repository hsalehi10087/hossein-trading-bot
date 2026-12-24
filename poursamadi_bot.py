"""ربات «پورصمدی» — استخراج‌شده از تحلیل دوره‌ی محمدعلی پورصمدی (SP2L / Pro-BTB / MicroMap / Time Strategy).

سیگنال از EUR/USD و طلای جهانی (اسپات)؛ معامله روی FXE و IAU در حساب آزمایشی Alpaca (فقط خرید —
این حساب بدون مارجین است، پس جهت نزولی پورصمدی که نیاز به Short EUR/طلا دارد قابل اجرا نیست و فقط
گزارش می‌شود، معامله نمی‌شود).

خلاصه‌ی روش (از رونوشت دوره استخراج شد):
  • اسپایک = حرکت شارپ (≥ spike_atr_mult × ATR) با اکثریت کندل‌های هم‌جهت در trend_lookback کندل اخیر.
  • بعد از اسپایک، قیمت باید یک «Pullback» به سطح قبلی بزند و با یک کندل تایید (کی‌بار) برگردد — دقیقاً
    مکانیزم H1/H2/H3 در MicroMap و Leg۱→Leg۲ در SP2L.
  • حد ضرر = کف/سقف کندل تاییدکننده (تنگ)، هدف = reward_r_multiple × فاصله‌ی ریسک (پیش‌فرض محافظه‌کارانه ۳R
    از بازه‌ی ۲ تا ۱۰ خودِ پورصمدی).
  • فیلتر زمینه (Context) طبق تاکید خودش: ورود فقط اگر نزدیک یک سطح رند قیمتی باشیم یا داخل یکی از
    پنجره‌های زمانی معتبر (باز شدن لندن/نیویورک) — بدون زمینه، سیگنال نادیده گرفته می‌شود.
  • Exhaustion Gap: از لگ سوم به بعد در همان سوئینگ وارد نمی‌شویم (ای‌گپ در برابر پی‌گپ).

این پیاده‌سازی روی کندل‌های ساعتی (H1) FXE/IAU/EURUSD=X/XAUUSD=X اجرا می‌شود — ساده‌سازی صادقانه‌ی
ریزساختار کندل‌به‌کندل M1 دوره که روی ساعات محدود بازار آمریکا و داده‌ی ETF قابل بازسازی کامل نیست.
نتایج هر هفته (poursamadi_weekly_report.py) گزارش و پارامترها طبق قرارداد مرسوم این مخزن (مثل ربات طلا)
هر چند هفته با بک‌تست بازبینی می‌شوند.
"""
import datetime as dt
import json
import math
import os
import sys

import pandas as pd
import requests
import yaml
import yfinance as yf

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from engine.audit import Audit          # noqa: E402
from engine.broker import AlpacaPaper   # noqa: E402

ROOT = os.path.dirname(os.path.abspath(__file__))
RULES_PATH = os.path.join(ROOT, 'rules', 'poursamadi.yaml')
STORE = os.getenv('DATASTORE', 'datastore')
STATE_PATH = os.path.join(STORE, 'poursamadi', 'state.json')
ENDPOINT = (os.getenv('ALPACA_ENDPOINT') or 'https://paper-api.alpaca.markets/v2').rstrip('/')
if not ENDPOINT.endswith('/v2'):
    ENDPOINT += '/v2'
DRY = os.getenv('DRY_RUN', 'false').lower() == 'true'
KILL = os.getenv('KILL_SWITCH', 'false').lower() == 'true'
COMMIT = (os.getenv('GITHUB_SHA') or 'local')[:7]
SLEEVE = 'poursamadi'


# ───────────────────────── قوانین ──────────────────────────
def load_rules(path=RULES_PATH):
    with open(path, encoding='utf-8') as f:
        r = yaml.safe_load(f)
    errs = []
    if r.get('reward_r_multiple', 0) <= 0:
        errs.append('reward_r_multiple must be positive')
    if not (0 < r.get('risk_pct_per_trade', 0) < 0.2):
        errs.append('risk_pct_per_trade out of range')
    for key in ('fx', 'gold'):
        if key not in r['symbols']:
            errs.append(f'missing symbols.{key}')
    if errs:
        raise ValueError('invalid poursamadi rules: ' + '; '.join(errs))
    return r


# ───────────────────── اندیکاتور خام ────────────────────────
def atr(df: pd.DataFrame, n: int = 14) -> pd.Series:
    tr = pd.concat([
        df.High - df.Low,
        (df.High - df.Close.shift()).abs(),
        (df.Low - df.Close.shift()).abs(),
    ], axis=1).max(axis=1)
    return tr.ewm(alpha=1 / n, adjust=False).mean()


def flat(df: pd.DataFrame) -> pd.DataFrame:
    if isinstance(df.columns, pd.MultiIndex):
        df.columns = df.columns.get_level_values(0)
    return df[['High', 'Low', 'Close']].dropna()


# ───────────────── هسته‌ی منطق (قابل آزمون خالص) ─────────────
def detect_spike(df: pd.DataFrame, rules: dict):
    """جهت اسپایک جاری را برمی‌گرداند: 'up' | 'down' | None، به‌همراه ATR فعلی."""
    tl = int(rules['trend_lookback'])
    a = atr(df, int(rules['atr_period']))
    atr_i = float(a.iloc[-1])
    if atr_i <= 0 or len(df) < tl + 2:
        return None, atr_i
    net_move = float(df.Close.iloc[-1] - df.Close.iloc[-1 - tl])
    diffs = df.Close.diff().iloc[-tl:]
    up_bars = int((diffs > 0).sum())
    down_bars = int((diffs < 0).sum())
    need = math.ceil(0.6 * tl)
    if net_move >= rules['spike_atr_mult'] * atr_i and up_bars >= need:
        return 'up', atr_i
    if -net_move >= rules['spike_atr_mult'] * atr_i and down_bars >= need:
        return 'down', atr_i
    return None, atr_i


def pullback_trigger(df: pd.DataFrame, direction: str, rules: dict):
    """آیا الگوی Leg/H۱-H۲-H۳: اصلاح به سطح قبلی + کندل تاییدی (کی‌بار) رخ داده؟"""
    pb = int(rules['pullback_bars'])
    if len(df) < pb + 3:
        return False
    if direction == 'up':
        swing_low = float(df.Low.iloc[-(pb + 2):-2].min())
        prev_low = float(df.Low.iloc[-2])
        confirm = float(df.Close.iloc[-1]) > float(df.High.iloc[-2])
        return prev_low <= swing_low * 1.0005 and confirm
    if direction == 'down':
        swing_high = float(df.High.iloc[-(pb + 2):-2].max())
        prev_high = float(df.High.iloc[-2])
        confirm = float(df.Close.iloc[-1]) < float(df.Low.iloc[-2])
        return prev_high >= swing_high * 0.9995 and confirm
    return False


def context_ok(price: float, now_utc: dt.datetime, atr_i: float, grid: float, rules: dict) -> tuple:
    if not rules.get('require_context', True):
        return True, 'بدون الزام زمینه'
    nearest = round(price / grid) * grid
    round_ok = abs(price - nearest) <= rules['round_level_tolerance_atr_mult'] * atr_i
    h = now_utc.hour
    time_ok = any(a <= h < b for a, b in rules['time_windows_utc'])
    if round_ok and time_ok:
        return True, 'سطح رند + پنجره‌ی زمانی'
    if round_ok:
        return True, 'نزدیک سطح رند قیمتی'
    if time_ok:
        return True, 'داخل پنجره‌ی زمانی معتبر'
    return False, 'بدون زمینه (نه سطح رند، نه پنجره‌ی زمانی)'


def decide_symbol(key: str, cfg: dict, sig_df: pd.DataFrame, trade_price: float,
                  sig_price: float, held_qty: float, state: dict, rules: dict,
                  now_utc: dt.datetime, code_commit: str, dry_run: bool) -> dict:
    direction, atr_i = detect_spike(sig_df, rules)
    legs_taken = int(state.get('legs_taken', 0))
    exhaustion = int(rules['exhaustion_leg_count'])
    data_date = str(sig_df.index[-1])
    base = dict(strategy=f'poursamadi_{key}', rule_version=rules['version'], code_commit=code_commit,
                data_date=data_date, symbol=cfg['trade_symbol'], dry_run=dry_run,
                reason=dict(signal_symbol=cfg['signal_symbol'], direction=direction, atr=round(atr_i, 5),
                           sig_price=round(sig_price, 5), trade_price=round(trade_price, 4),
                           legs_taken=legs_taken, held_qty=held_qty))

    # ── خروج از موضع باز: چک حد ضرر/هدف محلی ─────────────
    pos = state.get('position')
    if pos:
        exit_reason = None
        if trade_price <= pos['stop']:
            exit_reason = f"حد ضرر خورد ({pos['stop']:.4f})"
        elif trade_price >= pos['target']:
            exit_reason = f"هدف R{rules['reward_r_multiple']:g} رسید ({pos['target']:.4f})"
        if exit_reason:
            base.update(decision_id=f"poursamadi-{key}-exit-{data_date}", signal=0, action='sell',
                       qty=int(pos['qty']), reason={**base['reason'], 'exit_reason': exit_reason,
                                                     'entry': pos['entry'], 'stop': pos['stop'], 'target': pos['target']})
            return base
        base.update(decision_id=f"poursamadi-{key}-hold-{data_date}", signal=1, action='none', qty=0,
                   reason={**base['reason'], 'note': 'در موضع — منتظر حد ضرر/هدف', 'entry': pos['entry'],
                           'stop': pos['stop'], 'target': pos['target']})
        return base

    # ── فقط جهت صعودی قابل معامله است (حساب بدون مارجین؛ Short پشتیبانی نمی‌شود) ──
    if direction != 'up' or held_qty > 0 or legs_taken >= exhaustion - 1:
        note = ('اسپایک نزولی — نیاز به Short دارد، این حساب مارجین ندارد' if direction == 'down' else
               ('Exhaustion — لگ سوم به بعد، صرف‌نظر' if legs_taken >= exhaustion - 1 else 'اسپایک فعالی نیست'))
        base.update(decision_id=f"poursamadi-{key}-none-{data_date}", signal=0, action='none', qty=0,
                   reason={**base['reason'], 'note': note})
        return base

    if not pullback_trigger(sig_df, 'up', rules):
        base.update(decision_id=f"poursamadi-{key}-wait-{data_date}", signal=0, action='none', qty=0,
                   reason={**base['reason'], 'note': 'منتظر پول‌بک و کندل تاییدی (Leg)'})
        return base

    ok, ctx_why = context_ok(trade_price, now_utc, atr_i, cfg['round_level_grid'], rules)
    if not ok:
        base.update(decision_id=f"poursamadi-{key}-noctx-{data_date}", signal=0, action='none', qty=0,
                   reason={**base['reason'], 'note': ctx_why})
        return base

    # ── سایز و حد ضرر/هدف ────────────────────────────────
    trigger_low_sig = float(sig_df.Low.iloc[-2])
    risk_per_unit_sig = max(float(sig_price) - trigger_low_sig, 1e-9) + rules['stop_buffer_atr_mult'] * atr_i
    ratio = trade_price / sig_price
    risk_per_unit_trade = risk_per_unit_sig * ratio
    stop = round(trade_price - risk_per_unit_trade, 4)
    target = round(trade_price + rules['reward_r_multiple'] * risk_per_unit_trade, 4)
    risk_usd = cfg['capital_usd'] * rules['risk_pct_per_trade']
    qty = max(0, int(risk_usd / max(risk_per_unit_trade, 1e-6)))
    max_qty_by_capital = int(cfg['capital_usd'] / trade_price)
    qty = min(qty, max_qty_by_capital)

    if qty <= 0:
        base.update(decision_id=f"poursamadi-{key}-noqty-{data_date}", signal=0, action='none', qty=0,
                   reason={**base['reason'], 'note': 'حجم محاسبه‌شده صفر شد'})
        return base

    base.update(decision_id=f"poursamadi-{key}-buy-{data_date}", signal=1, action='buy', qty=qty,
               reason={**base['reason'], 'note': f'ورود Leg{legs_taken + 1} | زمینه: {ctx_why}',
                       'entry': round(trade_price, 4), 'stop': stop, 'target': target,
                       'risk_usd': round(risk_usd, 2)})
    return base


# ───────────────────── ریسک مستقل از سیگنال ──────────────────
def risk_checks(rules: dict, d: dict, orders_today: int, already_ordered: bool) -> list:
    k = rules['risk']
    if d['action'] == 'none':
        return []
    r = d['reason']
    order_usd = d['qty'] * r.get('trade_price', 0)
    out = [
        ('symbol_allowed', d['symbol'] in k['allowed_symbols'], d['symbol']),
        ('paper_only', 'paper-api' in ENDPOINT, ENDPOINT),
        ('kill_switch', not (KILL and d['action'] == 'buy'), f'kill={KILL}'),
        ('max_order_usd', order_usd <= k['max_order_usd'], f'{order_usd:.0f}<={k["max_order_usd"]}'),
        ('max_orders_per_day', orders_today < k['max_orders_per_day'], f'{orders_today}<{k["max_orders_per_day"]}'),
        ('not_duplicate', not already_ordered, d['decision_id']),
    ]
    return [{'name': n, 'passed': bool(p), 'detail': str(x)} for n, p, x in out]


# ───────────────────────── تلگرام ──────────────────────────
def tg(text: str):
    tok = os.getenv('TELEGRAM_BOT_TOKEN', '')
    for c in [c.strip() for c in os.getenv('TELEGRAM_CHAT_ID', '').split(',') if c.strip() and c.strip() != 'none']:
        try:
            requests.post(f'https://api.telegram.org/bot{tok}/sendMessage',
                          data={'chat_id': c, 'text': text, 'parse_mode': 'HTML'}, timeout=20)
        except Exception as e:
            print('telegram error', e, file=sys.stderr)


def load_state() -> dict:
    if os.path.exists(STATE_PATH):
        try:
            return json.load(open(STATE_PATH, encoding='utf-8'))
        except Exception:
            pass
    return {}


def save_state(state: dict):
    os.makedirs(os.path.dirname(STATE_PATH), exist_ok=True)
    json.dump(state, open(STATE_PATH, 'w', encoding='utf-8'), ensure_ascii=False, indent=2)


# ───────────────────────── اجرای اصلی ──────────────────────
def main(conductor=None, notify=True):
    rules = load_rules()
    now_utc = dt.datetime.now(dt.timezone.utc)
    audit = Audit(os.path.join(STORE, 'poursamadi', 'audit.sqlite'))
    broker = AlpacaPaper(ENDPOINT, os.getenv('ALPACA_KEY', ''), os.getenv('ALPACA_SECRET', ''))
    all_state = load_state()
    acct = broker.account()

    lines = ['<b>🎯 پورصمدی — EUR/USD و طلا (حساب آزمایشی)</b>', now_utc.strftime('%Y-%m-%d %H:%M UTC'), '']
    today_orders = sum(1 for v in all_state.values() if v.get('last_order_date') == now_utc.date().isoformat())

    for key, cfg in rules['symbols'].items():
        st = all_state.setdefault(key, {})
        try:
            sig_raw = flat(yf.download(cfg['signal_symbol'], period='60d', interval='1h',
                                       progress=False, auto_adjust=True))
            if len(sig_raw) < rules['trend_lookback'] + 5:
                lines.append(f"{cfg['trade_symbol']}: داده‌ی ناکافی ({cfg['signal_symbol']})")
                continue
            sig_price = float(sig_raw.Close.iloc[-1])
            trade_raw = flat(yf.download(cfg['trade_symbol'], period='5d', interval='1h',
                                         progress=False, auto_adjust=True))
            trade_price = float(trade_raw.Close.iloc[-1])
        except Exception as e:
            lines.append(f"{cfg['trade_symbol']}: خطای داده — {e}")
            continue

        pos = broker.position(cfg['trade_symbol'])
        held = float(pos['qty']) if pos else 0.0

        d = decide_symbol(key, cfg, sig_raw, trade_price, sig_price, held, st, rules, now_utc, COMMIT, DRY)
        base_id = d['decision_id']
        d['decision_id'] = audit.unique_id(base_id)
        risk = risk_checks(rules, d, today_orders, audit.has_order(base_id))
        failed = [c for c in risk if not c['passed']]

        outcome, note = 'no_action', ''
        if d['action'] == 'none':
            outcome = 'no_action'
        elif failed:
            outcome = 'blocked:' + ','.join(c['name'] for c in failed)
            note = ' ⛔ ' + '، '.join(c['name'] for c in failed)
        else:
            resp, bid = '', None
            qty = d['qty']
            if conductor is not None:
                qty, pc = conductor.approve(SLEEVE, {'symbol': cfg['trade_symbol'], 'side': d['action'],
                                                      'qty': d['qty'], 'price': trade_price})
                risk += pc
            if qty <= 0:
                outcome = 'blocked:conductor'
                note = ' ⛔ هماهنگ‌کننده رد کرد'
            elif DRY:
                outcome, note = 'dry_run', f' (آزمایشی خشک: {qty} واحد)'
            else:
                if qty < d['qty']:
                    d['qty'] = qty
                ok, bid, resp = broker.submit(cfg['trade_symbol'], d['action'], d['qty'], base_id)
                outcome = 'submitted' if ok else 'rejected'
                note = ' ✅ سفارش ثبت شد' if ok else f' ❌ رد شد: {resp[:100]}'
                if ok:
                    today_orders += 1
                    st['last_order_date'] = now_utc.date().isoformat()
            audit.record_order(base_id, d['decision_id'], cfg['trade_symbol'], d['action'], d['qty'],
                               outcome, bid, resp)
        audit.record_decision(d, risk, outcome)

        # ── به‌روزرسانی وضعیت لگ/موضع (فقط وقتی واقعاً ثبت شد یا DRY نبود رد نشد) ──
        if d['action'] == 'buy' and outcome in ('submitted', 'dry_run'):
            r = d['reason']
            st['position'] = {'entry': r['entry'], 'stop': r['stop'], 'target': r['target'], 'qty': d['qty'],
                              'opened_at': now_utc.isoformat()}
            st['legs_taken'] = int(st.get('legs_taken', 0)) + 1
        elif d['action'] == 'sell' and outcome in ('submitted', 'dry_run'):
            st['position'] = None
            st['legs_taken'] = 0

        emoji = {'buy': '🟢', 'sell': '🔴', 'none': '⚪'}[d['action']]
        lines.append(f"{emoji} <b>{cfg['trade_symbol']}</b> ({cfg['signal_symbol']}) — {d['reason'].get('note', '')}{note}")
        if d['action'] != 'none':
            lines.append(f"   قیمت: {trade_price:.4f} | تعداد: {d['qty']}")

    all_state_saved = all_state
    save_state(all_state_saved)

    lines.append('')
    lines.append(f"حساب: {float(acct.get('equity', 0)):,.0f}$ | قدرت خرید: {float(acct.get('buying_power', 0)):,.0f}$")
    lines.append('🔧 DRY RUN' if DRY else '✅ معامله‌ی واقعی (آزمایشی)')
    msg = '\n'.join(lines)
    print(msg)
    if notify:
        tg(msg)
    return {'sleeve': SLEEVE, 'lines': lines}


if __name__ == '__main__':
    main()
