import datetime as dt
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import option_bot as O  # noqa: E402
import option_weekly as W  # noqa: E402

R = O.load_rules()
T = dt.date(2026, 12, 25)


def p(**kw):
    base = {'underlying': 'XYZ', 'strategy': 'bull_put_credit', 'sell_a': True, 'leg_a': 'XYZ270115P00095000',
            'leg_b': 'XYZ270115P00094000', 'qty': 1, 'entry_net': 0.30, 'width': 1.0, 'max_loss': 0.70, 'max_gain': 0.30,
            'mode': 'alpaca', 'status': 'open', 'date_in': '2026-12-24', 'expiry': '2027-01-15'}
    return {**base, **kw}


def test_report_only_counts_real_trades_and_flags_thin_data():
    st = {'started': '2026-11-01', 'orders_started': '2026-12-23',
          'open': [p(), p(underlying='OLD', mode=None, status=None)],
          'closed': [{**p(), 'date_out': '2026-12-24', 'pnl_usd': 12.0, 'reason': 'سود ۵۰٪ حداکثر'},
                     {**p(underlying='SIM', mode='sim'), 'date_out': '2026-12-24', 'pnl_usd': 999.0, 'reason': 'x'}]}
    q = {'XYZ270115P00095000': {'bp': 0.40, 'ap': 0.44}, 'XYZ270115P00094000': {'bp': 0.10, 'ap': 0.14}}
    t = W.week_report(st, R, q, T, spy=1.2)
    assert 'XYZ' in t and 'OLD' not in t and '۹۹۹' not in t and '+۱۲$' in t
    assert 'داده‌ی کافی' in t and 'SPY' in t
