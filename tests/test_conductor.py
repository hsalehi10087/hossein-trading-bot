import copy

from engine import conductor as PC

R = PC.load()


def mk(equity=86000, cash=57000, positions=None, peak=None, tmp=None):
    pos = positions if positions is not None else [
        {'symbol': 'QQQ', 'qty': '27', 'current_price': '720', 'market_value': '19440'},
        {'symbol': 'KRMN', 'qty': '15', 'current_price': '35', 'market_value': '525'}]
    path = str(tmp / 'state.json')
    if peak:
        open(path, 'w').write('{"peak_equity": %s}' % peak)
    return PC.Conductor(R, {'equity': equity, 'cash': cash}, pos, path)


def test_rules_valid_and_unique_owner():
    assert PC.validate(R) == []
    bad = copy.deepcopy(R)
    bad['sleeves']['qqq_trend']['symbols'].append('GLD')
    assert any('owned by both' in e for e in PC.validate(bad))


def test_owner_of_options():
    assert PC.owner_of(R, 'KRMN261120C00035000') == 'legacy_1h'
    assert PC.owner_of(R, 'QQQ') == 'qqq_trend'
    assert PC.owner_of(R, 'TSLA') == 'copy_trade'                 # سهم بی‌صاحب ← کپی ترید
    assert PC.owner_of(R, 'TSLA261120C00100000') is None          # اختیار معامله‌ی بی‌صاحب


def test_orphans(tmp_path):
    c = mk(positions=[{'symbol': 'TSLA261120C00100000', 'qty': '1', 'current_price': '500', 'market_value': '500'}],
           tmp=tmp_path)
    assert c.orphans() == [('TSLA261120C00100000', 1.0, 500.0)]


def test_single_wildcard_owner():
    bad = copy.deepcopy(R)
    bad['sleeves']['gld_trend']['symbols'].append('*')
    assert any('wildcard' in e for e in PC.validate(bad))


def test_wrong_owner_blocked(tmp_path):
    c = mk(tmp=tmp_path)
    q, ck = c.approve('gld_trend', {'symbol': 'QQQ', 'side': 'buy', 'qty': 1, 'price': 720})
    assert q == 0 and any(x['name'] == 'portfolio:symbol_owner' and not x['passed'] for x in ck)


def test_sleeve_budget_scales_buy(tmp_path):
    c = mk(tmp=tmp_path)   # QQQ sleeve already ~19.4k of 20k (+10% tolerance = 22k)
    q, _ = c.approve('qqq_trend', {'symbol': 'IEF', 'side': 'buy', 'qty': 100, 'price': 95})
    assert 0 < q < 100 and q == (22000 - 19440) // 95


def test_no_margin(tmp_path):
    c = mk(cash=1500, tmp=tmp_path)
    q, _ = c.approve('gld_trend', {'symbol': 'GLD', 'side': 'buy', 'qty': 20, 'price': 380})
    assert q == 1  # (1500 - 1000 reserve) // 380


def test_legacy_sleeve_capped_at_5k(tmp_path):
    c = mk(positions=[{'symbol': 'KRMN261120C00035000', 'qty': '8', 'current_price': '590', 'market_value': '4720'}],
           tmp=tmp_path)
    # سقف ۵۰۰۰ + ۱۰٪ = ۵۵۰۰؛ اختیار KRMN با ۴۷۲۰ دلار فقط ۷۸۰ دلار جا می‌گذارد
    # NVDA از legacy_1h حذف شد (به tech_ema9 منتقل شد)؛ DELL جایگزین تست است
    assert c.approve('legacy_1h', {'symbol': 'DELL', 'side': 'buy', 'qty': 10, 'price': 78})[0] == 10
    assert c.approve('legacy_1h', {'symbol': 'TSLA', 'side': 'buy', 'qty': 1, 'price': 100})[0] == 0   # صاحب ندارد
    assert c.approve('legacy_1h', {'symbol': 'KRMN261120C00035000', 'side': 'sell', 'qty': 8, 'price': 590})[0] == 8


def test_legacy_buys_off_when_disabled(tmp_path):
    r = copy.deepcopy(R)
    r['sleeves']['legacy_1h']['buys_allowed'] = False
    c = PC.Conductor(r, {'equity': 86000, 'cash': 57000}, [], str(tmp_path / 's.json'))
    assert c.approve('legacy_1h', {'symbol': 'NVDA', 'side': 'buy', 'qty': 1, 'price': 200})[0] == 0


def test_no_short(tmp_path):
    c = mk(tmp=tmp_path)
    assert c.approve('qqq_trend', {'symbol': 'QQQ', 'side': 'sell', 'qty': 30, 'price': 720})[0] == 0


