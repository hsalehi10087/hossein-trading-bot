"""
EUR/USD → FXE Daily Trading Bot
سیگنال از EUR/USD، معامله FXE روی Alpaca Paper

استراتژی چندگانه (Multi-Regime):
  1. Trend Following — در روند قوی صعودی
  2. Oversold Bounce — در رنج با RSI اشباع فروش
  3. EMA Pullback   — بازگشت به EMA در روند متوسط

گزارش فارسی به تلگرام هر روز بعد از بسته شدن بازار آمریکا
"""
import os
import sys
import math
import logging
import warnings
from datetime import datetime, timezone, timedelta
from pathlib import Path

import pandas as pd
import numpy as np
import requests
import yaml
import yfinance as yf

warnings.filterwarnings("ignore")

# ─── لاگ ─────────────────────────────────────────────────
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s  %(levelname)-8s  %(message)s",
    datefmt="%Y-%m-%d %H:%M:%S",
)
log = logging.getLogger("eurusd_fxe")

# ─── محیط ────────────────────────────────────────────────
DRY_RUN      = os.getenv("DRY_RUN", "false").lower() == "true"
KILL_SWITCH  = os.getenv("KILL_SWITCH", "false").lower() == "true"
BOT_TOKEN    = os.getenv("TELEGRAM_BOT_TOKEN", "")
CHAT_ID      = os.getenv("TELEGRAM_CHAT_ID", "")
ALPACA_URL   = os.getenv("ALPACA_ENDPOINT", "https://paper-api.alpaca.markets")
ALPACA_KEY   = os.getenv("ALPACA_KEY", "")
ALPACA_SEC   = os.getenv("ALPACA_SECRET", "")
RULES_PATH   = Path("rules/eurusd_fxe.yaml")

# ─── بارگذاری rules ──────────────────────────────────────
def load_rules() -> dict:
    if RULES_PATH.exists():
        with open(RULES_PATH) as f:
            return yaml.safe_load(f)
    return {
        "signal_symbol": "EURUSD=X",
        "trade_symbol": "FXE",
        "sleeve_usd": 5000,
        "ema_fast": 20,
        "ema_med": 50,
        "ema_slow": 100,
        "rsi_period": 14,
        "atr_period": 14,
        "atr_sl_trend": 1.5,
        "atr_tp_trend": 3.5,
        "atr_sl_mr": 1.2,
        "atr_tp_mr": 2.0,
        "max_position_usd": 5500,
        "adx_period": 14,
        "bb_period": 20,
    }

RULES = load_rules()

# ─── توابع اندیکاتور ─────────────────────────────────────
def _ema(s: pd.Series, n: int) -> pd.Series:
    return s.ewm(span=n, adjust=False).mean()


def _rsi(close: pd.Series, n: int = 14) -> pd.Series:
    d = close.diff()
    g = d.clip(lower=0).ewm(alpha=1 / n, adjust=False).mean()
    l = (-d.clip(upper=0)).ewm(alpha=1 / n, adjust=False).mean()
    return 100 - 100 / (1 + g / l.replace(0, 1e-9))


def _atr(df: pd.DataFrame, n: int = 14) -> pd.Series:
    tr = pd.concat(
        [
            df.High - df.Low,
            (df.High - df.Close.shift()).abs(),
            (df.Low - df.Close.shift()).abs(),
        ],
        axis=1,
    ).max(axis=1)
    return tr.ewm(alpha=1 / n, adjust=False).mean()


def _adx(df: pd.DataFrame, n: int = 14):
    h, l, c = df.High, df.Low, df.Close
    up = h - h.shift()
    dn = l.shift() - l
    pdm = up.where((up > dn) & (up > 0), 0.0)
    ndm = dn.where((dn > up) & (dn > 0), 0.0)
    tr = pd.concat(
        [h - l, (h - c.shift()).abs(), (l - c.shift()).abs()], axis=1
    ).max(axis=1)
    atr_e = tr.ewm(alpha=1 / n, adjust=False).mean()
    pdi = 100 * pdm.ewm(alpha=1 / n, adjust=False).mean() / atr_e
    ndi = 100 * ndm.ewm(alpha=1 / n, adjust=False).mean() / atr_e
    dx = 100 * (pdi - ndi).abs() / (pdi + ndi + 1e-9)
    return dx.ewm(alpha=1 / n, adjust=False).mean(), pdi, ndi


