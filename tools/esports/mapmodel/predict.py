"""Head-to-head from the newest fit (29 Nov 2026).

    python predict.py "Team A" "Team B" Mirage [--pick a|b] [--start CT|T] [--prev a|b]
    python predict.py "Team A" "Team B" --bo3 Mirage Nuke [Dust2]  [--picks a b]    (match: map 1, map 2, decider)

--pick: who picked the map (then the other team chose the side: give --start for team A if known);
--prev: who won the previous map of this match. The decider of a Bo3 is played from a knife round (side unknown);
without a decider map the average of the remaining pool maps is used.
"""
import argparse
import json
import math
import os
import sys

import numpy as np
from scipy.special import expit, logit

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import strength as S  # noqa: E402
from compare import sim  # noqa: E402
from table import load, POOL  # noqa: E402


def find(D, name):
    names = {}
    last = {}
    for r in D.M:
        for side in 'ab':
            names[r[side]] = r[side + 'n']
            last[r[side]] = r['t']
    best = max(names, key=lambda t: (sim(name, names[t]), last[t]))
    if sim(name, names[best]) < 0.6:
        raise SystemExit(f'no team like {name!r}')
    return best, names[best]


def comfort(D, team, mp):
    now = max(r['t'] for r in D.M)
    return sum(math.exp(-(now - r['t']) / (60 * S.DAY)) for r in D.M
               if r['map'] == mp and team in (r['a'], r['b']) and now - r['t'] < 120 * S.DAY)


def latest_points(D, team):
    pts = None
    for r in D.M:
        if r['a'] == team:
            pts = r['pa']
        elif r['b'] == team:
            pts = r['pb']
    return pts or 300


def p_map(D, x, w, a, b, mp, pick=None, start=None, prev=0):
    known = (1 if start == 'CT' else -1) if (start and pick) else 0
    p = S.map_prob(D, x, np.array([D.tix[a]]), np.array([D.tix[b]]), np.array([D.mix[mp]]), np.array([known]))[0]
    f = {'z_str': float(logit(min(max(p, 1e-4), 1 - 1e-4))), 'vrs': (latest_points(D, a) - latest_points(D, b)) / 400,
         'pick': {'a': 1, 'b': -1}.get(pick, 0), 'prev': prev,
         'comfort': math.log((1 + comfort(D, a, mp)) / (1 + comfort(D, b, mp))), 'first': 0.0}
    return float(expit(sum(w[k] * f[k] for k in w)))


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('a')
    ap.add_argument('b')
    ap.add_argument('map', nargs='?')
    ap.add_argument('--pick', choices=['a', 'b'])
    ap.add_argument('--start', choices=['CT', 'T'])
    ap.add_argument('--prev', choices=['a', 'b'])
    ap.add_argument('--bo3', nargs='+')
    ap.add_argument('--picks', nargs=2, choices=['a', 'b'], default=['a', 'b'])
    o = ap.parse_args()
    D, x, w = load()
    a, an = find(D, o.a)
    b, bn = find(D, o.b)
    if o.bo3:
        m1, m2 = o.bo3[0], o.bo3[1]
        dec = o.bo3[2:3]
        cand = dec or [m for m in POOL if m not in (m1, m2)]

        def pk(k, prev):
            if k == 1:
                return p_map(D, x, w, a, b, m1, o.picks[0], 'T' if o.picks[0] == 'a' else 'CT', prev)
            if k == 2:
                return p_map(D, x, w, a, b, m2, o.picks[1], 'T' if o.picks[1] == 'a' else 'CT', prev)
            return float(np.mean([p_map(D, x, w, a, b, m, None, None, prev) for m in cand]))
        memo = {}

        def series(wa, wb, prev):
            if wa == 2:
                return 1.0
            if wb == 2:
                return 0.0
            if (wa, wb, prev) not in memo:
                p = pk(wa + wb + 1, prev)
                memo[(wa, wb, prev)] = p * series(wa + 1, wb, 1) + (1 - p) * series(wa, wb + 1, -1)
            return memo[(wa, wb, prev)]
        print(f'{an} vs {bn}, Bo3 on {m1} ({o.picks[0]} pick), {m2} ({o.picks[1]} pick), decider {"/".join(cand)}:')
        print(f'  map 1 {pk(1, 0):.1%}   map 2 {pk(2, 0):.1%}   match {series(0, 0, 0):.1%}  for {an}')
        return
    mr = map_ratings(D)
    if not o.map:
        for mp in POOL:
            print(f'  {mp:8s} model {p_map(D, x, w, a, b, mp):.1%}   map ratings {mr(a, b, mp):.1%}   '
                  f'{an} vs {bn} (nobody\'s pick, side unknown)')
        return
    p = p_map(D, x, w, a, b, o.map, o.pick, o.start, {'a': 1, 'b': -1}.get(o.prev, 0))
    print(f'{an} beats {bn} on {o.map}: model {p:.1%}, map ratings {mr(a, b, o.map):.1%}')
    if o.start or o.pick:
        ps, parts = p_sides(D, x, a, b, o.map, o.start, o.pick)
        print(f'  with start side / pick / pistol and side-round rates: {ps:.1%}   ({parts})')
    print(f'  {o.map}, last 120 days: {an} {record(D, a, o.map)}, {bn} {record(D, b, o.map)}')


