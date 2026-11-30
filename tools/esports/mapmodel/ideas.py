"""Edge ideas against Polymarket's map prices (29 Nov 2026).

    python ideas.py

A. Inside the model: does a feature improve the model's own test score? (second layer refitted on 1 Jul - 15 Nov)
B. On top of the market: y ~ a*logit(price) + b*logit(model) + c*feature, fitted on 25 Aug - 15 Nov, scored on 16-29 Nov
   and, period by period, leave-one-period-out (each period scored with weights fitted on the others, test never used
   for the earlier ones). "Tradable" = the market had a real trade in the 30 minutes before the map, or $20k+ volume.
Own ideas (market only, no model): favourite bias, map-2 reaction to map 1, pick, map-1 price vs match price, late drift.
"""
import json
import math
import os
import sys

import numpy as np
from scipy.optimize import minimize
from scipy.special import expit, logit

HERE = os.path.dirname(os.path.abspath(__file__))
CACHE = os.path.join(HERE, 'cache')
sys.path.insert(0, HERE)
from compare import price_at  # noqa: E402

TEST = '2026-11-16'
PERIODS = [('25 Aug-14 Sep', '2026-09-15'), ('15-30 Sep', '2026-10-01'), ('1-15 Oct', '2026-10-16'),
           ('16-31 Oct', '2026-11-01'), ('1-15 Nov', '2026-11-16'), ('16-29 Nov test', '2026-12-01')]
NEW = ['form', 'rshare', 'sos', 'sos2', 'disc', 'opp_disc', 'total', 'n30', 'n90', 'nall', 'rest']
PLAY = ['p_rating', 'p_form', 'p_map', 'p_cont']


def player_feats():
    f = os.path.join(CACHE, 'player_features.json')
    return json.load(open(f)) if os.path.exists(f) else {}


def fit(X, y, l2=0.5, w0=None):
    Xa, ya = np.vstack([X, -X]), np.concatenate([y, 1 - y])

    def f(w):
        z = Xa @ w
        return -(np.sum(ya * z - np.logaddexp(0, z)) - 0.5 * l2 * w @ w), -(Xa.T @ (ya - expit(z)) - l2 * w)
    return minimize(f, np.zeros(X.shape[1]) if w0 is None else w0, jac=True, method='L-BFGS-B').x


def ll(p, y):
    p = np.clip(p, 1e-4, 1 - 1e-4)
    return -(y * np.log(p) + (1 - y) * np.log(1 - p))


def period(day):
    for i, (_, end) in enumerate(PERIODS):
        if day < end:
            return i
    return len(PERIODS) - 1


def load():
    rows = json.load(open(os.path.join(CACHE, 'edge.json')))
    F = json.load(open(os.path.join(CACHE, 'features.json')))
    PF = player_feats()
    tapes = os.path.join(CACHE, 'tapes')
    for r in rows:
        r.update(F.get(str(r['gid']), {k: 0.0 for k in NEW}))
        r.update(PF.get(str(r['gid']), {k: 0.0 for k in PLAY}))
        r['has_players'] = str(r['gid']) in PF
        r['zm'] = float(logit(min(max(r['pm'], 0.01), 0.99)))
        r['zmod'] = float(logit(min(max(r['p_walk'], 1e-3), 1 - 1e-3)))
        r['per'] = period(r['day'])
        age = None
        f = os.path.join(tapes, f"{r.get('cid')}.json")
        if os.path.exists(f):
            tp = json.load(open(f))
            before = [t for t in tp if t[0] < r['t'] - 60]
            age = (r['t'] - 60 - before[-1][0]) / 60 if before else 1e9
        r['trade_age'] = age
        r['tradable'] = r['vol'] >= 20000 or (age is not None and age <= 30)
        # late drift of the price: minute price now vs 60 minutes before (a's side)
        hist = json.load(open(os.path.join(CACHE, 'pm_prices', f"{r['tok']}.json")))
        p60, _ = price_at(hist, r['t'] - 3600)
        r['drift'] = 0.0 if p60 is None else r['zm'] - float(logit(min(max((1 - p60) if r['flip'] else p60, 0.01), 0.99)))
        # match price implied map chance (Bo3, equal maps) vs the map price, for map 1
        r['vs_match'] = 0.0
        if r.get('pm_match') is not None and r['n'] == 1:
            from scipy.optimize import brentq
            P = min(max(r['pm_match'], 0.02), 0.98)
            q = brentq(lambda p: p * p * (3 - 2 * p) - P, 1e-6, 1 - 1e-6)
            r['vs_match'] = float(logit(q)) - r['zm']
    return rows