# ─── COT data ────────────────────────────────────────────
def fetch_cot_change(lookback_weeks: int = 4) -> float | None:
    """تغییر موضع خالص non-commercial EUR futures در N هفته اخیر."""
    url = (
        "https://raw.githubusercontent.com/datasets/cftc/main"
        "/data/futures_non_commercial_eur.csv"
    )
    try:
        df_cot = pd.read_csv(url, parse_dates=["Date"])
        df_cot = df_cot.sort_values("Date").tail(lookback_weeks + 1)
        if len(df_cot) < 2:
            return None
        net_new = df_cot["Net"].iloc[-1]
        net_old = df_cot["Net"].iloc[0]
        base = max(abs(net_old), 1)
        return (net_new - net_old) / base * 100
    except Exception as exc:
        log.warning("COT fetch failed: %s", exc)
        return None


# ─── Alpaca helpers ──────────────────────────────────────
def _headers() -> dict:
    return {"APCA-API-KEY-ID": ALPACA_KEY, "APCA-API-SECRET-KEY": ALPACA_SEC}


def get_position(symbol: str) -> dict | None:
    try:
        r = requests.get(f"{ALPACA_URL}/v2/positions/{symbol}", headers=_headers(), timeout=10)
        return r.json() if r.ok else None
    except Exception as e:
        log.error("Position fetch: %s", e)
        return None


def get_account() -> dict:
    try:
        r = requests.get(f"{ALPACA_URL}/v2/account", headers=_headers(), timeout=10)
        return r.json() if r.ok else {}
    except Exception as e:
        log.error("Account fetch: %s", e)
        return {}


def place_order(symbol: str, side: str, qty: int) -> dict | None:
    if DRY_RUN:
        log.info("[DRY] %s %d %s", side.upper(), qty, symbol)
        return {"id": "dry-run", "status": "dry_run"}
    try:
        payload = {
            "symbol": symbol,
            "qty": str(qty),
            "side": side,
            "type": "market",
            "time_in_force": "day",
        }
        r = requests.post(f"{ALPACA_URL}/v2/orders", json=payload, headers=_headers(), timeout=10)
        return r.json() if r.ok else None
    except Exception as e:
        log.error("Order error: %s", e)
        return None


# ─── تصمیم معاملاتی ─────────────────────────────────────
def decide(eurusd_df: pd.DataFrame, pos: dict | None, rules: dict) -> dict:
    """
    خروجی: {action: BUY|SELL|HOLD, strategy: ..., reason: ..., details: {}}
    """
    close = eurusd_df.Close
    ef = int(rules.get("ema_fast", 20))
    em = int(rules.get("ema_med", 50))
    es = int(rules.get("ema_slow", 100))
    rp = int(rules.get("rsi_period", 14))
    ap = int(rules.get("atr_period", 14))
    bp = int(rules.get("bb_period", 20))
    adp = int(rules.get("adx_period", 14))

    e_fast = _ema(close, ef)
    e_med  = _ema(close, em)
    e_slow = _ema(close, es)
    rsi_   = _rsi(close, rp)
    at     = _atr(eurusd_df, ap)
    adx_v, pdi_v, ndi_v = _adx(eurusd_df, adp)

    bb_mid = close.rolling(bp).mean()
    bb_std = close.rolling(bp).std()
    bb_lo  = bb_mid - 2 * bb_std

    stoch_k = (
        (close - eurusd_df.Low.rolling(14).min())
        / (eurusd_df.High.rolling(14).max() - eurusd_df.Low.rolling(14).min() + 1e-9)
        * 100
    ).rolling(3).mean()

    px     = float(close.iloc[-1])
    at_    = float(at.iloc[-1])
    rsi_i  = float(rsi_.iloc[-1])
    adx_i  = float(adx_v.iloc[-1])
    pdi_i  = float(pdi_v.iloc[-1])
    ndi_i  = float(ndi_v.iloc[-1])
    ef_i   = float(e_fast.iloc[-1])
    em_i   = float(e_med.iloc[-1])
    es_i   = float(e_slow.iloc[-1])
    bb_lo_i  = float(bb_lo.iloc[-1])
    bb_mid_i = float(bb_mid.iloc[-1])
    stoch_i  = float(stoch_k.iloc[-1]) if not pd.isna(stoch_k.iloc[-1]) else 50.0

    # وضعیت بازار
    trending  = adx_i > 20
    bull_str  = ef_i > em_i > es_i and px > es_i
    bull_weak = em_i > es_i and px > es_i
    bear_str  = ef_i < em_i < es_i and px < es_i

    details = dict(
        px=round(px, 5),
        rsi=round(rsi_i, 1),
        adx=round(adx_i, 1),
        pdi=round(pdi_i, 1),
        ndi=round(ndi_i, 1),
        atr=round(at_, 5),
        ef=round(ef_i, 5),
        em=round(em_i, 5),
        es=round(es_i, 5),
        trending=trending,
        bull_str=bull_str,
        bear_str=bear_str,
    )

    held_qty = int(float(pos.get("qty", 0))) if pos else 0

    # ── خروج از موضع فعلی ─────────────────────────────
    if held_qty > 0:
        exit_reason = None
        if bear_str:
            exit_reason = "روند نزولی قوی"
        elif trending and ndi_i > pdi_i and px < ef_i:
            exit_reason = "برتری نزولی ADX + زیر EMA سریع"
        if exit_reason:
            return dict(action="SELL", strategy="exit", reason=exit_reason, details=details)

    # ── ورود به موضع جدید ─────────────────────────────
    if held_qty == 0:
        # استراتژی ۱: Trend Following
        if trending and bull_str and 48 < rsi_i < 68 and pdi_i > ndi_i:
            return dict(
                action="BUY",
                strategy="trend",
                reason=f"روند قوی صعودی | ADX={adx_i:.0f} | RSI={rsi_i:.0f}",
                details=details,
                sl=round(px - rules.get("atr_sl_trend", 1.5) * at_, 5),
                tp=round(px + rules.get("atr_tp_trend", 3.5) * at_, 5),
            )

        # استراتژی ۲: Oversold Bounce
        if rsi_i < 36 and stoch_i < 25 and px < bb_lo_i and px > es_i and not bear_str:
            return dict(
                action="BUY",
                strategy="mean_rev",
                reason=f"اشباع فروش | RSI={rsi_i:.0f} | Stoch={stoch_i:.0f} | زیر BB",
                details=details,
                sl=round(px - rules.get("atr_sl_mr", 1.2) * at_, 5),
                tp=round(min(bb_mid_i, px + rules.get("atr_tp_mr", 2.0) * at_), 5),
            )

        # استراتژی ۳: EMA Pullback
        if bull_weak and trending and abs(px - ef_i) / ef_i < 0.003 and rsi_i < 60 and pdi_i > ndi_i + 5:
            return dict(
                action="BUY",
                strategy="pullback",
                reason=f"برگشت به EMA سریع | ADX={adx_i:.0f} | RSI={rsi_i:.0f}",
                details=details,
                sl=round(px - 1.0 * at_, 5),
                tp=round(px + 2.0 * at_, 5),
            )

    return dict(action="HOLD", strategy="none", reason="شرایط ورود فراهم نیست", details=details)


