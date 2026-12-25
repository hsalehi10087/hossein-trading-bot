"""هسته‌ی روش خاکستر (تیرکس): از کندل خام → فهرست سفارش‌ها و معامله‌های مجازی. بدون شبکه و بدون حالت.

ایندکس کندل‌ها باید «ساعت بروکر» باشد: شروع روز معاملاتی (۱۷:۰۰ نیویورک) = ۰۰:۰۰. قیمت‌ها BID هستند.
"""
import numpy as np
import pandas as pd

SETUPS = {'A': 'برگشت به پیوت', 'B': 'برگشت به کندل شکست', 'N': 'اولین برگشت به سطح'}
DAY = pd.Timedelta('1D')


def broker_time(ix):
    """هر ایندکس دارای منطقه‌ی زمانی → ساعت بروکر (نیویورک + ۷ ساعت)."""
    return ix.tz_convert('America/New_York').tz_localize(None) + pd.Timedelta(hours=7)


def resample(b, rule):
    return b.resample(rule, label='left', closed='left').agg({'o': 'first', 'h': 'max', 'l': 'min', 'c': 'last'}).dropna()


def atr(d, n):
    pc = d.c.shift()
    return np.maximum(d.h - d.l, np.maximum((d.h - pc).abs(), (d.l - pc).abs())).rolling(n).mean()


def frames(b, cfg, now):
    """کندل‌های روزانه‌ی کاملاً بسته‌شده + ATR یک‌ساعته‌ی معلوم در لحظه‌ی بسته‌شدن هر روز."""
    d = resample(b, '1D')
    d['A'] = atr(d, cfg['atr_day'])
    d['end'] = np.append(d.index[1:].values, np.datetime64(d.index[-1] + DAY))
    h = resample(b, '1h')
    ha = atr(h, cfg['atr_hour'])
    ha.index = ha.index + pd.Timedelta('1h')            # ATR هر ساعت فقط بعد از بسته‌شدن آن معلوم است
    k = ha.index.searchsorted(d.end.values, 'right') - 1
    d['At'] = np.where(k >= 0, ha.values[np.maximum(k, 0)], np.nan)
    return d[d.index + DAY <= now]


def is_master(r, a):
    size = r.h - r.l
    if size <= 0 or not .8 * a <= size <= 1.2 * a:
        return False
    body = abs(r.c - r.o) / size
    return body >= .8 or body <= .2


def pivots(d, cfg):
    """(روز تأیید، جهت، نوک، لبه‌ی داخلی سطح، سطح FTC). جهت −۱ = سقف (فروش)، +۱ = کف (خرید)."""
    rows, out, seen, look = list(d.itertuples()), [], set(), cfg['look_days']
    for i in range(look + cfg['atr_day'] + 2, len(rows)):
        a, r = rows[i].A, rows[i]
        if not a > 0:
            continue
        for side in (-1, 1):
            s = -side                                    # آینه: هر پیوت مثل یک سقف دیده می‌شود
            hi = (lambda x: x.h) if side == -1 else (lambda x: -x.l)
            lo = (lambda x: x.l) if side == -1 else (lambda x: -x.h)
            k = max(range(i - cfg['cover_days'], i + 1), key=lambda j: hi(rows[j]))
            if k == i or (side, k) in seen:
                continue
            tip, prev = hi(rows[k]), rows[k - look:k]
            if max(map(hi, prev)) > tip or tip - min(map(lo, prev)) < cfg['leg_atr'] * a:
                continue
            by_line = False
            if is_master(rows[k], a):
                cover = lo(rows[k])
            elif rows[k].h - rows[k].l < .8 * a and is_master(rows[k - 1], a):
                cover = lo(rows[k - 1])
            else:                                        # «قانون ATR»: خط فرضی به فاصله‌ی یک ATR از نوک
                cover, by_line = tip - a, True
            size, c = r.h - r.l, s * r.c
            if not (c < cover and tip - lo(r) >= a and size > 0 and (c - lo(r)) / size <= 1 / 3):
                continue
            seen.add((side, k))
            mid = (hi(r) + lo(r)) / 2
            ftc = tip - a if by_line and tip - a > c else mid
            inner = max(max(s * rows[j].o, s * rows[j].c) for j in (k, k + 1) if j <= i)
            out.append((i, side, s * tip, s * inner, s * ftc))
    return out


