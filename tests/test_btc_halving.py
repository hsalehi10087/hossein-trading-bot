import datetime as dt

import btc_halving_bot as B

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
