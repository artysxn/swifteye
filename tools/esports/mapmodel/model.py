"""Map-winner model on top of the strength score, trained on maps before 16 Nov 2026, tested on 16-29 Nov (29 Nov 2026).

    python model.py         -> cache/preds.json (every map: strength probability, features, model probability) + report

Strength score (strength.py) refitted every day on the days before; hyper-parameters tuned on maps before 16 Nov only.
The second layer is a logistic regression on, for team a against team b on this map:
  z_str      logit of the strength-score probability (start side used when known before the map: picked maps)
  vrs        (Valve points a - points b) / 400
  pick       +1 a picked the map, -1 b picked it, 0 decider / Bo1 / unknown
  prev       +1 a won the previous map of this match, -1 b did, 0 first map
  comfort    log((1 + a's maps on this map) / (1 + b's)), last 60 days, recency-weighted (map pool depth)
  first      +1: a is the team bo3.gg lists first (seeding); each map is also used with the teams swapped (-1), so
             every feature is antisymmetric and the model has no other intercept
Two test modes: 'walk' (the score keeps updating with results up to the day before, as it would live; the second layer's
weights stay frozen) and 'frozen' (the score fitted once on 16 Nov 00:00 UTC, nothing learnt from the test days).
"""
import json
import math
import os
import sys
import time

import numpy as np
from scipy.optimize import minimize
from scipy.special import expit, logit

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import strength as S  # noqa: E402

HP = dict(S.BASE_HP, tau=90, s_th=0.25, s_de=0.05, s_c=0.05, s_pi=0.15, lam=2.0)
TRAIN_FROM = os.environ.get("TRAIN_FROM", "2026-07-01")
WALK_FROM = os.environ.get("WALK_FROM", "2026-06-15")
FEATS = ['z_str', 'vrs', 'pick', 'prev', 'comfort', 'first']


def strength_preds(D, refresh=False):
    f = os.path.join(S.CACHE, 'strength_preds.json')
    if os.path.exists(f) and not refresh:
        return json.load(open(f))
    out = {}
    t0, t1 = S.epoch(WALK_FROM), S.epoch('2026-11-30')
    T, x = t0, None
    a = time.time()
    fits_days, fits_x = [], []
    while T < t1:
        rows = [r for r in D.M if T <= r['t'] < T + S.DAY]
        x = S.fit(D, T, HP, x)
        fits_days.append(T)
        fits_x.append(x.copy())
        if rows:
            p, comps = S.preds_for(D, x, rows)
            ia = np.array([D.tix[r['a']] for r in rows])
            ib = np.array([D.tix[r['b']] for r in rows])
            m = np.array([D.mix[r['map']] for r in rows])
            pn = S.map_prob(D, x, ia, ib, m, np.zeros(len(rows)))
            for i, r in enumerate(rows):
                out.setdefault(str(r['gid']), {}).update({'walk': float(p[i]), 'walk_neutral': float(pn[i]),
                                                          **{k: float(v[i]) for k, v in comps.items()}})
        if T == S.epoch(S.TEST_FROM):
            test = [r for r in D.M if r['t'] >= T]
            p, _ = S.preds_for(D, x, test)
            for i, r in enumerate(test):
                out.setdefault(str(r['gid']), {})['frozen'] = float(p[i])
            json.dump(x.tolist(), open(os.path.join(S.CACHE, 'fit_2026-11-16.json'), 'w'))
        T += S.DAY
    xs = S.fit(D, t1, HP, x)
    json.dump(xs.tolist(), open(os.path.join(S.CACHE, 'fit_latest.json'), 'w'))
    np.savez_compressed(os.path.join(S.CACHE, 'fits.npz'), days=np.array(fits_days), x=np.array(fits_x),
                        teams=np.array(D.teams), maps=np.array(D.maps))
    print(f'strength walk-forward: {len(out)} maps, {time.time() - a:.0f} s', flush=True)
    json.dump(out, open(f, 'w'))
    return out


def features(D, SP):
    """Features of every map that has a strength prediction (all from information before the map)."""
    by_match = {}
    for r in D.M:
        by_match.setdefault(r['mid'], []).append(r)
    hist = {}                       # team -> list of (t, map)
    rows, j = [], 0
    M = D.M
    for r in M:
        while j < len(M) and M[j]['t'] < S.epoch(r['day']):     # results of earlier days only (as the score)
            q = M[j]
            hist.setdefault(q['a'], []).append((q['t'], q['map']))
            hist.setdefault(q['b'], []).append((q['t'], q['map']))
            j += 1
        sp = SP.get(str(r['gid']))
        if not sp or 'walk' not in sp:
            continue

        def comfort(team, before=None):
            h = hist.get(team, [])
            w = [math.exp(-(r['t'] - t) / (60 * S.DAY)) for t, mp in h
                 if mp == r['map'] and r['t'] - t < 120 * S.DAY and (before is None or t < before)]
            return sum(w)
        prev = 0
        earlier = [q for q in by_match[r['mid']] if q['n'] < r['n']]
        if earlier:
            last = max(earlier, key=lambda q: q['n'])
            prev = 1 if last['win'] else -1
        pa, pb = r['pa'] or 300, r['pb'] or 300
        f = {'vrs': (pa - pb) / 400, 'pick': {'a': 1, 'b': -1}.get(r['picker'], 0), 'prev': prev,
             'comfort': math.log((1 + comfort(r['a'])) / (1 + comfort(r['b']))), 'first': 1.0}
        cut = S.epoch(S.TEST_FROM)
        f['comfort_frozen'] = math.log((1 + comfort(r['a'], cut)) / (1 + comfort(r['b'], cut)))
        for mode in ('walk', 'frozen'):
            if mode in sp:
                f['z_' + mode] = float(logit(min(max(sp[mode], 1e-4), 1 - 1e-4)))
        rows.append((r, f))
    return rows


