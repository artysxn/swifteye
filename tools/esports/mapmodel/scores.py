"""Brier, log loss, calibration and accuracy of the model, Polymarket and the bookmakers on the same test games (29 Nov 2026).

    python scores.py

Map winner (16-29 Nov, maps with a Polymarket map price): model, Polymarket's map price 1 min before the map, and the
bookmakers' match odds turned into a map chance (Bo3: solve P(match) = p^2 (3 - 2p); Bo1: p = P(match)).
Match winner (17-29 Nov, the collector's bookmaker records): model, Polymarket's match market, Pinnacle, median of books.
Calibration error = average |predicted - won| over 10 bins of the favourite's probability, weighted by games.
"""
import json
import os

import numpy as np
from scipy.optimize import brentq

HERE = os.path.dirname(os.path.abspath(__file__))
CACHE = os.path.join(HERE, 'cache')


def metrics(p, y):
    p = np.clip(np.asarray(p, dtype=float), 1e-4, 1 - 1e-4)
    y = np.asarray(y, dtype=float)
    fav = np.maximum(p, 1 - p)
    fav_won = np.where(p >= 0.5, y, 1 - y)
    bins = np.minimum(((fav - 0.5) / 0.05).astype(int), 9)
    ece = sum(abs(fav[bins == k].mean() - fav_won[bins == k].mean()) * (bins == k).sum() for k in range(10) if (bins == k).any())
    return {'n': len(y), 'brier': float(np.mean((p - y) ** 2)), 'logloss': float(-np.mean(y * np.log(p) + (1 - y) * np.log(1 - p))),
            'acc': float(np.mean((p > 0.5) == (y == 1))), 'calib_err': float(ece / len(y))}


def calib_table(p, y, edges=(0.5, 0.6, 0.7, 0.8, 1.01)):
    p, y = np.asarray(p, dtype=float), np.asarray(y, dtype=float)
    fav = np.maximum(p, 1 - p)
    won = np.where(p >= 0.5, y, 1 - y)
    out = []
    for lo, hi in zip(edges[:-1], edges[1:]):
        k = (fav >= lo) & (fav < hi)
        out.append((lo, hi, int(k.sum()), float(fav[k].mean()) if k.any() else None, float(won[k].mean()) if k.any() else None))
    return out


def map_from_match(P, bo):
    if bo == 1:
        return P
    if bo == 3:
        return brentq(lambda p: p * p * (3 - 2 * p) - P, 1e-6, 1 - 1e-6)
    return None


def show(title, preds, y):
    print(f'\n{title} (n = {len(y)})')
    print(f'  {"":26s} {"Brier":>7s} {"logloss":>8s} {"right":>6s} {"calib err":>9s}')
    for name, p in preds.items():
        m = metrics(p, y)
        print(f'  {name:26s} {m["brier"]:7.4f} {m["logloss"]:8.4f} {m["acc"]:6.1%} {m["calib_err"]:9.3f}')
    print('  calibration (favourite\'s chance -> how often the favourite won):')
    for name, p in preds.items():
        cells = ' | '.join(f'{lo:.0%}-{min(hi, 1):.0%}: {n} games, said {sp:.0%} won {w:.0%}' if n else f'{lo:.0%}-{min(hi, 1):.0%}: -'
                           for lo, hi, n, sp, w in calib_table(p, y))
        print(f'    {name:24s} {cells}')


def main():
    edge = [r for r in json.load(open(os.path.join(CACHE, 'edge.json'))) if r['day'] >= '2026-11-16']
    mc = {m['mid']: m for m in json.load(open(os.path.join(CACHE, 'match_compare.json')))}
    maps = {r['gid']: r for r in json.load(open(os.path.join(CACHE, 'maps.json')))}
    # map winner: model vs Polymarket on every test map with a price
    y = [r['win'] for r in edge]
    show('MAP WINNER, 16-29 Nov, maps with a Polymarket map price',
         {'our model': [r['p_walk'] for r in edge], 'Polymarket map price': [r['pm'] for r in edge]}, y)
    # with the bookmakers' match odds turned into a map chance
    rows = []
    for r in edge:
        g = maps.get(r['gid'])
        m = mc.get(g['mid']) if g else None
        if not m or not m.get('books') or len(m['books']) < 3 or m['bo'] not in (1, 3):
            continue
        bk = {k: v for k, v in m['books'].items() if k not in ('polymarket', 'kalshi')}
        if len(bk) < 3:
            continue
        rows.append((r, map_from_match(float(np.median(list(bk.values()))), m['bo']),
                     map_from_match(bk['pinnacle'], m['bo']) if 'pinnacle' in bk else None))
    y = [r['win'] for r, _, _ in rows]
    show('MAP WINNER, same maps where 3+ bookmakers priced the match (17-29 Nov)',
         {'our model': [r['p_walk'] for r, _, _ in rows], 'Polymarket map price': [r['pm'] for r, _, _ in rows],
          'bookmakers (median), as map': [b for _, b, _ in rows]}, y)
    # match winner
    ms = [m for m in mc.values() if m.get('books')]
    full = [m for m in ms if 'polymarket' in m['books'] and len([k for k in m['books'] if k not in ('polymarket', 'kalshi')]) >= 3]
    y = [m['win'] for m in full]
    show('MATCH WINNER, 17-29 Nov, matches with Polymarket + 3 or more bookmakers',
         {'our model': [m['p_model'] for m in full], 'Polymarket match price': [m['books']['polymarket'] for m in full],
          'bookmakers (median)': [float(np.median([v for k, v in m['books'].items() if k not in ('polymarket', 'kalshi')]))
                                  for m in full]}, y)
    pin = [m for m in ms if 'pinnacle' in m['books'] and 'polymarket' in m['books']]
    y = [m['win'] for m in pin]
    show('MATCH WINNER, matches Pinnacle priced',
         {'our model': [m['p_model'] for m in pin], 'Polymarket match price': [m['books']['polymarket'] for m in pin],
          'Pinnacle': [m['books']['pinnacle'] for m in pin]}, y)


if __name__ == '__main__':
    main()
