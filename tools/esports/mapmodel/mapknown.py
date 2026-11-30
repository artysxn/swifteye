"""Does the model match reality? Every map of the last 14 days, knowing ONLY the two teams and the map (30 Nov 2026).

    python mapknown.py

For each map played 16-29 Nov: the chance that team a wins, from the teams and the map alone - no pick, no starting
side, no earlier map of the match, nothing from the game itself. Two versions:
  live    the strength score refitted every morning on results up to the day before (as it would run)
  frozen  the strength score fitted once on 16 Nov 00:00; nothing from the 14 days is used at all
Second layer refitted for this information only (side-averaged map chance, Valve points, map pool depth) on
1 Jul - 15 Nov. Also the per-map ratings (maprating.py, walk-forward). Scored: Brier, log loss, share right,
calibration (said vs won, by how sure), expected vs real wins of the favourites, per map.
"""
import json
import math
import os
import sys

import numpy as np
from scipy.special import expit, logit

HERE = os.path.dirname(os.path.abspath(__file__))
CACHE = os.path.join(HERE, 'cache')
sys.path.insert(0, HERE)
import strength as S  # noqa: E402
import model as MD  # noqa: E402
import ideas as I  # noqa: E402
from scores import metrics  # noqa: E402

POOL = ['Ancient', 'Anubis', 'Cache', 'Dust2', 'Inferno', 'Mirage', 'Nuke']


def main():
    D = S.Data()
    SP = json.load(open(os.path.join(CACHE, 'strength_preds.json')))
    rows = MD.features(D, SP)                      # comfort, vrs etc. from earlier days only
    xf = np.array(json.load(open(os.path.join(CACHE, 'fit_2026-11-16.json'))))
    for r, f in rows:
        sp = SP[str(r['gid'])]
        f['zn'] = float(logit(min(max(sp['walk_neutral'], 1e-4), 1 - 1e-4)))
    test = [(r, f) for r, f in rows if r['day'] >= S.TEST_FROM]
    ia = np.array([D.tix[r['a']] for r, _ in test])
    ib = np.array([D.tix[r['b']] for r, _ in test])
    m = np.array([D.mix[r['map']] for r, _ in test])
    pf = S.map_prob(D, xf, ia, ib, m, np.zeros(len(test)))          # frozen 16 Nov, side unknown
    for (r, f), p in zip(test, pf):
        f['zn_frozen'] = float(logit(min(max(p, 1e-4), 1 - 1e-4)))
    train = [(r, f) for r, f in rows if MD.TRAIN_FROM <= r['day'] < S.TEST_FROM]
    cols = ['zn', 'vrs', 'comfort']
    w = I.fit(np.array([[f[c] for c in cols] for r, f in train]), np.array([r['win'] for r, f in train], dtype=float), l2=1.0)
    print(f'second layer (teams + map only), fitted on {len(train)} maps 1 Jul - 15 Nov: '
          + ', '.join(f'{c} {v:+.3f}' for c, v in zip(cols, w)))
    y = np.array([r['win'] for r, _ in test], dtype=float)
    live = expit(np.array([[f['zn'], f['vrs'], f['comfort']] for r, f in test]) @ w)
    frozen = expit(np.array([[f['zn_frozen'], f['vrs'], f['comfort_frozen']] for r, f in test]) @ w)
    L10 = math.log(10) / 400
    WF = {int(k): v for k, v in json.load(open(os.path.join(CACHE, 'maprating_wf.json'))).items()}
    ratings = np.array([expit(0.51 * L10 * (WF[r['gid']][0] - WF[r['gid']][1])) if r['gid'] in WF else 0.5
                        for r, _ in test])
    vrs_only = expit(np.array([[f['vrs']] for r, f in test]) @ I.fit(np.array([[f['vrs']] for r, f in train]),
                                                                       np.array([r['win'] for r, f in train], dtype=float)))
    preds = {'model, live': live, 'model, frozen on 16 Nov': frozen, 'map ratings, live': ratings,
             'Valve points only': vrs_only, 'coin flip': np.full(len(y), 0.5)}
    print(f'\nEVERY MAP 16-29 Nov, teams + map known, nothing else: {len(y)} maps')
    print(f'  {"":26s} {"Brier":>7s} {"logloss":>8s} {"right":>6s}   favourites: expected wins / real wins')
    for name, p in preds.items():
        mm = metrics(p, y)
        fav = np.maximum(p, 1 - p)
        won = np.where(p >= 0.5, y, 1 - y)
        print(f'  {name:26s} {mm["brier"]:7.4f} {mm["logloss"]:8.4f} {mm["acc"]:6.1%}   '
              + (f'{fav.sum():6.1f} / {won.sum():4.0f}' if name != 'coin flip' else ''))
    print('\n  CALIBRATION, model live: how sure it was -> how often its favourite won')
    for name in ('model, live', 'model, frozen on 16 Nov', 'map ratings, live'):
        p = preds[name]
        fav = np.maximum(p, 1 - p)
        won = np.where(p >= 0.5, y, 1 - y)
        cells = []
        for lo, hi in ((0.5, 0.55), (0.55, 0.6), (0.6, 0.65), (0.65, 0.7), (0.7, 0.8), (0.8, 1.01)):
            k = (fav >= lo) & (fav < hi)
            if k.any():
                cells.append(f'{lo:.0%}-{min(hi, 1):.0%}: {k.sum()} maps, said {fav[k].mean():.0%}, won {won[k].mean():.0%}')
        print(f'    {name:24s} ' + ' | '.join(cells))
    print('\n  PER MAP, model live (frozen in brackets): Brier / right')
    for mp in POOL:
        k = np.array([r['map'] == mp for r, _ in test])
        a, b = metrics(live[k], y[k]), metrics(frozen[k], y[k])
        c = metrics(ratings[k], y[k])
        fav = np.maximum(live[k], 1 - live[k])
        won = np.where(live[k] >= 0.5, y[k], 1 - y[k])
        print(f'    {mp:8s} {k.sum():3d} maps: model {a["brier"]:.3f} / {a["acc"]:.0%} ({b["brier"]:.3f} / {b["acc"]:.0%})'
              f'   map ratings {c["brier"]:.3f} / {c["acc"]:.0%}   favourites expected {fav.sum():.1f}, won {won.sum():.0f}')
    out = [{'gid': r['gid'], 'day': r['day'], 'map': r['map'], 'a': r['an'], 'b': r['bn'], 'a_won': r['win'],
            'p_live': float(pl), 'p_frozen': float(pz), 'p_ratings': float(pr)}
           for (r, f), pl, pz, pr in zip(test, live, frozen, ratings)]
    json.dump(out, open(os.path.join(CACHE, 'mapknown.json'), 'w'))
    import csv
    os.makedirs(os.path.join(HERE, 'out'), exist_ok=True)
    with open(os.path.join(HERE, 'out', 'test_maps_16-29nov.csv'), 'w', newline='') as fo:
        wr = csv.DictWriter(fo, fieldnames=list(out[0].keys()))
        wr.writeheader()
        wr.writerows(out)


if __name__ == '__main__':
    main()
