"""Late price drift on Polymarket map markets: does the last hour's move reverse? (29 Nov 2026)

    python drift.py

drift = logit(price 1 min before the map) - logit(price W minutes before). Model: y ~ a*logit(price) + b*drift, weights
fitted leave-one-period-out (the test days never used to fit earlier periods; the test fitted on everything before it).
Bets: buy the side the model prefers when its chance minus (price + 1c) is at least the edge, $1 each, held to the result.
For map 2, the window covers map 1 being played, so its drift is mostly the reaction to map 1.
"""
import json
import os
import sys

import numpy as np
from scipy.special import expit, logit

HERE = os.path.dirname(os.path.abspath(__file__))
CACHE = os.path.join(HERE, 'cache')
sys.path.insert(0, HERE)
from compare import price_at  # noqa: E402
import ideas as I  # noqa: E402


def add_drift(rows, W):
    for r in rows:
        hist = json.load(open(os.path.join(CACHE, 'pm_prices', f"{r['tok']}.json")))
        p0, _ = price_at(hist, r['t'] - W * 60)
        r['d'] = 0.0 if p0 is None else r['zm'] - float(logit(min(max((1 - p0) if r['flip'] else p0, 0.01), 0.99)))


def lopo(rows, cols, sel=lambda r: True, edges=(0.02, 0.04, 0.06)):
    res, bets = [], {e: [] for e in edges}
    for k in range(len(I.PERIODS)):
        last = len(I.PERIODS) - 1
        tr = [r for r in rows if (r['per'] != k and r['per'] != last) if k < last] if k < last else [r for r in rows if r['per'] < last]
        te = [r for r in rows if r['per'] == k and sel(r)]
        if len(te) < 15:
            res.append(None)
            continue
        w = I.fit(np.array([[r[c] for c in cols] for r in tr]), np.array([r['win'] for r in tr], dtype=float))
        y = np.array([r['win'] for r in te], dtype=float)
        p = expit(np.array([[r[c] for c in cols] for r in te]) @ w)
        res.append(float((I.ll(np.array([r['pm'] for r in te]), y) - I.ll(p, y)).mean()))
        for e in edges:
            n = ret = 0
            for r, q in zip(te, p):
                for side in (1, 0):
                    mine, cost = (q, r['pm'] + 0.01) if side else (1 - q, 1 - r['pm'] + 0.01)
                    if mine - cost >= e and 0.05 <= cost <= 0.95:
                        n += 1
                        ret += (1 / cost if (r['win'] == 1) == (side == 1) else 0) - 1
            bets[e].append((n, ret))
    return res, bets


def main():
    rows = I.load()
    print(f'{len(rows)} maps; periods: ' + ' | '.join(p for p, _ in I.PERIODS))
    for W in (15, 30, 60, 120):
        add_drift(rows, W)
        for r in rows:
            r['d%d' % W] = r['d']
    print('\nlogloss gain vs the market, market + drift (W minutes):')
    for W in (15, 30, 60, 120):
        for r in rows:
            r['d'] = r['d%d' % W]
        for lab, sel in (('all', lambda r: True), ('tradable', lambda r: r['tradable']),
                         ('map 1', lambda r: r['n'] == 1), ('map 2', lambda r: r['n'] == 2),
                         ('map 1 tradable', lambda r: r['n'] == 1 and r['tradable']),
                         ('map 2 tradable', lambda r: r['n'] == 2 and r['tradable'])):
            res, bets = lopo(rows, ['zm', 'd'], sel)
            cells = ' '.join(f'{g:+.4f}' if g is not None else '   -   ' for g in res)
            b = bets[0.04]
            print(f'  W {W:3d} {lab:15s} {cells}   bets at 4c edge per period: '
                  + ' '.join(f'{n}:{(ret / n * 100 if n else 0):+.0f}%' for n, ret in b))
    # how big and which way: market moves toward a team in the last hour, how often does that team win vs price
    for r in rows:
        r['d'] = r['d60']
    print('\nlast-hour move of the price (60 min), all periods: favourite-side price now vs won')
    for lo, hi in ((-9, -0.4), (-0.4, -0.15), (-0.15, -0.03), (-0.03, 0.03), (0.03, 0.15), (0.15, 0.4), (0.4, 9)):
        s = [r for r in rows if lo <= r['d'] < hi]
        if s:
            pm = np.mean([r['pm'] for r in s])
            won = np.mean([r['win'] for r in s])
            print(f'  drift {lo:+.2f}..{hi:+.2f} (logit; + = toward team a): n {len(s):4d}  price {pm:.3f}  a won {won:.3f}  '
                  f'diff {won - pm:+.3f}')


if __name__ == '__main__':
    main()