# ─── سایز پوزیشن ────────────────────────────────────────
def calc_qty(fxe_price: float, decision: dict, rules: dict) -> int:
    sleeve = float(rules.get("sleeve_usd", 5000))
    strategy = decision.get("strategy", "trend")
    at_ = decision["details"]["atr"]
    px = decision["details"]["px"]

    if strategy == "mean_rev":
        invest = sleeve * 0.35
    elif strategy == "pullback":
        invest = sleeve * 0.50
    else:
        vol_ratio = at_ / max(px * 0.001, 0.0001)
        invest = sleeve * min(0.85, 0.07 / max(0.005, vol_ratio))
        invest = min(invest, sleeve * 0.85)

    max_usd = float(rules.get("max_position_usd", 5500))
    invest = min(invest, max_usd)
    return max(1, int(invest / fxe_price))


# ─── تلگرام ──────────────────────────────────────────────
def send_telegram(msg: str) -> None:
    if not BOT_TOKEN or not CHAT_ID:
        log.info("[TG] %s", msg[:200])
        return
    try:
        requests.post(
            f"https://api.telegram.org/bot{BOT_TOKEN}/sendMessage",
            json={"chat_id": CHAT_ID, "text": msg, "parse_mode": "HTML"},
            timeout=15,
        )
    except Exception as e:
        log.error("Telegram: %s", e)


