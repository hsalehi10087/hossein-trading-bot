"""بیت‌کوینِ رزروشده‌ی قاعده‌ی هاوینگ: ربات‌های دیگر BTC آن را نه می‌شمارند و نه می‌فروشند."""
import json
import os


def halving_qty(store=None):
    store = store or os.getenv('DATASTORE', 'datastore')
    path = os.path.join(store, 'btc_halving', 'state.json')
    if not os.path.exists(path):
        return 0.0
    with open(path, encoding='utf-8') as f:     # فایل خراب = خطا؛ بهتر از فروش اشتباهی است
        return float(json.load(f).get('qty', 0))


def free_btc(total, store=None):
    return max(0.0, total - halving_qty(store))
