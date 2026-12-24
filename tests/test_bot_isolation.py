import importlib.util
import json
import os
import sys
import types

import yaml

from engine import reserved

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def test_other_bots_btc_is_reserved(tmp_path):
    for d, s in (('btc_halving', {'qty': 0.06}), ('trend_combo', {'legs': {'btc': {'qty': 0.05}}})):
        (tmp_path / d).mkdir()
        (tmp_path / d / 'state.json').write_text(json.dumps(s))
    assert abs(reserved.free_btc(0.2, str(tmp_path)) - 0.09) < 1e-9
    assert reserved.free_btc(0.1, str(tmp_path)) == 0


def test_disabled_btc_bots_have_no_schedule():
    for f in ('btc_momentum', 'btc_ema_spread_bot'):
        w = yaml.safe_load(open(os.path.join(ROOT, '.github', 'workflows', f + '.yml'), encoding='utf-8'))
        assert 'schedule' not in w[True]          # yaml کلید on را True می‌خواند


def test_tech_ema9_never_sells_foreign_shares(tmp_path, monkeypatch):
    if importlib.util.find_spec('yfinance') is None:      # همه‌ی workflowها yfinance نصب نمی‌کنند
        monkeypatch.setitem(sys.modules, 'yfinance', types.ModuleType('yfinance'))
    import tech_ema9_bot as T
    sent = []
    state = {'NVDA': {'in_position': True, 'qty': 2, 'entry_price': 100}}
    monkeypatch.setattr(T, 'DRY', False)
    monkeypatch.setattr(T, 'STORE', str(tmp_path))
    monkeypatch.setattr(T, 'load_rules', lambda: {'symbols': ['NVDA', 'MU'], 'ema_n': 9, 'per_symbol_usd': 500})
    monkeypatch.setattr(T, 'daily_bars', lambda s: {x: {'closes': [100.0] * 20 + [90.0, 80.0]} for x in s})
    monkeypatch.setattr(T, 'load_state', lambda: state)
    monkeypatch.setattr(T, 'save_state', lambda s: None)
    monkeypatch.setattr(T, 'tg', lambda m: None)
    monkeypatch.setattr(T, 'alpaca_get', lambda p: [{'symbol': 'NVDA', 'qty': '10'}, {'symbol': 'MU', 'qty': '5'}])
    monkeypatch.setattr(T, 'alpaca_order', lambda sym, side, qty, coid: sent.append((sym, side, qty)) or type('R', (), {'status_code': 200, 'text': ''})())
    T.main()
    assert sent == [('NVDA', 'sell', 2)]


def test_tech_ema9_symbols_match_its_sleeve():
    from engine import conductor as PC
    r = yaml.safe_load(open(os.path.join(ROOT, 'rules', 'tech_ema9_bot.yaml'), encoding='utf-8'))
    assert set(r['symbols']) == set(PC.load()['sleeves']['tech_ema9']['symbols'])
