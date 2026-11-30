"""Executable check of the late-drift and market+model signals on Polymarket map markets (29 Nov 2026).

    python drift_exec.py

Decision 15 minutes before the map (bo3.gg start): chance = sigma(a*logit(price) + b*signal), weights fitted
leave-one-period-out on the minute prices (the test days are fitted only on what came before). If the chance beats the
minute price + 1c by the edge, buy at the NEXT REAL TRADE before the map starts (from the market's trade list) + 1c;
no trade in those 14 minutes = no bet. Only markets with a full trade list (all under $20k + a sample of bigger ones).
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

LEAD = 15 * 60


def main():
    rows = I.load()
    tapes = os.path.join(CACHE, 'tapes')
    for r in rows:
        hist = json.load(open(os.path.join(CACHE, 'pm_prices', f"{r['tok']}.json")))
        D = r['t'] - LEAD

        def z_at(t):
            p, _ = price_at(hist, t)
            return None if p is None else float(logit(min(max((1 - p) if r['flip'] else p, 0.01), 0.99)))
        zD, z60 = z_at(D), z_at(D - 3600)
        r['zD'] = r['zm'] if zD is None else zD
        r['pD'] = float(expit(r['zD']))
        r['dD'] = 0.0 if (zD is None or z60 is None) else zD - z60
        r['fill'] = None
        f = os.path.join(tapes, f"{r.get('cid')}.json")
        if os.path.exists(f):
            nxt = [t for t in json.load(open(f)) if D < t[0] < r['t'] - 60]
            if nxt:
                q0 = nxt[0][1]                               # outcome 0's price at the next trade
                r['fill'] = (1 - q0) if r['flip'] else q0    # in team a's terms
        r['has_tape'] = os.path.exists(f)
    print(f'{len(rows)} maps; with a trade list {sum(r["has_tape"] for r in rows)}; '
          f'with a real trade in the 14 minutes before the map {sum(r["fill"] is not None for r in rows)}')
    for name, cols in (('late drift', ['zD', 'dD']), ('market + model', ['zD', 'zmod']),
                       ('market + model + drift', ['zD', 'zmod', 'dD']), ('match-implied', ['zD', 'vs_match'])):
        print(f'\n {name}: bets per period (n: return a bet), decided on the minute price, filled at the next trade + 1c')
        for edge in (0.03, 0.06):
            cells, tot_n, tot_r = [], 0, 0.0
            for k in range(len(I.PERIODS)):
                last = len(I.PERIODS) - 1
                tr = [r for r in rows if r['per'] != k and r['per'] != last] if k < last else [r for r in rows if r['per'] < last]
                te = [r for r in rows if r['per'] == k and r['fill'] is not None]
                w = I.fit(np.array([[r[c] for c in cols] for r in tr]), np.array([r['win'] for r in tr], dtype=float))
                n = ret = 0
                for r in te:
                    q = float(expit(np.dot(w, [r[c] for c in cols])))
                    for side in (1, 0):
                        mine, quote, fill = (q, r['pD'], r['fill']) if side else (1 - q, 1 - r['pD'], 1 - r['fill'])
                        cost = fill + 0.01
                        if mine - (quote + 0.01) >= edge and 0.05 <= cost <= 0.95:
                            n += 1
                            ret += (1 / cost if (r['win'] == 1) == (side == 1) else 0) - 1
                cells.append(f'{n}:{(ret / n * 100 if n else 0):+.0f}%')
                tot_n += n
                tot_r += ret
            print(f'   edge {edge:.2f}: ' + '  '.join(cells) + f'   | all {tot_n} bets {tot_r / max(tot_n, 1) * 100:+.1f}% a bet, '
                  f'${tot_r:+.0f} at $1')


if __name__ == '__main__':
    main()
