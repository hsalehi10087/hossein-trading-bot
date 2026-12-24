"""بک‌تست ساده‌ی استراتژی پورصمدی روی داده‌ی تاریخی ساعتی (H1).

محدودیت yfinance: کندل ساعتی فقط برای ~۷۳۰ روز اخیر در دسترس است. این بک‌تست فقط صادق‌انه نشان
می‌دهد این ساده‌سازی (نه کل روش کندل‌به‌کندل M1 دوره) در گذشته چه بازدهی‌ای داشته؛ تصمیم نهایی
باید بعد از چند هفته اجرای واقعی روی حساب آزمایشی گرفته شود (طبق قرارداد مرسوم این مخزن).
"""
import sys

import numpy as np
import pandas as pd
import yfinance as yf

import poursamadi_bot as P


def backtest(signal_symbol: str, trade_symbol: str, round_grid: float, rules: dict):
    sig = P.flat(yf.download(signal_symbol, period='730d', interval='1h', progress=False, auto_adjust=True))
    trade = P.flat(yf.download(trade_symbol, period='730d', interval='1h', progress=False, auto_adjust=True))
    trade_close = trade.Close.reindex(sig.index, method='ffill').bfill()

    equity = 1.0
    pos = None
    trades = []
    legs_taken = 0

    for i in range(rules['trend_lookback'] + rules['pullback_bars'] + 3, len(sig)):
        window = sig.iloc[:i + 1]
        now_utc = window.index[-1].to_pydatetime().replace(tzinfo=None)
        px_sig = float(window.Close.iloc[-1])
        px_trade = float(trade_close.iloc[i])

        if pos is not None:
            if px_trade <= pos['stop']:
                r = (pos['stop'] - pos['entry']) / (pos['entry'] - pos['stop']) if pos['entry'] != pos['stop'] else 0
                equity *= (1 + pos['risk_frac'] * (-1.0))
                trades.append({'r': -1.0, 'win': False})
                pos = None
            elif px_trade >= pos['target']:
                equity *= (1 + pos['risk_frac'] * rules['reward_r_multiple'])
                trades.append({'r': rules['reward_r_multiple'], 'win': True})
                pos = None
                legs_taken = max(0, legs_taken - 1)
            continue

        direction, atr_i = P.detect_spike(window, rules)
        if direction != 'up' or atr_i <= 0 or legs_taken >= rules['exhaustion_leg_count'] - 1:
            continue
        if not P.pullback_trigger(window, 'up', rules):
            continue
        ok, _ = P.context_ok(px_trade, now_utc.replace(tzinfo=__import__('datetime').timezone.utc),
                             atr_i, round_grid, rules)
        if not ok:
            continue

        trigger_low_sig = float(window.Low.iloc[-2])
        risk_per_unit_sig = max(px_sig - trigger_low_sig, 1e-9) + rules['stop_buffer_atr_mult'] * atr_i
        ratio = px_trade / px_sig
        risk_per_unit_trade = risk_per_unit_sig * ratio
        if risk_per_unit_trade <= 0:
            continue
        stop = px_trade - risk_per_unit_trade
        target = px_trade + rules['reward_r_multiple'] * risk_per_unit_trade
        pos = {'entry': px_trade, 'stop': stop, 'target': target, 'risk_frac': rules['risk_pct_per_trade']}
        legs_taken += 1

    wins = sum(1 for t in trades if t['win'])
    n = len(trades)
    return {
        'symbol': trade_symbol, 'n_trades': n, 'win_rate': wins / n if n else 0.0,
        'total_return_pct': (equity - 1) * 100, 'avg_r': float(np.mean([t['r'] for t in trades])) if n else 0.0,
    }


def main():
    rules = P.load_rules()
    for key, cfg in rules['symbols'].items():
        res = backtest(cfg['signal_symbol'], cfg['trade_symbol'], cfg['round_level_grid'], rules)
        print(f"{cfg['trade_symbol']:>5}  trades={res['n_trades']:3d}  win_rate={res['win_rate']*100:5.1f}%  "
             f"avg_R={res['avg_r']:+.2f}  total_return≈{res['total_return_pct']:+.2f}%  "
             f"(ریسک هر معامله {rules['risk_pct_per_trade']*100:.1f}٪ سرمایه)")


if __name__ == '__main__':
    sys.exit(main())
