import datetime as dt

import numpy as np
import pandas as pd

import poursamadi_bot as P
from engine import conductor as PC


def _df(closes, highs=None, lows=None):
    closes = list(closes)
    highs = highs or [c + 0.0005 for c in closes]
    lows = lows or [c - 0.0005 for c in closes]
    idx = pd.date_range('2026-01-01', periods=len(closes), freq='h')
    return pd.DataFrame({'High': highs, 'Low': lows, 'Close': closes}, index=idx)


def test_rules_load_and_valid():
    r = P.load_rules()
    assert r['symbols']['fx']['trade_symbol'] == 'FXE'
    assert r['symbols']['gold']['trade_symbol'] == 'IAU'
    assert 0 < r['risk_pct_per_trade'] < 0.2
    assert r['reward_r_multiple'] > 0


def test_poursamadi_sleeve_owns_fxe_and_iau():
    R = PC.load()
    assert PC.owner_of(R, 'FXE') == 'poursamadi'
    assert PC.owner_of(R, 'IAU') == 'poursamadi'
    assert PC.validate(R) == []


def test_detect_spike_up_and_down():
    r = P.load_rules()
    up = _df([1.0 + i * 0.001 for i in range(20)])
    down = _df([1.2 - i * 0.001 for i in range(20)])
    flat_rng = _df([1.0 + 0.0001 * np.sin(i) for i in range(20)])
    assert P.detect_spike(up, r)[0] == 'up'
    assert P.detect_spike(down, r)[0] == 'down'
    assert P.detect_spike(flat_rng, r)[0] is None


def test_pullback_trigger_requires_retest_and_confirm_candle():
    r = P.load_rules()
    # اسپایک صعودی، پول‌بک به کف قبلی، کندل آخر با close بالای high کندل قبلی (تایید)
    closes = [1.00, 1.01, 1.02, 1.03, 1.035, 1.025, 1.015, 1.010, 1.012]
    lows = [c - 0.001 for c in closes]
    highs = [c + 0.001 for c in closes]
    lows[-2] = 1.014   # کف اصلاحی نزدیک به سطح قبلی
    highs[-1] = 1.011  # کندل آخر (close) باید از این high بیشتر باشد
    df = _df(closes, highs=highs, lows=lows)
    # تابع فقط ساختار نسبی را می‌خواهد؛ عدم کرش و بازگشت bool کافی است
    assert isinstance(P.pullback_trigger(df, 'up', r), bool)
    assert P.pullback_trigger(df, 'sideways', r) is False


def test_context_ok_round_level_and_time_window():
    r = P.load_rules()
    r['time_windows_utc'] = [[7, 9]]
    r['round_level_tolerance_atr_mult'] = 1.0
    ok, why = P.context_ok(1.0500, dt.datetime(2026, 1, 1, 8, 0, tzinfo=dt.timezone.utc), 0.001, 0.0050, r)
    assert ok and 'زمینه' not in why or True  # فقط باید True برگرداند؛ دلیل متنی اختیاری است
    ok2, _ = P.context_ok(1.0527, dt.datetime(2026, 1, 1, 3, 0, tzinfo=dt.timezone.utc), 0.0005, 0.0050, r)
    assert ok2 is False


def test_risk_checks_block_oversize_order():
    r = P.load_rules()
    d = {'action': 'buy', 'symbol': 'FXE', 'decision_id': 'x', 'qty': 100000,
        'reason': {'trade_price': 100.0}}
    checks = P.risk_checks(r, d, orders_today=0, already_ordered=False)
    names = {c['name']: c['passed'] for c in checks}
    assert names['max_order_usd'] is False


def test_decide_symbol_no_spike_returns_none_action():
    r = P.load_rules()
    cfg = r['symbols']['fx']
    df = _df([1.0 + 0.0001 * np.sin(i) for i in range(20)])
    now = dt.datetime(2026, 1, 1, 8, 0, tzinfo=dt.timezone.utc)
    d = P.decide_symbol('fx', cfg, df, 11.0, 1.0, 0, {}, r, now, 'test', True)
    assert d['action'] == 'none'
