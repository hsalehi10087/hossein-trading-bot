"""بک‌تست پورصمدی با همان هسته و همان حجم‌دهی ربات زنده (H1، حدود ۳ سال، با هزینه).  python poursamadi_backtest.py"""
import numpy as np
import yaml

import poursamadi_core as K


def main():
    r = yaml.safe_load(open('rules/poursamadi.yaml', encoding='utf-8'))
    cap = r['risk']['capital_per_symbol_usd']
    for s, c in r['symbols'].items():
        d = K.load_bars(s)
        t, _ = K.replay(d, c, r['core'])
        t['qty'] = [K.size(e, st, r['risk']) for e, st in zip(t.entry, t.stop)]
        t['pl'] = t.qty * (t.exit - t.entry - c['cost'])
        t['R'] = (t.exit - t.entry - c['cost']) / (t.entry - t.stop)
        eq = cap + np.r_[0, t.pl.cumsum()]
        dd = (eq / np.maximum.accumulate(eq) - 1).min()
        y = (d.index[-1] - d.index[0]).days / 365.25
        print(f"{s} {c['method']} {d.index[0].date()}..{d.index[-1].date()} n={len(t)} win={np.mean(t.pl > 0):.0%} "
              f"avgR={t.R.mean():+.2f} t={t.R.mean() / (t.R.std() / len(t) ** .5):+.1f} P&L={t.pl.sum():+,.0f}$ "
              f"= {t.pl.sum() / cap:+.1%} ({t.pl.sum() / cap / y:+.1%}/yr) maxDD={dd:.1%} | buy&hold={d.Close.iloc[-1] / d.Close.iloc[0] - 1:+.0%}")
        print('  ', t.groupby(t.t.dt.year).agg(n=('R', 'size'), avgR=('R', 'mean'), pl=('pl', 'sum')).round(2).to_dict('index'))


if __name__ == '__main__':
    main()
