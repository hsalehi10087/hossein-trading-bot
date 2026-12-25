import datetime as dt
import os

import numpy as np
import pandas as pd

import khakestar_bot as B
import khakestar_core as K

R = B.load_rules()
CFG, SYM = R['core'], R['symbols']['EURUSD']


def walk(days=500, seed=4):
    ix = pd.date_range('2024-01-01', periods=days * 24, freq='1h')
    ix = ix[ix.dayofweek < 5]
    rng = np.random.default_rng(seed)
    c = 1.1 + np.cumsum(rng.normal(0, .0011, len(ix)))
    o = np.r_[c[0], c[:-1]]
    w = np.abs(rng.normal(0, .0005, (2, len(ix))))
    return pd.DataFrame({'o': o, 'h': np.maximum(o, c) + w[0], 'l': np.minimum(o, c) - w[1], 'c': c}, index=ix)


def test_no_lookahead():
    """اجرای روزبه‌روز باید همان ورودها را بدهد که اجرای کامل می‌دهد."""
    b = walk()
    end = b.index[-1] + pd.Timedelta('1h')
    full = {t['id']: t for t in K.run(b, SYM, CFG, end) if t.get('opened') is not None}
    assert len(full) > 10
    for cut in pd.date_range(b.index[len(b) // 2], end, periods=8).normalize():
        part = [t for t in K.run(b, SYM, CFG, cut) if t.get('opened') is not None]
        assert {t['id'] for t in part} == {i for i, t in full.items() if t['opened'] < cut}
        for t in part:
            assert all(t[k] == full[t['id']][k] for k in ('opened', 'entry', 'stop', 'tp1', 'tp2'))
            if t['status'] == 'closed':
                assert t['R'] == full[t['id']]['R']


def test_levels_make_sense():
    for t in K.run(walk(), SYM, CFG, pd.Timestamp('2030-01-01')):
        assert t['side'] * (t['entry'] - t['stop']) > 0
        assert t['side'] * (t['tp1'] - t['entry']) > 0 and t['side'] * (t['tp2'] - t['tp1']) > 0


def bars(rows):
    return pd.DataFrame(rows, columns=list('ohlc'), index=pd.date_range('2026-01-05', periods=len(rows), freq='1h'))


def test_exits():
    tp = [103, 106]
    assert K.simulate(bars([(100, 100, 100, 100), (100, 104, 98, 101)]), 1, 0, 100, 99, tp, 0, 28)['R'] == -1      # هر دو در یک کندل = ضرر
    assert K.simulate(bars([(100, 107, 99.5, 100), (100, 100, 100, 100)]), 1, 0, 100, 99, tp, 0, 28)['closed'] is None  # هدف در کندل ورود نه
    r = K.simulate(bars([(100, 100, 100, 100), (100, 104, 100, 103), (103, 103, 98, 98)]), 1, 0, 100, 99, tp, 0, 28)
    assert r['R'] == 1.0 and 'هدف اول' in r['why']
    assert K.simulate(bars([(100, 100, 100, 100), (100, 100, 93, 93)]), -1, 0, 100, 101, [97, 94], 0, 28)['R'] == 4.5
    assert K.simulate(bars([(100, 100, 100, 100), (97, 97, 96, 96)]), 1, 0, 100, 99, tp, 0, 28)['R'] == -3          # گپ


def test_ledger_reports_once_and_freezes():
    b, led, seen = walk(), {}, []
    for cut in pd.date_range('2025-01-01', '2025-05-10', freq='1D'):
        for kind, _, t in B.sync(led, K.run(b, SYM, CFG, cut, pd.Timestamp('2025-01-01')), 'EURUSD'):
            seen.append((kind, t['id']))
            assert B.describe(kind, 'EURUSD', t, R)
    assert len(seen) == len(set(seen)) and {'in', 'out'} <= {k for k, _ in seen}
    assert {i for k, i in seen if k == 'out'} <= {i for k, i in seen if k == 'in'}
    assert 'از شروع' in B.weekly(led, R, dt.date(2025, 5, 10))


def test_jalali():
    assert B.jalali(dt.date(2026, 12, 25)) == '1405/10/04'
    assert B.jalali(dt.date(2026, 3, 21)) == '1405/01/01'
    assert B.jalali(dt.date(2025, 3, 20)) == '1403/12/30'


def test_never_talks_to_broker():
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    for f in ('khakestar_bot.py', 'khakestar_core.py', '.github/workflows/khakestar_bot.yml'):
        src = open(os.path.join(root, f), encoding='utf-8').read()
        assert 'ALPACA_' not in src and 'engine.broker' not in src
