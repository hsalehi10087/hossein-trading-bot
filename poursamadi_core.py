"""هسته‌ی روش پورصمدی: یک کد مشترک برای بک‌تست و اجرای زنده. فقط کندل‌های بسته‌شده را ببیند.

شکست/اسپایک : کندل با بدنه‌ی ≥ ۱ATR که بالاتر از سقف کندل قبل بسته شود.
گپ (تأیید)   : کندل بعدی به سقف کندلِ قبل از شکست برنگردد.
لگ           : هر گپ هم‌جهت یک لگ؛ از سومی به بعد «گپ خستگی» است. با شکستن کف سوئینگ از نو شمرده می‌شود.
SP2L         : سفارش محدود وسط گپ، حد ضرر زیر سایه‌ی کندل شکست.
MicroMap     : در اصلاح بعد از اسپایک، سفارش استاپ بالای کندل اصلاحی، حد ضرر زیر همان کندل؛ با هر کندل جابه‌جا می‌شود.
فقط خرید     : حساب بدون مارجین است.
"""
import numpy as np
import pandas as pd


def atr(d, n=14):
    pc = d.Close.shift()
    tr = pd.concat([d.High - d.Low, (d.High - pc).abs(), (d.Low - pc).abs()], axis=1).max(axis=1)
    return tr.ewm(alpha=1 / n, adjust=False).mean().values


def replay(d, cfg, core, simulate=True):
    """(معاملات، سفارش فعال بعد از آخرین کندل). simulate=False یعنی موضع باز را نادیده بگیر (برای اجرای زنده)."""
    O, H, L, C = (d[k].values for k in ('Open', 'High', 'Low', 'Close'))
    A, hr, day = atr(d, core['atr_period']), d.index.hour.values, d.index.normalize()
    h0, h1 = core['entry_hours_utc']
    R, trades, pos, order, legs, base = cfg['target_r'], [], None, None, 0, -np.inf
    for i in range(30, len(d)):
        if order and (day[i] != day[order['bar']] or hr[i] >= core['cancel_hour_utc']):
            order = None                                     # سفارش پرنشده همان روز لغو می‌شود
        if pos:
            x = min(O[i], pos['stop']) if L[i] <= pos['stop'] else max(O[i], pos['target']) if H[i] >= pos['target'] else None
            if x is not None:
                trades.append({**pos, 'exit_t': d.index[i], 'exit': x})
                pos = None
        elif order:
            lvl, f = order['level'], None
            if order['kind'] == 'limit' and L[i] <= lvl:
                f = min(O[i], lvl)
            if order['kind'] == 'stop' and H[i] >= lvl:
                f = max(O[i], lvl)
            if f is not None:
                st = order['stop']
                chased = order['kind'] == 'stop' and f - lvl > .25 * (lvl - st)
                if f > st and not chased and simulate:
                    p = {'t': d.index[i], 'entry': f, 'stop': st, 'target': f + R * (f - st)}
                    if L[i] <= st:                           # هر دو در یک کندل: بدبینانه، ضرر
                        trades.append({**p, 'exit_t': d.index[i], 'exit': st})
                    else:
                        pos = p
                order = None
            elif i - order['bar'] >= cfg['valid_bars'] or C[i] < order['stop']:
                order = None
        if C[i] < base:
            legs, base = 0, -np.inf
        b = i - 1
        gap = C[b] > H[b - 1] and C[b] - O[b] >= core['spike_body_atr'] * A[b - 1] and L[i] > H[b - 1]
        if gap:
            legs += 1
            base = max(base, L[b])
        if pos or not (h0 <= hr[i] < h1):
            continue
        buf = core['stop_buffer_atr'] * A[i]
        new = None
        if cfg['method'] == 'SP2L' and gap and legs <= core['max_leg']:
            new = ('limit', (H[b - 1] + L[i]) / 2, L[b] - buf)
        if cfg['method'] == 'MicroMap' and 0 < legs <= core['max_leg'] and C[i] > base and L[i] < L[i - 1] and H[i] <= H[i - 1]:
            new = ('stop', H[i], L[i] - buf)
        if new:
            order = {'kind': new[0], 'level': new[1], 'stop': new[2], 'bar': i, 't': d.index[i], 'leg': legs}
    return pd.DataFrame(trades), order


def size(level, stop, risk):
    """حجم: حداکثر ضرر risk_pct سرمایه، و هرگز بیش از خود سرمایه (بدون اهرم)."""
    cap = risk['capital_per_symbol_usd']
    return max(0, min(int(cap * risk['risk_pct'] / (level - stop)), int(cap / level))) if level > stop else 0


def load_bars(symbol, period='730d'):
    import yfinance as yf
    d = yf.download(symbol, period=period, interval='1h', progress=False, auto_adjust=False)
    if isinstance(d.columns, pd.MultiIndex):
        d.columns = d.columns.get_level_values(0)
    d = d[['Open', 'High', 'Low', 'Close']].dropna()
    d.index = d.index.tz_convert('UTC')
    return d
