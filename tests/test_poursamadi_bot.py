import datetime as dt

import pandas as pd
import pytest

import poursamadi_bot as B
import poursamadi_core as K
import poursamadi_weekly_report as W
from engine import conductor as PC

R = B.load_rules()


def bars(tail, start='2026-12-21 08:30'):
    """۴۰ کندل آرام و بعد کندل‌های دلخواه؛ اولین کندل دلخواه ساعت ۱۳:۳۰ UTC روز ۲۳ دسامبر."""
    rows = [(100, 100.1, 99.9, 100)] * 40 + tail
    end = pd.Timestamp('2026-12-23 13:30', tz='UTC') + pd.Timedelta(hours=len(tail) - 1)
    return pd.DataFrame(rows, columns=['Open', 'High', 'Low', 'Close'], index=pd.date_range(end=end, periods=len(rows), freq='1h')).astype(float)


SPIKE = [(100, 101, 100, 101), (101, 101.4, 100.7, 101.3)]           # شکست + کندل تأیید (گپ)
FULL = SPIKE + [(101.3, 101.35, 101.0, 101.1)]
PULL = [(100, 101, 100, 101), (101, 101.4, 100.7, 101.3), (101.3, 101.35, 100.6, 101.1)]


def test_sleeve_owns_symbols():
    p = PC.load()
    assert PC.owner_of(p, 'FXE') == PC.owner_of(p, 'IAU') == 'poursamadi'
    assert p['sleeves']['poursamadi']['capital_usd'] == R['risk']['capital_per_symbol_usd'] * len(R['symbols'])


def test_sp2l_limit_inside_gap():
    _, o = K.replay(bars(SPIKE), R['symbols']['FXE'], R['core'])
    assert o['kind'] == 'limit' and 100.1 < o['level'] < 100.7 and o['stop'] < 100


def test_micromap_stop_above_pullback_bar():
    _, o = K.replay(bars(PULL), R['symbols']['IAU'], R['core'])
    assert o['kind'] == 'stop' and o['level'] == 101.35 and o['stop'] < 100.6


def test_no_gap_no_signal():
    d = bars([(100, 101, 100, 101), (101, 101.2, 99.95, 100.3)])     # کندل تأیید گپ را پر کرد
    assert K.replay(d, R['symbols']['FXE'], R['core'])[1] is None


def test_simulated_win_and_no_lookahead():
    d = bars(PULL + [(101.2, 102, 101.1, 101.9), (101.9, 106, 101.8, 105.5)])
    t, _ = K.replay(d, R['symbols']['IAU'], R['core'])
    assert len(t) == 1 and t.entry[0] == 101.35 and t.exit[0] == pytest.approx(t.target[0])
    a = K.replay(d.iloc[:-2], R['symbols']['IAU'], R['core'])[1]
    b = K.replay(bars(PULL), R['symbols']['IAU'], R['core'])[1]
    assert a['level'] == b['level'] and a['stop'] == b['stop']


def test_plan_and_payload():
    d = bars(PULL)
    now = d.index[-1].to_pydatetime() + dt.timedelta(minutes=63)
    o, _ = B.plan('IAU', d, R, now, 101.1)
    assert o['type'] == 'stop' and o['qty'] * o['level'] <= 2500 and o['qty'] * (o['level'] - o['stop']) <= 25
    p = B.payload(o)
    assert p['order_class'] == 'bracket' and p['stop_price'] == '101.35' and float(p['take_profit']['limit_price']) > 101.35
    assert B.plan('IAU', d, R, now, 101.36)[0]['type'] == 'market'
    assert B.plan('IAU', d, R, now, 103)[0] is None                                       # دنبال قیمت نمی‌رود
    assert B.plan('IAU', d, R, now + dt.timedelta(minutes=50), 101.1)[0] is None          # اجرای دیر


def test_closed_bars_drops_forming_bar():
    d = bars(PULL)
    assert len(B.closed_bars(d, d.index[-1].to_pydatetime() + dt.timedelta(minutes=10))) == len(d) - 1


def order(coid, exit_px, closed):
    leg = {'filled_qty': '10', 'filled_avg_price': str(exit_px), 'filled_at': closed, 'stop_price': '99'}
    if not closed:
        leg.update(filled_qty='0', filled_avg_price=None)
    return {'client_order_id': coid, 'symbol': 'IAU', 'filled_qty': '10', 'filled_avg_price': '100',
            'filled_at': '2026-12-01T15:00:00Z', 'legs': [leg]}


def test_trades_and_weekly_report():
    t = B.to_trades([order('poursamadi-a', 103, '2026-12-23T15:00:00Z'), order('poursamadi-b', 0, None)])
    assert t[0]['pl'] == 30 and t[0]['R'] == 3 and t[1]['closed'] is None and t[1]['open_qty'] == 10
    m = W.build(t, {'IAU': 101, 'FXE': 100}, '2026-12-20', 5000, {'IAU': 'طلا', 'FXE': 'یورو'}, (15, 2, 0))
    assert '+40.00$ = +0.80%' in m and '1 معامله بسته شد' in m and '49 مانده' in m


def test_weekly_flags_dead_bot():
    assert 'اجرا نشده' in W.build([], {'IAU': 1, 'FXE': 1}, '2026', 5000, {'IAU': 'x', 'FXE': 'y'}, (0, 0, 0))
