"""Does the model beat Polymarket? Map by map, both knowing every map of the match, 5 minutes before it starts (30 Nov 2026).

    python vs_pm.py

Polymarket: each "Map N Winner" market's minute price 5 minutes before map 1 began (bo3.gg start), so after the veto,
before any map is played. Model: the sides model (sides.py) with what is known then - the teams, the map, who picked
it and, for picked maps, the starting sides (the other team chose them in the veto); deciders and Bo1s without sides
(the knife round has not happened); no earlier map of the match. Strength score refitted every morning; second layer
fitted 1 Jul - 15 Nov. Test = 16-29 Nov. Also shown for 25 Aug - 15 Nov (second layer in-sample there: indicative).
Bets where the model differs from the price by an edge: at the price + 1c + fee, and at the next real trade in those
5 minutes + 1c + fee (trade lists of markets under $20k).
"""
import json
import os
import sys

import numpy as np
from scipy.special import expit, logit

HERE = os.path.dirname(os.path.abspath(__file__))
CACHE = os.path.join(HERE, 'cache')
sys.path.insert(0, HERE)
import strength as S  # noqa: E402
import model as MD  # noqa: E402
from compare import price_at  # noqa: E402
from scores import metrics  # noqa: E402

FEE = 0.05
LEAD = 300


def main():
    D = S.Data()
    SP = json.load(open(os.path.join(CACHE, 'strength_preds.json')))
    rows = {r['gid']: (r, f) for r, f in MD.features(D, SP)}
    SF = {int(k): v for k, v in json.load(open(os.path.join(CACHE, 'sides.json'))).items()}
    sm = json.load(open(os.path.join(CACHE, 'sides_model.json')))
    first = {r['mid']: r['t'] for r in D.M if r['n'] == 1}
    edge = json.load(open(os.path.join(CACHE, 'edge.json')))
    out = []
    for e in edge:
        g = e['gid']
        if g not in rows or g not in SF:
            continue
        r, f = rows[g]
        t0 = first.get(r['mid'])
        if not t0:
            continue
        hist = json.load(open(os.path.join(CACHE, 'pm_prices', f"{e['tok']}.json")))
        p0, age = price_at(hist, t0 - LEAD)
        if p0 is None:
            continue
        pm = (1 - p0) if e['flip'] else p0
        x = dict(SF[g])
        x['vrs'], x['comfort'] = f['vrs'], f['comfort']
        if x['pick'] == 0:                       # decider / Bo1: side unknown 5 minutes before the match
            x['z_side'] = float(logit(min(max(SP[str(g)]['walk_neutral'], 1e-4), 1 - 1e-4)))
            for k in ('start', 'pist1', 'pist13', 'half1', 'half2'):
                x[k] = 0.0
        p = float(expit(sum(w * x[c] for c, w in zip(sm['cols'], sm['w']))))
        fill = None
        tf = os.path.join(CACHE, 'tapes', f"{e.get('cid')}.json")
        if os.path.exists(tf):
            nxt = [t for t in json.load(open(tf)) if t0 - LEAD < t[0] < t0]
            if nxt:
                fill = (1 - nxt[0][1]) if e['flip'] else nxt[0][1]
        out.append({'gid': g, 'day': r['day'], 'n': r['n'], 'map': r['map'], 'tier': r['tier'], 'vol': e['vol'],
                    'a': r['an'], 'b': r['bn'], 'win': r['win'], 'model': p, 'pm': pm, 'fill': fill,
                    'tradable': e['vol'] >= 20000 or fill is not None})
    json.dump(out, open(os.path.join(CACHE, 'vs_pm.json'), 'w'))
    for lab, sel in (('TEST 16-29 Nov', lambda o: o['day'] >= S.TEST_FROM),
                     ('25 Aug - 15 Nov (indicative)', lambda o: o['day'] < S.TEST_FROM)):
        s = [o for o in out if sel(o)]
        y = np.array([o['win'] for o in s], dtype=float)
        print(f'\n{lab}: {len(s)} maps with a Polymarket price 5 min before the match')
        print(f'  {"":22s} {"Brier":>7s} {"logloss":>8s} {"right":>6s} {"calib err":>9s}')
        for name, key in (('our model', 'model'), ('Polymarket', 'pm')):
            m = metrics([o[key] for o in s], y)
            print(f'  {name:22s} {m["brier"]:7.4f} {m["logloss"]:8.4f} {m["acc"]:6.1%} {m["calib_err"]:9.3f}')
        for sub, f in (('tradable only', lambda o: o['tradable']), ('volume $20k+', lambda o: o['vol'] >= 20000),
                       ('tier S/A', lambda o: o['tier'] in ('s', 'a')), ('tier B', lambda o: o['tier'] == 'b'),
                       ('tier C', lambda o: o['tier'] == 'c'), ('map 1', lambda o: o['n'] == 1), ('map 2', lambda o: o['n'] == 2)):
            ss = [o for o in s if f(o)]
            if len(ss) < 15:
                continue
            ys = np.array([o['win'] for o in ss], dtype=float)
            a, b = metrics([o['model'] for o in ss], ys), metrics([o['pm'] for o in ss], ys)
            better = 'MODEL' if a['brier'] < b['brier'] else 'Polymarket'
            print(f'    {sub:14s} {len(ss):4d} maps: model {a["brier"]:.4f} / {a["acc"]:.0%}   Polymarket {b["brier"]:.4f} / {b["acc"]:.0%}   -> {better}')
        ys = y
        z = np.array([[logit(min(max(o['pm'], 0.01), 0.99)), logit(min(max(o['model'], 1e-3), 1 - 1e-3))] for o in s])
        for wt in (0.2, 0.4):
            print(f'    blend {wt:.0%} model + {1 - wt:.0%} Polymarket (logit): Brier {metrics(expit((1 - wt) * z[:, 0] + wt * z[:, 1]), ys)["brier"]:.4f}')
        print('  bets where the model beats the price by the edge ($1 each, held to the result):')
        for edge_ in (0.03, 0.06, 0.10):
            res = {'quote': [0, 0.0], 'trade': [0, 0.0]}
            for o in s:
                for side in (1, 0):
                    mine, q = (o['model'], o['pm']) if side else (1 - o['model'], 1 - o['pm'])
                    if mine - (q + 0.01) < edge_:
                        continue
                    won = (o['win'] == 1) == (side == 1)
                    for how, px in (('quote', q), ('trade', None if o['fill'] is None else (o['fill'] if side else 1 - o['fill']))):
                        if px is None:
                            continue
                        cost = px + 0.01 + FEE * px * (1 - px)
                        if 0.05 <= cost <= 0.95:
                            res[how][0] += 1
                            res[how][1] += (1 / cost if won else 0) - 1
            print(f'    edge {edge_:.2f}: at the quote {res["quote"][0]:3d} bets {res["quote"][1] / max(res["quote"][0], 1) * 100:+.1f}%'
                  f'   | at the next real trade {res["trade"][0]:3d} bets {res["trade"][1] / max(res["trade"][0], 1) * 100:+.1f}%')


if __name__ == '__main__':
    main()