def p_sides(D, x, a, b, mp, start, pick):
    """The sides model (sides.py, best variant): teams + map + start side + pick + pistol and round rates by side."""
    import sides as SD
    sm = json.load(open(os.path.join(S.CACHE, 'sides_model.json')))
    T = max(r['t'] for r in D.M) + 1
    rates, _ = SD.make_rates(D.M)
    f = SD.side_features(D, x, rates, a, b, mp, T, start, pick)
    f['vrs'] = (latest_points(D, a) - latest_points(D, b)) / 400
    f['comfort'] = math.log((1 + comfort(D, a, mp)) / (1 + comfort(D, b, mp)))
    p = float(expit(sum(wt * f[c] for c, wt in zip(sm['cols'], sm['w']))))
    ra, rb = rates(a, T, mp), rates(b, T, mp)
    parts = (f'pistols on {mp}: CT {ra[("CT", "p", "m")]:.0%} / T {ra[("T", "p", "m")]:.0%} v '
             f'CT {rb[("CT", "p", "m")]:.0%} / T {rb[("T", "p", "m")]:.0%}; rounds CT {ra[("CT", "r", "m")]:.0%} / '
             f'T {ra[("T", "r", "m")]:.0%} v CT {rb[("CT", "r", "m")]:.0%} / T {rb[("T", "r", "m")]:.0%}')
    return p, parts


CAL = 0.51          # map ratings: confidence scale fitted on 15 Jul - 15 Nov (raw Elo differences are too sure)


def map_ratings(D):
    """P(a beats b on a map) from the per-map ratings (maprating.py), as of the newest result."""
    import maprating as MR
    M = D.M
    T = max(r['t'] for r in M) + 1
    kappa = MR.vrs_scale(M)
    R = MR.ratings_at(M, T, kappa)
    pts = MR.latest_points(M, T)

    def strength(t, mp):
        x = R.get(mp, {}).get(t)
        v = 1000 + kappa * (pts.get(t, 300) - 300)
        if x:
            return (x[1] * x[0] + MR.K_VRS * v) / (x[1] + MR.K_VRS)
        y = R['all'].get(t)
        return y[0] if y else v
    return lambda a, b, mp: float(expit(CAL * MR.L10 * (strength(a, mp) - strength(b, mp))))


def record(D, team, mp):
    now = max(r['t'] for r in D.M)
    w = l = 0
    for r in D.M:
        if r['map'] == mp and now - r['t'] < 120 * S.DAY and team in (r['a'], r['b']):
            won = (r['win'] == 1) == (r['a'] == team)
            w, l = w + won, l + (not won)
    return f'{w}-{l}'


if __name__ == '__main__':
    main()