def test_brake_halves_budget(tmp_path):
    c = mk(equity=70000, peak=86000, positions=[], tmp=tmp_path)   # −18.6%
    assert c.brake
    q, _ = c.approve('gld_trend', {'symbol': 'GLD', 'side': 'buy', 'qty': 30, 'price': 380})
    assert q == int(10000 * 0.5 * 1.1 // 380)


def test_sequential_orders_share_cash(tmp_path):
    c = mk(cash=10000, positions=[], tmp=tmp_path)
    q1, _ = c.approve('gld_trend', {'symbol': 'GLD', 'side': 'buy', 'qty': 20, 'price': 380})
    q2, _ = c.approve('qqq_trend', {'symbol': 'QQQ', 'side': 'buy', 'qty': 27, 'price': 720})
    assert q1 == 20 and q2 == (10000 - 1000 - 20 * 380) // 720


def _with_short_sleeve(capital=10000, margin_factor=1.5):
    r = copy.deepcopy(R)
    r['sleeves']['short_test'] = {'capital_usd': capital, 'symbols': ['NFLX'], 'buys_allowed': True,
                                  'short_allowed': True, 'short_margin_factor': margin_factor}
    return r


def test_short_open_within_budget(tmp_path):
    r = _with_short_sleeve()
    c = PC.Conductor(r, {'equity': 100000, 'cash': 90000}, [], str(tmp_path / 's.json'))
    # سقف شورت = 10000/1.5 ≈ 6666؛ قیمت ۱۰۰ × ۵۰ = ۵۰۰۰ باید کامل تأیید شود
    q, ck = c.approve('short_test', {'symbol': 'NFLX', 'side': 'sell', 'qty': 50, 'price': 100})
    assert q == 50
    assert c.pos['NFLX']['qty'] == -50
    assert all(x['passed'] for x in ck if x['name'] == 'portfolio:short_allowed')


def test_short_capped_by_margin_budget(tmp_path):
    r = _with_short_sleeve()
    c = PC.Conductor(r, {'equity': 100000, 'cash': 90000}, [], str(tmp_path / 's.json'))
    # سقف شورت ≈ ۶۶۶۶؛ سفارش ۱۰۰ × ۱۰۰ = ۱۰۰۰۰ باید به سقف کوچک شود
    q, _ = c.approve('short_test', {'symbol': 'NFLX', 'side': 'sell', 'qty': 100, 'price': 100})
    assert 0 < q < 100
    assert q == int(10000 / 1.5 // 100)


def test_short_without_permission_blocked(tmp_path):
    r = _with_short_sleeve()
    r['sleeves']['short_test']['short_allowed'] = False
    c = PC.Conductor(r, {'equity': 100000, 'cash': 90000}, [], str(tmp_path / 's.json'))
    q, ck = c.approve('short_test', {'symbol': 'NFLX', 'side': 'sell', 'qty': 10, 'price': 100})
    assert q == 0
    assert any(x['name'] == 'portfolio:no_short' and not x['passed'] for x in ck)


def test_short_cover_ignores_buy_budget(tmp_path):
    r = _with_short_sleeve(capital=1000)   # بودجه‌ی خرید معمولی خیلی کم، ولی پوشش نباید به آن محدود شود
    c = PC.Conductor(r, {'equity': 100000, 'cash': 500},
                     [{'symbol': 'NFLX', 'qty': '-50', 'current_price': '100', 'market_value': '-5000'}],
                     str(tmp_path / 's.json'))
    q, ck = c.approve('short_test', {'symbol': 'NFLX', 'side': 'buy', 'qty': 50, 'price': 90})
    assert q == 50
    assert c.pos['NFLX']['qty'] == 0
    assert any(x['name'] == 'portfolio:cover_only' and x['passed'] for x in ck)


def test_short_cover_capped_at_held(tmp_path):
    r = _with_short_sleeve()
    c = PC.Conductor(r, {'equity': 100000, 'cash': 90000},
                     [{'symbol': 'NFLX', 'qty': '-50', 'current_price': '100', 'market_value': '-5000'}],
                     str(tmp_path / 's.json'))
    q, _ = c.approve('short_test', {'symbol': 'NFLX', 'side': 'buy', 'qty': 999, 'price': 90})
    assert q == 50   # فقط تا سقف پوشش بدهی، نه خرید تازه‌ی روی آن


def test_symbol_cap_and_blocks(tmp_path):
    big = copy.deepcopy(R); big['sleeves']['copy_trade']['capital_usd'] = 60000
    c = PC.Conductor(big, {'equity': 100000, 'cash': 90000},
                     [{'symbol': 'COST', 'qty': '100', 'current_price': '290', 'market_value': '29000'}],
                     str(tmp_path / 's1.json'))
    q, _ = c.approve('copy_trade', {'symbol': 'COST', 'side': 'buy', 'qty': 20, 'price': 290})
    assert q == 3                                                   # فقط تا سقف ۳۰٪ حساب
    r = copy.deepcopy(R); r['account']['blocked_symbols'] = ['TSLA']
    c2 = PC.Conductor(r, {'equity': 100000, 'cash': 90000}, [], str(tmp_path / 's2.json'))
    assert c2.approve('copy_trade', {'symbol': 'TSLA', 'side': 'buy', 'qty': 1, 'price': 400})[0] == 0
    assert c2.approve('legacy_1h', {'symbol': 'KRMN261120C00035000', 'side': 'buy', 'qty': 1, 'price': 300})[0] == 0
