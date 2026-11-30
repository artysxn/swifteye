"""The model against Polymarket's other CS2 markets: over 2.5 maps, map handicap (2-0), map round totals (29 Nov 2026).

    python totals.py

Events tied to bo3.gg matches from 16 Oct (totals_fetch.py). Polymarket price = minute price 1 minute before map 1 (the
map's own start for round totals). Truth = Polymarket's own resolution. Model:
  over 2.5 maps   P(1-1 after two maps) from the map model, map by map (map 2 follows who won map 1)
  2-0             P(map 1) x P(map 2 | won map 1)
  round totals    the exact MR12 race's distribution of total rounds, its round strengths scaled by k (fitted on the
                  maps before 16 Oct by the likelihood of the observed totals; the raw race is too lopsided)
Also "Polymarket's own map prices": the same quantities from Polymarket's map 1 / map 2 prices before the match.
"""
import json
import math
import os
import re
import sys

import numpy as np
from scipy.special import expit, logit

HERE = os.path.dirname(os.path.abspath(__file__))
CACHE = os.path.join(HERE, 'cache')
sys.path.insert(0, HERE)
import strength as S  # noqa: E402
from compare import price_at  # noqa: E402
from scores import metrics  # noqa: E402


def main():
    D = S.Data()
    F = np.load(os.path.join(CACHE, 'fits.npz'))
    days, XS = list(F['days']), F['x']
    W = json.load(open(os.path.join(CACHE, 'preds.json')))
    w = W['weights']
    P = {r['gid']: r for r in W['maps']}
    by_match = {}
    for r in D.M:
        by_match.setdefault(r['mid'], {})[r['n']] = r

    def fit_of(day):
        T = S.epoch(day)
        return XS[days.index(T)] if T in days else None

    def p_map(r, prev):
        """Model chance for map r with a given previous-map result (the second layer's other inputs as recorded)."""
        q = P.get(r['gid'])
        if not q or 'z_walk' not in q:
            return None
        f = {'z_str': q['z_walk'], 'vrs': q['vrs'], 'pick': q['pick'], 'prev': prev, 'comfort': q['comfort'], 'first': 1.0}
        return float(expit(sum(w[k] * f[k] for k in w)))

    def parts(x, r):
        th, de, c, pi, mu, nu, rho, kap, b = S.unpack(D, x)
        ia, ib, m = D.tix[r['a']], D.tix[r['b']], D.mix[r['map']]
        base = th[ia] - th[ib] + de[ia, m] - de[ib, m]
        return base, mu[m] + c[ia] + c[ib], kap * base + pi[ia] - pi[ib], nu[m], rho

    def known(r):
        return (1 if r['start'] == 'CT' else -1) if (r['start'] and r['picker']) else 0

    # round-strength scale k for the totals, fitted on maps of 1 Sep - 15 Oct (walk-forward fits of their own day)
    cal = [r for r in D.M if '2026-09-01' <= r['day'] < '2026-10-16' and r['sa'] + r['sb'] > 0]
    best = None
    for k in (0.3, 0.45, 0.6, 0.75, 0.9, 1.0):
        tot = 0.0
        for r in cal[::3]:
            x = fit_of(r['day'])
            if x is None:
                continue
            base, sd, pist, num, rho = parts(x, r)
            d = S.rounds_dist(k * base, k * sd, k * pist, k * num, rho, known(r))[0]
            n = r['sa'] + r['sb']
            tot += math.log(max(d[n - 13] if n <= 24 else d[12], 1e-6))
        if best is None or tot > best[0]:
            best = (tot, k)
    K = best[1]
    print(f'round-strength scale for totals (fitted 1 Sep - 15 Oct): k = {K}')
    ev = [json.loads(l) for l in open(os.path.join(CACHE, 'pm_totals.jsonl')) if l.strip()]
    res = {'over 2.5 maps': [], '2-0 (map handicap -1.5)': [], 'map round totals': []}
    for e in ev:
        ms = by_match.get(e['mid'], {})
        if 1 not in ms or 2 not in ms or ms[1]['bo'] != 3:
            continue
        m1, m2 = ms[1], ms[2]
        t0 = m1['t'] - 60
        for mk in e['markets']:
            if not mk['tokens'] or len(mk['prices']) != 2 or max(mk['prices']) < 0.9 or mk['vol'] <= 0:
                continue
            f = os.path.join(CACHE, 'pm_prices', f"{mk['tokens'][0]}.json")
            if not os.path.exists(f):
                continue
            hist = json.load(open(f))
            won0 = 1 if mk['prices'][0] > 0.5 else 0
            if mk['type'] == 'totals' and abs((mk.get('line') or 2.5) - 2.5) < 1e-9:
                px, _ = price_at(hist, t0)
                over_first = str(mk['outcomes'][0]).lower().startswith('over')
                if px is None:
                    continue
                p1, p2w, p2l = p_map(m1, 0), p_map(m2, 1), p_map(m2, -1)
                if None in (p1, p2w, p2l):
                    continue
                model_over = p1 * (1 - p2w) + (1 - p1) * p2l
                y_over = won0 if over_first else 1 - won0
                pm_over = px if over_first else 1 - px
                res['over 2.5 maps'].append((model_over, pm_over, y_over, mk['vol'], m1['day'], mk['cid'], over_first, m1['t']))
            elif mk['type'] == 'map_handicap':
                g = re.match(r'Map Handicap: (.+?) \(-1\.5\) vs (.+?) \(\+1\.5\)', mk['title'] or '')
                px, _ = price_at(hist, t0)
                if not g or px is None:
                    continue
                fav_first = str(mk['outcomes'][0]).lower() not in ('no',) and len(mk['outcomes']) == 2
                # outcome 0 is the -1.5 team (Polymarket lists it first); decide which bo3 team that is by name
                from compare import sim
                a_is_fav = sim(mk['outcomes'][0], m1['an']) >= sim(mk['outcomes'][0], m1['bn'])
                p1, p2w, p2l = p_map(m1, 0), p_map(m2, 1), p_map(m2, -1)
                if None in (p1, p2w, p2l):
                    continue
                model = p1 * p2w if a_is_fav else (1 - p1) * (1 - p2l)
                res['2-0 (map handicap -1.5)'].append((model, px, won0, mk['vol'], m1['day'], mk['cid'], True, m1['t']))
            elif mk['type'].startswith('round_over_under_game_'):
                n = int(mk['type'][-1])
                r = ms.get(n)
                if not r or mk.get('line') is None:
                    continue
                px, _ = price_at(hist, r['t'] - 60)
                x = fit_of(r['day'])
                if px is None or x is None:
                    continue
                base, sd, pist, num, rho = parts(x, r)
                d = S.rounds_dist(K * base, K * sd, K * pist, K * num, rho, known(r))[0]
                L = float(mk['line'])
                p_over = float(sum(d[i] for i in range(12) if 13 + i > L) + d[12])
                over_first = str(mk['outcomes'][0]).lower().startswith('over')
                res['map round totals'].append((p_over, px if over_first else 1 - px,
                                                won0 if over_first else 1 - won0, mk['vol'], r['day']))
    json.dump({k: v for k, v in res.items()}, open(os.path.join(CACHE, 'totals_rows.json'), 'w'))
    for name, rows in res.items():
        if not rows:
            print(f'\n{name}: no priced markets')
            continue
        for lab, sel in (('16 Oct - 15 Nov', lambda r: r[4] < '2026-11-16'), ('16-29 Nov (test)', lambda r: r[4] >= '2026-11-16')):
            s = [r for r in rows if sel(r)]
            if len(s) < 10:
                continue
            y = np.array([r[2] for r in s], dtype=float)
            mm, pm = metrics([r[0] for r in s], y), metrics([r[1] for r in s], y)
            print(f'\n{name}, {lab}: {len(s)} markets (median volume ${int(np.median([r[3] for r in s]))}), happened {y.mean():.0%}')
            print(f'   model       Brier {mm["brier"]:.4f}  logloss {mm["logloss"]:.4f}  right {mm["acc"]:.1%}  calib err {mm["calib_err"]:.3f}')
            print(f'   Polymarket  Brier {pm["brier"]:.4f}  logloss {pm["logloss"]:.4f}  right {pm["acc"]:.1%}  calib err {pm["calib_err"]:.3f}')


if __name__ == '__main__':
    main()
