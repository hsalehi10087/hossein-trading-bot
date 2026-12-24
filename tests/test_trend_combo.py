import pandas as pd
import pytest

import trend_combo_bot as T


def test_rules_load():
    r = T.load_rules()
    assert r['btc']['sma_days'] == 100 and r['tqqq']['sma_days'] == 200


def test_band_signal_enters_and_holds_inside_band():
    up = pd.Series([100.0] * 10 + [110.0])          # بالای SMA×1.02 → ورود
    assert T.band_signal(up, 10, 0.02)[0] == 1
    # بعد از ورود، قیمتی بین دو باند → حالت قبلی (داخل) حفظ می‌شود
    s = pd.Series([100.0] * 10 + [110.0, 101.5])
    assert T.band_signal(s, 10, 0.02)[0] == 1


def test_band_signal_exits_below_band():
    s = pd.Series([100.0] * 10 + [110.0, 90.0])
    assert T.band_signal(s, 10, 0.02)[0] == 0


def test_band_signal_needs_data():
    with pytest.raises(ValueError):
        T.band_signal(pd.Series([1.0] * 5), 10, 0.02)


def test_sma_signal():
    assert T.sma_signal(pd.Series([1.0] * 199 + [2.0]), 200)[0] == 1
    assert T.sma_signal(pd.Series([2.0] * 199 + [1.0]), 200)[0] == 0


def test_leg_action():
    assert T.leg_action(1, 0, 2500, 100, 50)[0] == 'buy'
    assert T.leg_action(1, 25, 0, 100, 50) == (None, 0.0)       # already in
    assert T.leg_action(0, 25, 0, 100, 50) == ('sell', 25)      # sells only own qty
    assert T.leg_action(0, 0, 2500, 100, 50) == (None, 0.0)     # already out