def market_test(rows, cols, label, sel=lambda r: True):
    """Leave-one-period-out and the final test for y ~ cols; gain = market logloss - this logloss (+ = helps)."""
    out = []
    for k in range(len(PERIODS)):
        tr = [r for r in rows if r['per'] != k and r['per'] != len(PERIODS) - 1] if k < len(PERIODS) - 1 else \
            [r for r in rows if r['per'] < len(PERIODS) - 1]
        te = [r for r in rows if r['per'] == k and sel(r)]
        if len(te) < 15:
            out.append(None)
            continue
        X = np.array([[r[c] for c in cols] for r in tr])
        w = fit(X, np.array([r['win'] for r in tr], dtype=float))
        y = np.array([r['win'] for r in te], dtype=float)
        g = ll(np.array([r['pm'] for r in te]), y) - ll(expit(np.array([[r[c] for c in cols] for r in te]) @ w), y)
        out.append((g.mean(), len(te), w))
    cells = ' '.join(f'{o[0]:+.4f}' if o else '   -   ' for o in out)
    wt = out[-1][2] if out[-1] else None
    print(f'  {label:34s} {cells}   w(test) ' + (' '.join(f'{c} {v:+.2f}' for c, v in zip(cols, wt)) if wt is not None else ''))
    return out


def main():
    rows = load()
    print(f'{len(rows)} Polymarket map prices; tradable {sum(r["tradable"] for r in rows)}; '
          f'per period: {[sum(1 for r in rows if r["per"] == k) for k in range(len(PERIODS))]}')
    print('\nB. ON TOP OF THE MARKET: gain in logloss vs the market price (+ = better), periods: '
          + ' | '.join(p for p, _ in PERIODS))
    for sub, sel in (('ALL MAPS', lambda r: True), ('TRADABLE MAPS ONLY', lambda r: r['tradable'])):
        print(f' {sub}')
        market_test(rows, ['zm'], 'market rescaled (favourite bias)', sel)
        market_test(rows, ['zm', 'zmod'], 'market + model', sel)
        for f in NEW:
            market_test(rows, ['zm', 'zmod', f], f'market + model + {f}', sel)
        market_test(rows, ['zm', 'zmod'] + NEW, 'market + model + all new', sel)
        for f in PLAY:
            market_test(rows, ['zm', 'zmod', f], f'market + model + {f}', sel)
        market_test(rows, ['zm', 'zmod'] + PLAY, 'market + model + all players', sel)
        market_test(rows, ['zm'] + PLAY, 'market + players (no model)', sel)
        market_test(rows, ['zm', 'prev'], 'market + previous map (own idea)', sel)
        market_test(rows, ['zm', 'pick'], 'market + pick (own idea)', sel)
        market_test(rows, ['zm', 'drift'], 'market + late drift (own idea)', sel)
        market_test(rows, ['zm', 'vs_match'], 'market + match-implied (own idea)', sel)
        market_test(rows, ['zm', 'd_de'], 'market + map form (own idea)', sel)
    # A. inside the model
    P = json.load(open(os.path.join(CACHE, 'preds.json')))
    F = json.load(open(os.path.join(CACHE, 'features.json')))
    base = ['z_walk', 'vrs', 'pick', 'prev', 'comfort', 'first']
    maps = [r for r in P['maps'] if 'z_walk' in r and r['day'] >= '2026-07-01']
    PF = player_feats()
    for r in maps:
        r.update(F.get(str(r['gid']), {}))
        r.update(PF.get(str(r['gid']), {k: 0.0 for k in PLAY}))
    tr = [r for r in maps if r['day'] < TEST]
    te = [r for r in maps if r['day'] >= TEST]
    ytr = np.array([r['win'] for r in tr], dtype=float)
    yte = np.array([r['win'] for r in te], dtype=float)
    print(f'\nA. INSIDE THE MODEL (train {len(tr)} maps 1 Jul - 15 Nov, test {len(te)} maps 16-29 Nov): test logloss / right')

    def run(cols, label):
        w = fit(np.array([[r[c] for c in cols] for r in tr]), ytr, l2=1.0)
        p = expit(np.array([[r[c] for c in cols] for r in te]) @ w)
        print(f'  {label:30s} {ll(p, yte).mean():.4f} / {np.mean((p > .5) == (yte == 1)):.1%}   '
              + ' '.join(f'{c} {v:+.3f}' for c, v in zip(cols, w) if c not in base))
    run(base, 'model as it is')
    for f in NEW:
        run(base + [f], f'+ {f}')
    run(base + NEW, '+ all new')
    for f in PLAY:
        run(base + [f], f'+ {f}')
    run(base + PLAY, '+ all player features')
    run(base + NEW + PLAY, '+ all new + players')


if __name__ == '__main__':
    main()
