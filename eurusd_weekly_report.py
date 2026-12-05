"""گزارش هفتگی بازدهی EUR/USD → FXE.

هر جمعه اجرا می‌شود و خلاصه هفته را به تلگرام می‌فرستد:
- P&L هفتگی و تجمعی
- وضعیت موقعیت باز
- معاملات هفته
- مقایسه با EUR/USD اسپات (بنچمارک)
"""
import datetime as dt
import os
import sys

import pandas as pd
import requests
import yfinance as yf

ENDPOINT = (os.getenv('ALPACA_ENDPOINT') or 'https://paper-api.alpaca.markets/v2').rstrip('/')


def tg(text: str):
    tok = os.getenv('TELEGRAM_BOT_TOKEN', '')
    if not tok:
        print(text)
        return
    for c in [c.strip() for c in os.getenv('TELEGRAM_CHAT_ID', '').split(',')
              if c.strip() and c.strip() != 'none']:
        try:
            requests.post(
                f'https://api.telegram.org/bot{tok}/sendMessage',
                data={'chat_id': c, 'text': text, 'parse_mode': 'HTML'},
                timeout=20,
            )
        except Exception:
            pass


def get_alpaca(path: str) -> dict | list:
    h = {
        'APCA-API-KEY-ID': os.getenv('ALPACA_KEY', ''),
        'APCA-API-SECRET-KEY': os.getenv('ALPACA_SECRET', ''),
    }
    r = requests.get(f'{ENDPOINT}/{path.lstrip("/")}', headers=h, timeout=15)
    r.raise_for_status()
    return r.json()


def fxe_week_return() -> float:
    """بازده FXE در هفته جاری."""
    raw = yf.download('FXE', period='10d', interval='1d', auto_adjust=True, progress=False)
    if isinstance(raw.columns, pd.MultiIndex):
        raw.columns = raw.columns.get_level_values(0)
    close = raw['Close'].dropna()
    if len(close) < 2:
        return 0.0
    return float((close.iloc[-1] / close.iloc[-5] - 1) * 100) if len(close) >= 5 else float((close.iloc[-1] / close.iloc[0] - 1) * 100)


def eurusd_week_return() -> float:
    """بازده EUR/USD اسپات در هفته جاری (بنچمارک)."""
    raw = yf.download('EURUSD=X', period='10d', interval='1d', auto_adjust=True, progress=False)
    if isinstance(raw.columns, pd.MultiIndex):
        raw.columns = raw.columns.get_level_values(0)
    close = raw['Close'].dropna()
    if len(close) < 2:
        return 0.0
    return float((close.iloc[-1] / close.iloc[-5] - 1) * 100) if len(close) >= 5 else float((close.iloc[-1] / close.iloc[0] - 1) * 100)


def main():
    today = dt.date.today()
    week_start = today - dt.timedelta(days=today.weekday())

    # حساب Alpaca
    try:
        acct = get_alpaca('account')
        equity = float(acct.get('equity', 0))
        last_eq = float(acct.get('last_equity', equity))
        portfolio_value = float(acct.get('portfolio_value', equity))
        buying_power = float(acct.get('buying_power', 0))
    except Exception as e:
        tg(f'⛔️ EUR/USD Weekly — خطا در اتصال Alpaca:\n{e}')
        sys.exit(1)

    # موقعیت FXE
    try:
        positions = get_alpaca('positions')
        fxe_pos = next((p for p in positions if p['symbol'] == 'FXE'), None)
    except Exception:
        fxe_pos = None

    # بازده‌ها
    fxe_ret = fxe_week_return()
    bench_ret = eurusd_week_return()

    # P&L هفتگی از Alpaca
    week_pnl = equity - last_eq
    week_pnl_pct = (week_pnl / last_eq * 100) if last_eq > 0 else 0

    # اطلاعات موقعیت
    if fxe_pos:
        pos_qty   = int(float(fxe_pos.get('qty', 0)))
        pos_val   = float(fxe_pos.get('market_value', 0))
        pos_pnl   = float(fxe_pos.get('unrealized_pl', 0))
        pos_pnl_pct = float(fxe_pos.get('unrealized_plpc', 0)) * 100
        avg_entry = float(fxe_pos.get('avg_entry_price', 0))
        cur_price = float(fxe_pos.get('current_price', 0))
        pos_txt = (
            f"\n📦 <b>موقعیت باز FXE</b>\n"
            f"  تعداد: {pos_qty} سهم\n"
            f"  ارزش: ${pos_val:,.2f}\n"
            f"  قیمت ورود: ${avg_entry:.2f} | فعلی: ${cur_price:.2f}\n"
            f"  P&L باز: {'🟢' if pos_pnl >= 0 else '🔴'} ${pos_pnl:+,.2f} ({pos_pnl_pct:+.2f}٪)"
        )
    else:
        pos_txt = "\n📦 موقعیت باز: ندارد (نقد)"

    # خواندن معاملات هفته از CSV حسابرسی
    trades_this_week = []
    trades_csv = 'data/eurusd_trades.csv'
    if os.path.exists(trades_csv):
        try:
            tr_df = pd.read_csv(trades_csv)
            tr_df['date'] = pd.to_datetime(tr_df['date']).dt.date
            trades_this_week = tr_df[tr_df['date'] >= week_start].to_dict('records')
        except Exception:
            pass

    trades_txt = ''
    if trades_this_week:
        lines = []
        for t in trades_this_week:
            icon = '🟢' if str(t.get('type','')) == 'BUY' else ('✅' if float(t.get('pnl', 0) or 0) > 0 else '❌')
            pnl_str = f" | ${float(t['pnl']):+.2f}" if t.get('pnl') is not None else ''
            lines.append(f"  {icon} {t['date']} {t['type']}{pnl_str}")
        trades_txt = '\n\n📋 <b>معاملات این هفته</b>\n' + '\n'.join(lines)
    else:
        trades_txt = '\n\n📋 معامله‌ای این هفته ثبت نشد'

    # ساخت گزارش
    alpha = fxe_ret - bench_ret
    report = (
        f"📊 <b>گزارش هفتگی EUR/USD → FXE</b>\n"
        f"هفته منتهی به {today}\n"
        f"{'─' * 32}\n\n"
        f"💹 <b>بازدهی هفته</b>\n"
        f"  FXE (استراتژی): {'🟢' if fxe_ret >= 0 else '🔴'} {fxe_ret:+.2f}٪\n"
        f"  EUR/USD (بنچمارک): {bench_ret:+.2f}٪\n"
        f"  Alpha نسبت به بنچمارک: {'🟢' if alpha >= 0 else '🔴'} {alpha:+.2f}٪\n\n"
        f"💰 <b>حساب Alpaca</b>\n"
        f"  ارزش پرتفو: ${portfolio_value:,.2f}\n"
        f"  P&L هفتگی: {'🟢' if week_pnl >= 0 else '🔴'} ${week_pnl:+,.2f} ({week_pnl_pct:+.2f}٪)\n"
        f"  نقدینگی: ${buying_power:,.2f}"
        f"{pos_txt}"
        f"{trades_txt}\n"
        f"{'─' * 32}\n"
        f"⚙️ استراتژی: EMA200 + RSI + MACD + COT | Sleeve: $5,000"
    )

    tg(report)
    print(report)


if __name__ == '__main__':
    main()
