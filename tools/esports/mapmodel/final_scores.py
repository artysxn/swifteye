"""Final score table: base model and the improved model (+ form, schedule, rank discrepancy, games played, players)
against Polymarket and the bookmakers on the same test maps (29 Nov 2026).    python final_scores.py
"""
import json
import os
import sys

import numpy as np
from scipy.special import expit

HERE = os.path.dirname(os.path.abspath(__file__))
CACHE = os.path.join(HERE, 'cache')
sys.path.insert(0, HERE)
import ideas as I  # noqa: E402
from scores import metrics, calib_table, map_from_match  # noqa: E402


def improved():
    P = json.load(open(os.path.join(CACHE, 'preds.json')))
    F = json.load(open(os.path.join(CACHE, 'features.json')))
    PF = I.player_feats()
    base = ['z_walk', 'vrs', 'pick', 'prev', 'comfort', 'first']
    cols = base + I.NEW + I.PLAY
    maps = [r for r in P['maps'] if 'z_walk' in r and r['day'] >= '2026-07-01']
    for r in maps:
        r.update(F.get(str(r['gid']), {}))
        r.update(PF.get(str(r['gid']), {k: 0.0 for k in I.PLAY}))
    tr = [r for r in maps if r['day'] < I.TEST]
    w = I.fit(np.array([[r[c] for c in cols] for r in tr]), np.array([r['win'] for r in tr], dtype=float), l2=1.0)
    return {r['gid']: float(expit(np.dot(w, [r[c] for c in cols]))) for r in maps if r['day'] >= I.TEST}


def table(title, preds, y):
    print(f'\n{title} (n = {len(y)})')
    print(f'  {"":30s} {"Brier":>7s} {"logloss":>8s} {"right":>6s} {"calib err":>9s}')
    for name, p in preds.items():
        m = metrics(p, y)
        print(f'  {name:30s} {m["brier"]:7.4f} {m["logloss"]:8.4f} {m["acc"]:6.1%} {m["calib_err"]:9.3f}')


def main():
    imp = improved()
    P = {r['gid']: r for r in json.load(open(os.path.join(CACHE, 'preds.json')))['maps']}
    allt = [g for g in imp]
    y = [P[g]['win'] for g in allt]
    table('MAP WINNER, all 888 test maps 16-29 Nov', {'model': [P[g]['p_walk'] for g in allt], 'improved model': [imp[g] for g in allt]}, y)
    edge = [r for r in json.load(open(os.path.join(CACHE, 'edge.json'))) if r['day'] >= I.TEST and r['gid'] in imp]
    y = [r['win'] for r in edge]
    table('MAP WINNER, test maps with a Polymarket map price', {'model': [r['p_walk'] for r in edge], 'improved model': [imp[r['gid']] for r in edge],
                                                               'Polymarket map price': [r['pm'] for r in edge]}, y)
    mc = {m['mid']: m for m in json.load(open(os.path.join(CACHE, 'match_compare.json')))}
    maps = {r['gid']: r for r in json.load(open(os.path.join(CACHE, 'maps.json')))}
    rows = []
    for r in edge:
        m = mc.get(maps[r['gid']]['mid'])
        if not m or m['bo'] not in (1, 3):
            continue
        bk = {k: v for k, v in (m.get('books') or {}).items() if k not in ('polymarket', 'kalshi')}
        if len(bk) >= 3:
            rows.append((r, map_from_match(float(np.median(list(bk.values()))), m['bo'])))
    y = [r['win'] for r, _ in rows]
    table('MAP WINNER, same maps where 3+ bookmakers priced the match', {
        'model': [r['p_walk'] for r, _ in rows], 'improved model': [imp[r['gid']] for r, _ in rows],
        'Polymarket map price': [r['pm'] for r, _ in rows], 'bookmakers (median) as map': [b for _, b in rows]}, y)
    print('\n  calibration on all 888 test maps (favourite\'s chance -> favourite won):')
    for name, p in (('model', [P[g]['p_walk'] for g in allt]), ('improved model', [imp[g] for g in allt])):
        y = [P[g]['win'] for g in allt]
        print(f'    {name:16s} ' + ' | '.join(f'{lo:.0%}-{min(hi, 1):.0%}: {n}, said {sp:.0%} won {wn:.0%}' for lo, hi, n, sp, wn in calib_table(p, y) if n))


if __name__ == '__main__':
    main()
