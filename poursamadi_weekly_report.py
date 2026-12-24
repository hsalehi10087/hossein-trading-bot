"""گزارش هفتگی ربات «پورصمدی» (SP2L/MicroMap) — هر جمعه.

از دفتر حسابرسی SQLite (datastore/poursamadi/audit.sqlite) سود/زیان تحقق‌یافته‌ی هر نماد و معاملات
بسته‌شده‌ی هفته را می‌خواند؛ عملکرد FXE/IAU را با بنچمارک EUR/USD و طلای اسپات هفته مقایسه می‌کند.
"""
import datetime as dt
import os
import sqlite3
import sys

import pandas as pd
import requests
import yfinance as yf

STORE = os.getenv('DATASTORE', 'datastore')
DB = os.path.join(STORE, 'poursamadi', 'audit.sqlite')
ENDPOINT = (os.getenv('ALPACA_ENDPOINT') or 'https://paper-api.alpaca.markets/v2').rstrip('/')
if not ENDPOINT.endswith('/v2'):
    ENDPOINT += '/v2'
H = {'APCA-API-KEY-ID': os.getenv('ALPACA_KEY', ''), 'APCA-API-SECRET-KEY': os.getenv('ALPACA_SECRET', '')}


def tg(text: str):
    tok = os.getenv('TELEGRAM_BOT_TOKEN', '')
    for c in [c.strip() for c in os.getenv('TELEGRAM_CHAT_ID', '').split(',') if c.strip() and c.strip() != 'none']:
        try:
            requests.post(f'https://api.telegram.org/bot{tok}/sendMessage',
                          data={'chat_id': c, 'text': text, 'parse_mode': 'HTML'}, timeout=20)
        except Exception as e:
            print('telegram error', e, file=sys.stderr)


def get(path):
    r = requests.get(ENDPOINT + path, headers=H, timeout=30)
    r.raise_for_status()
    return r.json()


def week_return(symbol: str) -> float:
    raw = yf.download(symbol, period='10d', interval='1d', auto_adjust=True, progress=False)
    if isinstance(raw.columns, pd.MultiIndex):
        raw.columns = raw.columns.get_level_values(0)
    close = raw['Close'].dropna()
    if len(close) < 2:
        return 0.0
    n = min(5, len(close) - 1)
    return float((close.iloc[-1] / close.iloc[-1 - n] - 1) * 100)


def main():
    today = dt.date.today()
    week_start = (today - dt.timedelta(days=today.weekday())).isoformat()
    lines = ['<b>🎯 پورصمدی — گزارش هفتگی (EUR/USD و طلا)</b>', f'هفته‌ی منتهی به {today.isoformat()}', '']

    if not os.path.exists(DB):
        lines.append('هنوز هیچ معامله‌ای ثبت نشده (دفتر حسابرسی خالی است).')
        print('\n'.join(lines))
        tg('\n'.join(lines))
        return

    db = sqlite3.connect(DB)
    trades_week = db.execute(
        "SELECT symbol, side, qty, status, ts_utc FROM \"order\" WHERE ts_utc >= ? ORDER BY ts_utc",
        (week_start,)).fetchall()
    decisions_week = db.execute(
        "SELECT symbol, action, outcome, reason_json, ts_utc FROM decision WHERE ts_utc >= ? ORDER BY ts_utc",
        (week_start,)).fetchall()

    try:
        acct = get('/account')
        equity = float(acct.get('equity', 0))
    except Exception:
        equity = 0.0

    for sym, bench in (('FXE', 'EURUSD=X'), ('IAU', 'XAUUSD=X')):
        rpl = db.execute(
            "SELECT o.side, f.filled_qty, f.filled_avg_price FROM fill f JOIN \"order\" o "
            "USING(client_order_id) WHERE o.symbol=? AND f.filled_qty>0 ORDER BY f.filled_at",
            (sym,)).fetchall()
        qty = cost = pl = 0.0
        closed_trades = 0
        for side, q, px in rpl:
            if side == 'buy':
                qty, cost = qty + q, cost + q * px
            elif qty > 0:
                avg = cost / qty
                pl += (px - avg) * q
                qty, cost = qty - q, cost - avg * q
                closed_trades += 1
        n_week = sum(1 for s, side, q, st, ts in trades_week if s == sym and st == 'submitted')
        bench_pct = week_return(bench)
        lines.append(f'<b>{sym}</b> (بنچمارک {bench}):')
        lines.append(f'  سود/زیان تحقق‌یافته (کل): {pl:+,.2f}$ | معاملات بسته‌شده (کل): {closed_trades}')
        lines.append(f'  سفارش‌های این هفته: {n_week} | بازده هفتگی بنچمارک: {bench_pct:+.2f}%')

    n_none = sum(1 for s, a, o, r, ts in decisions_week if a == 'none')
    n_blocked = sum(1 for s, a, o, r, ts in decisions_week if str(o).startswith('blocked'))
    lines.append('')
    lines.append(f'تصمیم‌های بدون اقدام این هفته: {n_none} | مسدودشده توسط ریسک/هماهنگ‌کننده: {n_blocked}')
    lines.append(f'ارزش حساب فعلی (کل پورتفوی آزمایشی): {equity:,.0f}$')
    lines.append('')
    lines.append('<i>یادآوری: این حساب آزمایشی (Paper) است؛ پارامترها طبق قرارداد مرسوم این مخزن '
                 'هر چند هفته با بک‌تست بازبینی می‌شوند.</i>')

    msg = '\n'.join(lines)
    print(msg)
    tg(msg)


if __name__ == '__main__':
    main()
