"""Patterns first (27 Nov 2026): on map-winner markets, what makes a resting order's fill earn? Every public taker trade is a fill
for a resting order on the other side (counted up to 10.2 shares, what our order would get). For each: the move after it from the
resting order's side at 1 / 5 / 15 minutes and to the map's result, against what was known 4 s before the trade (data-api
timestamps are whole seconds and lag the book ~3 s). Two halves of the days, so a pattern has to hold in both.

  python -I tools/maker/mappat.py [--split 2026-11-24]

Reads research/mapdata/g*.pkl (tools/maker/mapdata.py build)."""
import argparse
import collections
import glob
import os
import pickle
import time

import numpy as np

H = os.path.expanduser('~/swifteye')
SIZE = 10.2
LAG = 4000
HZ = (60, 300, 900)


class Series:
    def __init__(self, a, stale_ms=300_000):
        self.t = a[:, 0] if len(a) else np.zeros(0)
        self.a = a
        self.stale = stale_ms

    def at(self, ms):
        i = int(np.searchsorted(self.t, ms, side='right')) - 1
        if i < 0 or ms - self.t[i] > self.stale:
            return None
        return self.a[i]


def mid(row):
    if row is None or np.isnan(row[1]) or np.isnan(row[2]):
        return None
    return (row[1] + row[2]) / 2


def load():
    for p in sorted(glob.glob(os.path.join(H, 'research', 'mapdata', 'g*.pkl'))):
        try:
            yield pickle.load(open(p, 'rb'))
        except Exception:
            continue


def rows():
    """One row per (capped) fill: features known before it and what followed."""
    out = []
    for g in load():
        main = Series(g['main'])
        for mp in g['maps']:
            bk, tr = Series(mp['book']), mp['trades']
            if len(tr) == 0 or len(mp['book']) == 0:
                continue
            fon = g['fonbet'].get(mp['map']) if mp['map'] is not None else None
            fs = Series(fon, 600_000) if fon is not None and len(fon) else None
            for ts, p, td, n in tr:
                ms = ts * 1000
                q = bk.at(ms - LAG)
                if q is None or np.isnan(q[1]) or np.isnan(q[2]):
                    continue
                md = -td                                    # the resting order's side: +1 bought tok, -1 sold it
                sp = round(100 * (q[2] - q[1]))
                m0 = mid(q)
                w = min(n, SIZE)
                r = dict(g=g['match'], sport=g['sport'], day=time.strftime('%Y-%m-%d', time.localtime(ts)), w=w, sp=sp, price=p, mid=m0,
                         md=md, mapn=mp['map'], tsize=n, side=mp['side'],
                         edge_c=100 * md * (m0 - p))           # where the fill sits against the middle (+ = we bought below / sold above it)
                for h in HZ:
                    qh = bk.at(ms + h * 1000)
                    mh = mid(qh)
                    r[f'mv{h}'] = None if mh is None else 100 * md * (mh - p)
                r['res'] = None if mp['result'] is None else 100 * md * (mp['result'] - p)
                for W in (30, 120):
                    a0, a1 = mid(bk.at(ms - LAG - W * 1000)), m0
                    r[f'own{W}'] = None if a0 is None else 100 * md * (a1 - a0)      # the map market's own move our way just before
                    if mp['side']:
                        b0, b1 = mid(main.at(ms - LAG - W * 1000)), mid(main.at(ms - LAG))
                        r[f'main{W}'] = None if b0 is None or b1 is None else 100 * md * mp['side'] * (b1 - b0)   # the match winner moved our way
                    else:
                        r[f'main{W}'] = None
                mm = mid(main.at(ms - LAG))
                r['mainmid'] = None if mm is None or not mp['side'] else (mm if mp['side'] > 0 else 1 - mm)   # the tok team's match price
                r['fgap'] = None
                if fs is not None and mp['side']:
                    f = fs.at(ms - LAG)
                    if f is not None and not np.isnan(f[1]) and not np.isnan(f[2]) and f[1] > 1 and f[2] > 1:
                        ph = (1 / f[1]) / (1 / f[1] + 1 / f[2])
                        pt = ph if mp['side'] > 0 else 1 - ph
                        r['fgap'] = 100 * md * (pt - m0)         # Fonbet's map price above our side's middle = + (for us)
                out.append(r)
    return out


