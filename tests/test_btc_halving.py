import datetime as dt

import btc_halving_bot as B
from engine.reserved import free_btc

R = {'halving_date': '2028-04-13', 'days_before': 500, 'days_after': 500, 'capital_usd': 3000}


def test_dates_and_phases():
    buy, halving, sell = B.plan(R)
    assert (halving - buy).days == 500 and (sell - halving).days == 500
    day = dt.timedelta(days=1)
    assert B.phase(buy - day, buy, sell) == 'wait'
    assert B.phase(buy, buy, sell) == 'hold'
    assert B.phase(sell, buy, sell) == 'done'


def test_message_pnl():
    m = B.message(R, dt.date(2026, 12, 14), 55000, 50000)
    assert '+10.0' in m and '+300$' in m


def test_buys_once_then_holds(monkeypatch):
    sent = []
    held = iter([0.001, 0.051])
    monkeypatch.setattr(B, 'find_order', lambda coid: None)
    monkeypatch.setattr(B, 'buy_blocker', lambda r: None)
    monkeypatch.setattr(B, 'btc_held', lambda: next(held))
    monkeypatch.setattr(B, 'submit', lambda coid, side, qty: sent.append((coid, side)) or
                        {'status': 'filled', 'filled_avg_price': '50000', 'filled_at': '2026-12-14T03:00:00Z'})
    state, _ = B.trade(R, dt.date(2026, 12, 14), 50000, {})
    assert state['qty'] == 0.05 and sent == [('btc-halving-2028-buy', 'buy')]
    assert B.trade(R, dt.date(2026, 12, 15), 50000, state) == (state, None)


def test_other_bots_do_not_see_reserved_btc(tmp_path):
    assert free_btc(0.05, str(tmp_path)) == 0.05
    (tmp_path / 'btc_halving').mkdir()
    (tmp_path / 'btc_halving' / 'state.json').write_text('{"qty": 0.05}')
    assert free_btc(0.05, str(tmp_path)) == 0.0
    assert abs(free_btc(0.08, str(tmp_path)) - 0.03) < 1e-9