def orders(d, cfg):
    """(ستاپ، روز، جهت، قیمت سفارش، نوک پیوت)."""
    piv, rows, out, levels, by_day = pivots(d, cfg), list(d.itertuples()), [], [], {}
    for p in piv:
        by_day.setdefault(p[0], []).append(p)
    for i, r in enumerate(rows):
        keep, broken = [], {}
        for lv in levels:
            if i - lv[0] > cfg['level_valid_days']:
                continue
            up = -lv[1]                                  # شکست سقف = خرید
            if up * (r.c - lv[2]) > 0:
                size = r.h - r.l
                if (size >= cfg['break_range_atr'] * r.A and abs(r.c - r.o) >= cfg['break_body'] * size
                        and up * (r.o - lv[2]) < 0 and up * (r.c - r.o) > 0):
                    broken[up] = lv[2]
                continue
            keep.append(lv)
        levels = keep
        out += [('B', i, up, (r.h + r.l) / 2, tip) for up, tip in broken.items()]
        for p in by_day.get(i, []):
            levels.append(p)
            out += [('A', i, p[1], p[4], p[2]), ('N', i, p[1], p[3], p[2])]
    return out


def simulate(b, side, j, entry, stop, tps, spread, max_days):
    """خروج محافظه‌کارانه: اگر حد ضرر و هدف در یک کندل باشند، ضرر حساب می‌شود؛ در کندل ورود هدف حساب نمی‌شود."""
    add = 0 if side == 1 else spread
    limit = b.index[j] + max_days * DAY
    risk, R, left, k = abs(entry - stop), 0.0, 1.0, 0
    for n in range(j, len(b)):
        o, h, l, c = (x + add for x in b.values[n])
        if b.index[n] >= limit:
            return dict(R=R + left * side * (o - entry) / risk, exit=o, closed=b.index[n], why='پایان مهلت')
        if side * ((l if side == 1 else h) - stop) <= 0:
            px = o if n > j and side * (o - stop) < 0 else stop
            return dict(R=R + left * side * (px - entry) / risk, exit=px, closed=b.index[n],
                        why='حد ضرر بعد از هدف اول' if k else 'حد ضرر')
        while n > j and k < len(tps) and side * ((h if side == 1 else l) - tps[k]) >= 0:
            R += .5 * side * (tps[k] - entry) / risk
            left -= .5
            k += 1
        if k == len(tps):
            return dict(R=R, exit=tps[-1], closed=b.index[n], why='هدف دوم')
    return dict(R=R + left * side * (c - entry) / risk, exit=None, closed=None, why='باز', tp1_hit=k > 0)


def run(b, sym, cfg, now, live_from=None):
    """همه‌ی سفارش‌ها با وضعیت: pending / open / closed."""
    b = b[['o', 'h', 'l', 'c']]
    b = b[b.index < now]
    d, spread, res, dg = frames(b, cfg, now), sym['spread_pips'] * sym['pip'], [], sym['digits']
    ends, H, L, O = d.end.values, b.h.values, b.l.values, b.o.values
    for name, i, side, level, tip in orders(d, cfg):
        a, at = d.A.iloc[i], d.At.iloc[i]
        if not (a > 0 and at > 0):
            continue
        valid = cfg['level_valid_days'] if name == 'N' else cfg['order_valid_days']
        done = i + valid < len(ends)
        j0 = b.index.searchsorted(ends[i])
        j1 = b.index.searchsorted(ends[i + valid]) if done else len(b)
        hit = np.nonzero(L[j0:j1] + spread <= level if side == 1 else H[j0:j1] >= level)[0]
        t = dict(id=f"{name}{side:+d}-{d.index[i]:%Y%m%d}", setup=name, side=side, made=pd.Timestamp(ends[i]))
        if name == 'N':                                  # قیمت باید اول یک ATR از سطح دور شده باشد
            upto = j0 + hit[0] + 1 if len(hit) else j1
            seg = slice(j0, upto)
            far = 0 if upto <= j0 else (H[seg].max() - level if side == 1 else level - L[seg].min())
            if far < a or (len(hit) and hit[0] == 0):
                continue
            q = (ends < np.datetime64(b.index[j0 + hit[0]])).sum() - 1 if len(hit) else len(ends) - 1
            a, at = d.A.iloc[q], d.At.iloc[q]
        entry = level
        if len(hit):
            op = O[j0 + hit[0]] + (spread if side == 1 else 0)
            entry = min(level, op) if side == 1 else max(level, op)
        elif done:
            continue
        stop = entry - side * at * cfg['stop_atr_hour']
        tp1 = entry + side * cfg['tp1_atr_hour'] * at
        tp2 = entry + side * max(a - at, (cfg['tp1_atr_hour'] + 1) * at)
        t.update(entry=round(entry, dg), stop=round(stop, dg), tp1=round(tp1, dg), tp2=round(tp2, dg))
        if len(hit):
            j = j0 + hit[0]
            t.update(opened=b.index[j], **simulate(b, side, j, entry, stop, [tp1, tp2], spread, cfg['max_hold_days']))
            t['status'] = 'closed' if t['closed'] is not None else 'open'
            if live_from is not None and t['opened'] < live_from:
                continue
        else:
            t['status'] = 'pending'
        res.append(t)
    return sorted(res, key=lambda x: x.get('opened') or x['made'])