def wmean(rs, k):
    xs = [(r[k], r['w']) for r in rs if r.get(k) is not None]
    w = sum(b for _, b in xs)
    return (100 * sum(a * b for a, b in xs) / w / 100 if w else None), len(xs)


def table(title, rs, key, bins, split):
    print(f'\n{title}')
    print(f'  {"":18s} | {"half":5s} | {"fills":>6s} | {"1 min":>6s} | {"5 min":>6s} | {"15 min":>6s} | {"to result":>9s} | games')
    for lab, f in bins:
        for half, sel in (('early', lambda r: r['day'] < split), ('late', lambda r: r['day'] >= split)):
            b = [r for r in rs if sel(r) and r.get(key) is not None and f(r[key])]
            if not b:
                continue
            cells = []
            for k in ('mv60', 'mv300', 'mv900', 'res'):
                m, n = wmean(b, k)
                cells.append(f'{m:+6.2f}' if m is not None else '   n/a')
            print(f'  {lab:18s} | {half:5s} | {len(b):6d} | {cells[0]} | {cells[1]} | {cells[2]} | {cells[3]:>9s} | {len(set(r["g"] for r in b))}')


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--split', default='2026-11-24')
    ap.add_argument('--min-spread', type=int, default=4)
    a = ap.parse_args()
    t0 = time.time()
    R = rows()
    print(f'{len(R)} fills in {len(set(r["g"] for r in R))} games ({time.time() - t0:.0f} s); days {min(r["day"] for r in R)} .. {max(r["day"] for r in R)}; split at {a.split}')
    print('cents a share from the resting order\'s side, weighted by the shares a 10.2 order would get; "to result" = held to the map\'s end')
    table('ALL FILLS by spread', R, 'sp', [('1c', lambda x: x <= 1), ('2-3c', lambda x: 2 <= x <= 3), ('4-6c', lambda x: 4 <= x <= 6), ('7-12c', lambda x: 7 <= x <= 12), ('13c+', lambda x: x >= 13)], a.split)
    W = [r for r in R if r['sp'] >= a.min_spread]
    print(f'\n---- from here: spreads {a.min_spread}c+ only ({len(W)} fills)')
    table('by sport', W, 'sport', [(s, (lambda s: lambda x: x == s)(s)) for s in ('cs2', 'valorant', 'dota2')], a.split)
    table('by price (middle of the map market)', W, 'mid', [('10-30c', lambda x: 0.1 <= x < 0.3), ('30-50c', lambda x: 0.3 <= x < 0.5), ('50-70c', lambda x: 0.5 <= x < 0.7), ('70-90c', lambda x: 0.7 <= x <= 0.9), ('outside 10-90c', lambda x: x < 0.1 or x > 0.9)], a.split)
    table('match winner moved our way in the 120 s before (cents)', W, 'main120', [('against 1c+', lambda x: x <= -1), ('about 0', lambda x: -1 < x < 1), ('our way 1c+', lambda x: x >= 1)], a.split)
    table('match winner moved our way in the 30 s before', W, 'main30', [('against 0.5c+', lambda x: x <= -0.5), ('about 0', lambda x: -0.5 < x < 0.5), ('our way 0.5c+', lambda x: x >= 0.5)], a.split)
    table('the map market itself moved our way in the 120 s before', W, 'own120', [('against 1c+', lambda x: x <= -1), ('about 0', lambda x: -1 < x < 1), ('our way 1c+', lambda x: x >= 1)], a.split)
    table('Fonbet\'s map price against the map market (+ = Fonbet says our side is worth more)', W, 'fgap', [('below -3c', lambda x: x < -3), ('-3..+3c', lambda x: -3 <= x <= 3), ('above +3c', lambda x: x > 3)], a.split)
    table('taker trade size', W, 'tsize', [('under 20', lambda x: x < 20), ('20-100', lambda x: 20 <= x < 100), ('100+', lambda x: x >= 100)], a.split)
    table('map number', W, 'mapn', [('map 1', lambda x: x == 1), ('map 2', lambda x: x == 2), ('map 3+', lambda x: x is not None and x >= 3)], a.split)
    table('our side: bought or sold the recorded team', W, 'md', [('bought', lambda x: x > 0), ('sold', lambda x: x < 0)], a.split)
    pickle.dump(R, open(os.path.join(H, 'research', 'mapdata', 'fills.pkl'), 'wb'))


if __name__ == '__main__':
    main()
