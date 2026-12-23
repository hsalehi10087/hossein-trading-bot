import datetime as dt
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import option_bot as O  # noqa: E402

R = O.load_rules()
T = dt.date(2026, 11, 24)


def up(n=260, step=0.3):
    return [100 + i * step for i in range(n)]


def test_parse_occ():
    o = O.parse_occ('AAPL261218C00255000')
    assert o['root'] == 'AAPL' and o['type'] == 'C' and o['strike'] == 255.0 and o['expiry'] == dt.date(2026, 12, 18)
    assert O.parse_occ('garbage') is None


def test_pick_strategy_trend_and_short_history():
    assert O.pick_strategy([100] * 50)[0] is None
    s, why = O.pick_strategy(up() + [up()[-1] - 2, up()[-1] - 4])    # صعودی + اصلاح
    assert s in ('bull_put_credit', 'bull_call_debit') and 'RSI' in why
    down = [200 - i * 0.3 for i in range(260)]
    assert O.pick_strategy(down + [down[-1] + 1, down[-1] + 2])[0] in ('bear_call_credit', None)


def snap(bp, ap, d):
    return {'latestQuote': {'bp': bp, 'ap': ap}, 'greeks': {'delta': d}}


def test_bull_put_credit_spread_math():
    exp = T + dt.timedelta(days=36)
    ds = exp.strftime('%y%m%d')
    chain = {f'XYZ{ds}P00095000': snap(1.9, 2.0, -0.27), f'XYZ{ds}P00092000': snap(0.8, 0.9, -0.15),
             f'XYZ{ds}P00090000': snap(0.4, 0.5, -0.09)}
    sp = O.build_spread('bull_put_credit', chain, T, R)
    assert sp and sp['sell_a'] and sp['leg_a'].endswith('P00095000')
    assert abs(sp['entry_net'] - (1.95 - 0.85)) < 1e-6 and abs(sp['max_loss'] - (3 - 1.1)) < 1e-6
    assert O.qty_for(sp, R) == int(R['risk_per_trade_usd'] // (sp['max_loss'] * 100))


def test_illiquid_rejected():
    exp = T + dt.timedelta(days=36)
    ds = exp.strftime('%y%m%d')
    chain = {f'XYZ{ds}P00095000': snap(0.5, 2.0, -0.27), f'XYZ{ds}P00092000': snap(0.8, 0.9, -0.15)}
    assert O.build_spread('bull_put_credit', chain, T, R) is None


def test_exits_credit_and_debit():
    c = {'sell_a': True, 'entry_net': 1.0, 'expiry': str(T + dt.timedelta(days=30))}
    assert O.exit_reason(c, 0.5, T, R).startswith('سود')
    assert O.exit_reason(c, 2.0, T, R).startswith('حد ضرر')
    assert O.exit_reason(c, 0.8, T, R) is None
    d = {'sell_a': False, 'entry_net': 2.0, 'expiry': str(T + dt.timedelta(days=30))}
    assert O.exit_reason(d, 3.3, T, R).startswith('سود') and O.exit_reason(d, 0.9, T, R).startswith('حد ضرر')
    near = {**d, 'expiry': str(T + dt.timedelta(days=5))}
    assert 'سررسید' in O.exit_reason(near, 2.0, T, R)
    assert O.pnl_per_share(c, 0.5) == 0.5 and O.pnl_per_share(d, 3.0) == 1.0


def test_pop_breakeven_and_narrow_debit():
    exp = T + dt.timedelta(days=36)
    ds = exp.strftime('%y%m%d')
    chain = {f'XYZ{ds}P00095000': snap(1.9, 2.0, -0.27), f'XYZ{ds}P00092000': snap(0.8, 0.9, -0.15)}
    sp = O.build_spread('bull_put_credit', chain, T, R)
    assert sp and abs(sp['be'] - (95 - 1.1)) < 1e-6 and 0 < sp['pop'] < 100 and sp['score'] is not None
    # بدهکار گران: دورترین پا گران است، باید باریک‌تر شود تا در سقف ریسک جا شود
    c = {f'XYZ{ds}C00100000': snap(9.9, 10.1, 0.60), f'XYZ{ds}C00105000': snap(6.9, 7.1, 0.30),
         f'XYZ{ds}C00130000': snap(0.9, 1.1, 0.05), f'XYZ{ds}C00112000': snap(4.9, 5.1, 0.45)}
    d = O.build_spread('bull_call_debit', c, T, R)
    assert d is None or d['max_loss'] * 100 <= R['risk_per_trade_usd']


def test_scorecard_empty():
    st = {'closed': [], 'started': str(T)}
    O.spy_since = lambda s: None
    s = O.scorecard(st, R, [], T)
    assert s['n'] == 0 and s['win'] is None and s['pnl'] == 0


# ---------------------------------------------------------------- سفارش‌ها (حساب Paper)
def pos(sell_a=True, **kw):
    base = {'underlying': 'XYZ', 'strategy': 'bull_put_credit' if sell_a else 'bull_call_debit', 'sell_a': sell_a,
            'leg_a': 'XYZ261231P00095000', 'leg_b': 'XYZ261231P00094000', 'qty': 1, 'entry_net': 0.30, 'width': 1.0,
            'max_loss': 0.70, 'max_gain': 0.30, 'mode': 'alpaca', 'status': 'pending', 'date_in': str(T),
            'expiry': '2026-12-31', 'order_in': 'o1'}
    return {**base, **kw}


def test_rules_are_medium_risk_5000():
    assert R['stage'] == 'paper_orders' and R['capital_usd'] == 5000
    assert R['risk_per_trade_usd'] / R['capital_usd'] == 0.02 and R['max_total_risk_usd'] / R['capital_usd'] <= 0.2
    assert R['max_positions'] * R['risk_per_trade_usd'] >= R['max_total_risk_usd'] or R['max_positions'] == 5


def test_limit_price_signs_and_rounding():
    c = pos(True)
    assert O.limit_price(c, True, 0.304) == -0.30          # باز کردن اعتباری: دریافت (منفی)، کمتر دریافت
    assert O.limit_price(c, False, 0.151) == 0.16          # بستن اعتباری: پرداخت (مثبت)، بیشتر پرداخت
    d = pos(False)
    assert O.limit_price(d, True, 2.101) == 2.11           # باز کردن بدهکار: پرداخت
    assert O.limit_price(d, False, 3.404) == -3.40         # بستن بدهکار: دریافت


def test_order_payload_legs():
    o = O.order_payload(pos(True, qty=2), True, 0.30, 'cid')
    assert o['order_class'] == 'mleg' and o['qty'] == '2' and o['time_in_force'] == 'day' and o['limit_price'] == '-0.30'
    assert [(l['side'], l['position_intent']) for l in o['legs']] == [('sell', 'sell_to_open'), ('buy', 'buy_to_open')]
    c = O.order_payload(pos(True), False, 0.15, 'cid2')
    assert [(l['side'], l['position_intent']) for l in c['legs']] == [('buy', 'buy_to_close'), ('sell', 'sell_to_close')]
    d = O.order_payload(pos(False), True, 2.0, 'cid3')
    assert [l['side'] for l in d['legs']] == ['buy', 'sell'] and d['limit_price'] == '2.00'


def test_width_fits_per_trade_risk():
    exp = T + dt.timedelta(days=36)
    ds = exp.strftime('%y%m%d')
    chain = {f'XYZ{ds}P00095000': snap(1.9, 2.0, -0.27), f'XYZ{ds}P00094000': snap(1.4, 1.5, -0.20),
             f'XYZ{ds}P00092000': snap(0.8, 0.9, -0.15), f'XYZ{ds}P00090000': snap(0.4, 0.5, -0.09)}
    sp = O.build_spread('bull_put_credit', chain, T, R)
    assert sp and sp['width'] == 1.0 and O.qty_for(sp, R) >= 1          # ۳٪ قیمت = ۲٫۸۵ بود، با سقف ریسک ۱ دلار می‌شود


def test_total_risk_counts_only_real():
    assert O.total_risk([pos(qty=2, max_loss=0.7), {'max_loss': 5, 'qty': 3}]) == 140


class FakeBroker:
    def __init__(self, orders):
        self.orders = orders

    def order(self, oid):
        return self.orders.get(oid)


def test_reconcile_entry_fill_reject_and_exit():
    filled = {'status': 'filled', 'filled_qty': '1', 'legs': [
        {'symbol': 'XYZ261231P00095000', 'filled_avg_price': '1.10'}, {'symbol': 'XYZ261231P00094000', 'filled_avg_price': '0.75'}]}
    st = {'open': [pos(True, order_in='a'), pos(True, underlying='BAD', order_in='b'), pos(True, underlying='NEW', order_in='c'),
                   pos(True, underlying='OUT', status='closing', order_out='d', exit_reason='سود ۵۰٪ حداکثر', last_val=0.1)],
          'closed': []}
    out = {'d': {'status': 'filled', 'filled_qty': '1', 'legs': [
        {'symbol': 'XYZ261231P00095000', 'filled_avg_price': '0.50'}, {'symbol': 'XYZ261231P00094000', 'filled_avg_price': '0.25'}]}}
    notes = O.reconcile(st, T, FakeBroker({'a': filled, 'b': {'status': 'canceled', 'filled_qty': '0'},
                                           'c': {'status': 'new', 'filled_qty': '0'}, **out}))
    names = {p['underlying']: p for p in st['open']}
    assert names['XYZ']['status'] == 'open' and abs(names['XYZ']['entry_net'] - 0.35) < 1e-9
    assert abs(names['XYZ']['max_loss'] - 0.65) < 1e-9 and 'BAD' not in names and names['NEW']['status'] == 'pending'
    assert st['failed'][0]['underlying'] == 'BAD' and notes
    done = st['closed'][0]                                  # خروج: اعتبار ۰٫۳۰ و هزینه‌ی بستن ۰٫۲۵ ← سود ۵ دلار
    assert done['underlying'] == 'OUT' and done['pnl_usd'] == 5.0 and done['reason'].startswith('سود')


def test_reconcile_unreachable_keeps_position():
    st = {'open': [pos(True)], 'closed': []}
    O.reconcile(st, T, FakeBroker({}))
    assert st['open'][0]['status'] == 'pending'


def test_paper_only():
    import pytest
    with pytest.raises(RuntimeError):
        O.Paper('k', 's', 'https://api.alpaca.markets/v2')