def build_report(decision: dict, fxe_price: float, qty: int, order: dict | None,
                 account: dict, cot_pct: float | None) -> str:
    now_teh = datetime.now(timezone(timedelta(hours=3, minutes=30)))
    action = decision["action"]
    d = decision["details"]

    emoji = {"BUY": "🟢", "SELL": "🔴", "HOLD": "⚪"}.get(action, "⚫")
    strat_names = {"trend": "روندپیروی", "mean_rev": "برگشت‌میانگین",
                   "pullback": "بازگشت EMA", "exit": "خروج", "none": "صبر"}
    strat = strat_names.get(decision["strategy"], decision["strategy"])

    cot_line = ""
    if cot_pct is not None:
        cot_emoji = "🐂" if cot_pct > 5 else ("🐻" if cot_pct < -5 else "〰️")
        cot_line = f"\nCOT تغییر موضع: {cot_pct:+.1f}% {cot_emoji}"

    equity = float(account.get("equity", 0))
    buying_power = float(account.get("buying_power", 0))

    order_line = ""
    if order and action != "HOLD":
        status = order.get("status", "submitted")
        if action == "BUY":
            sl = decision.get("sl", "—")
            tp = decision.get("tp", "—")
            order_line = (
                f"\n\n📋 سفارش ثبت شد:"
                f"\n  نماد: FXE | تعداد: {qty} سهم"
                f"\n  قیمت ورود: ${fxe_price:.2f}"
                f"\n  حد ضرر: ${sl} | هدف: ${tp}"
                f"\n  وضعیت: {status}"
            )
        else:
            order_line = f"\n\n📋 موضع بسته شد | وضعیت: {status}"

    msg = (
        f"{emoji} <b>EUR/USD → FXE گزارش روزانه</b>\n"
        f"{now_teh.strftime('%Y-%m-%d  %H:%M')} (تهران)\n"
        f"{'─' * 32}\n"
        f"\n📊 وضعیت EUR/USD:"
        f"\n  قیمت: {d['px']:.5f}"
        f"\n  RSI: {d['rsi']:.1f} | ADX: {d['adx']:.1f}"
        f"\n  PDI: {d['pdi']:.1f} | NDI: {d['ndi']:.1f}"
        f"\n  روند: {'صعودی قوی 🚀' if d['bull_str'] else ('نزولی 📉' if d['bear_str'] else ('دارای روند' if d['trending'] else 'رنج'))}"
        f"{cot_line}"
        f"\n\n📈 FXE قیمت: ${fxe_price:.2f}"
        f"\n\n🎯 تصمیم: {emoji} <b>{action}</b>"
        f"\n  استراتژی: {strat}"
        f"\n  دلیل: {decision['reason']}"
        f"{order_line}"
        f"\n\n💼 حساب Alpaca:"
        f"\n  ارزش: ${equity:,.0f}"
        f"\n  قدرت خرید: ${buying_power:,.0f}"
        f"\n{'─' * 32}"
        f"\n{'🔧 DRY RUN — سفارش واقعی ثبت نشد' if DRY_RUN else '✅ معامله واقعی'}"
    )
    return msg


# ─── اجرای اصلی ──────────────────────────────────────────
def main() -> None:
    log.info("=== EUR/USD → FXE Bot ===")

    if KILL_SWITCH:
        log.warning("KILL SWITCH فعال — توقف")
        send_telegram("🛑 EUR/USD Bot: Kill Switch فعال است.")
        return

    # ۱. دانلود داده
    log.info("دانلود داده EUR/USD...")
    raw = yf.download("EURUSD=X", period="6mo", interval="1d",
                      auto_adjust=True, progress=False)
    if isinstance(raw.columns, pd.MultiIndex):
        raw.columns = raw.columns.get_level_values(0)
    eurusd_df = raw[["Open", "High", "Low", "Close"]].dropna()

    if len(eurusd_df) < 110:
        log.error("داده کافی نیست")
        return

    # ۲. قیمت FXE
    fxe_raw = yf.download("FXE", period="5d", interval="1d",
                           auto_adjust=True, progress=False)
    if isinstance(fxe_raw.columns, pd.MultiIndex):
        fxe_raw.columns = fxe_raw.columns.get_level_values(0)
    fxe_price = float(fxe_raw.Close.dropna().iloc[-1])
    log.info("FXE: $%.2f", fxe_price)

    # ۳. COT
    cot_pct = fetch_cot_change(lookback_weeks=4)
    if cot_pct is not None:
        log.info("COT تغییر: %+.1f%%", cot_pct)

    # ۴. موضع فعلی
    rules = RULES
    pos = get_position("FXE")
    held_qty = int(float(pos.get("qty", 0))) if pos else 0
    log.info("FXE موضع فعلی: %d سهم", held_qty)

    # ۵. تصمیم
    decision = decide(eurusd_df, pos, rules)
    log.info("تصمیم: %s | %s", decision["action"], decision["reason"])

    # ۶. اجرا
    account = get_account()
    order = None
    qty = 0

    if decision["action"] == "BUY" and held_qty == 0:
        qty = calc_qty(fxe_price, decision, rules)
        log.info("خرید %d سهم FXE", qty)
        order = place_order("FXE", "buy", qty)
        if order:
            log.info("سفارش: %s", order.get("id", ""))

    elif decision["action"] == "SELL" and held_qty > 0:
        qty = held_qty
        log.info("فروش %d سهم FXE", qty)
        order = place_order("FXE", "sell", qty)
        if order:
            log.info("سفارش: %s", order.get("id", ""))

    # ۷. گزارش تلگرام
    msg = build_report(decision, fxe_price, qty, order, account, cot_pct)
    send_telegram(msg)
    log.info("گزارش ارسال شد.")


if __name__ == "__main__":
    main()