def design(rows, mode, feats):
    X, y = [], []
    for r, f in rows:
        if 'z_' + mode not in f:
            continue
        v = [f['z_' + mode] if k == 'z_str' else f['comfort_frozen'] if (k == 'comfort' and mode == 'frozen') else f[k]
             for k in feats]
        X.append(v)
        y.append(r['win'])
    return np.array(X, dtype=float), np.array(y, dtype=float)


def fit_lr(X, y, l2=1.0):
    """Logistic regression without intercept on the maps and their swapped copies (antisymmetric features)."""
    Xa = np.vstack([X, -X])
    ya = np.concatenate([y, 1 - y])

    def f(w):
        z = Xa @ w
        ll = np.sum(ya * z - np.logaddexp(0, z))
        g = Xa.T @ (ya - expit(z))
        return -(ll - 0.5 * l2 * w @ w), -(g - l2 * w)
    return minimize(f, np.zeros(X.shape[1]), jac=True, method='L-BFGS-B').x


def score(p, y):
    p = np.clip(p, 1e-6, 1 - 1e-6)
    return {'n': int(len(y)), 'logloss': float(-np.mean(y * np.log(p) + (1 - y) * np.log(1 - p))),
            'brier': float(np.mean((p - y) ** 2)), 'acc': float(np.mean((p > 0.5) == (y == 1)))}


def main():
    D = S.Data()
    SP = strength_preds(D, refresh='--refresh' in sys.argv)
    rows = features(D, SP)
    train = [(r, f) for r, f in rows if TRAIN_FROM <= r['day'] < S.TEST_FROM]
    test = [(r, f) for r, f in rows if r['day'] >= S.TEST_FROM]
    print(f'train maps {len(train)} ({TRAIN_FROM} .. 15 Nov), test maps {len(test)} (16 .. 29 Nov)')
    variants = {
        'strength score only (calibrated)': ['z_str'],
        '+ VRS points': ['z_str', 'vrs'],
        '+ pick': ['z_str', 'vrs', 'pick'],
        '+ previous map': ['z_str', 'vrs', 'pick', 'prev'],
        '+ map pool depth': ['z_str', 'vrs', 'pick', 'prev', 'comfort'],
        '+ listed first (full)': FEATS,
    }
    res = {}
    for name, feats in variants.items():
        X, y = design(train, 'walk', feats)
        w = fit_lr(X, y)
        line = f'{name:34s} w ' + ' '.join(f'{k} {v:+.3f}' for k, v in zip(feats, w))
        for mode in ('walk', 'frozen'):
            Xt, yt = design(test, mode, feats)
            s = score(expit(Xt @ w), yt)
            res[(name, mode)] = s
            line += f' | {mode}: ll {s["logloss"]:.4f} acc {s["acc"]:.3f} brier {s["brier"]:.4f} n {s["n"]}'
        print(line)
    # baselines on the same test maps
    yt = np.array([r['win'] for r, f in test], dtype=float)
    Xv, yv = design(train, 'walk', ['vrs'])
    wv = fit_lr(Xv, yv)
    print('VRS points only (logistic)        ', score(expit(np.array([[f['vrs']] for r, f in test]) @ wv), yt))
    print('coin flip                         ', score(np.full(len(yt), 0.5), yt))
    # save the full model's probabilities
    X, y = design(train, 'walk', FEATS)
    w = fit_lr(X, y)
    out = []
    for r, f in rows:
        rec = {'gid': r['gid'], 'mid': r['mid'], 'n': r['n'], 'day': r['day'], 't': r['t'], 'map': r['map'],
               'a': r['an'], 'b': r['bn'], 'win': r['win'], 'tier': r['tier'], 'bo': r['bo'], **f}
        for mode in ('walk', 'frozen'):
            if 'z_' + mode in f:
                v = np.array([f['z_' + mode] if k == 'z_str' else f[k] for k in FEATS])
                rec['p_' + mode] = float(expit(v @ w))
                rec['p_str_' + mode] = float(expit(f['z_' + mode]))
        out.append(rec)
    json.dump({'weights': dict(zip(FEATS, w.tolist())), 'hp': HP, 'maps': out},
              open(os.path.join(S.CACHE, 'preds.json'), 'w'))
    print('weights', dict(zip(FEATS, np.round(w, 3).tolist())))


if __name__ == '__main__':
    main()
