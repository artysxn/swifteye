"""What do the losing bets have in common? (owner, 30 Nov 2026)

    python losers.py [edge]      (default 0.06)

Every bet of the strict forward test (cv.py --forward with MAPONLY=1, SLIP=0.02): each week's layers fitted only on
what came before it; the model knows the teams and the map names; $20k+ map markets; bought at the price 5 min before
the match + 2c + fee when the model's chance beats that by the edge; held to the result. Return per bet by a fixed list
of splits (rank level, Bo1/Bo3, map number, tier, favourite or underdog, edge size, which map, market size), for all
12 weeks and for Sep-Oct against November.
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
import ideas as I  # noqa: E402
import cv  # noqa: E402

SLIP, FEE = 0.02, 0.05


def collect(edge, start=None, weeks=None):
    start = cv.START if start is None else start
    weeks = cv.WEEKS if weeks is None else weeks
    D = S.Data()
    SP = json.load(open(os.path.join(CACHE, 'strength_preds.json')))
    vp = {o['gid']: o for o in json.load(open(os.path.join(CACHE, 'vs_pm.json')))}
    cols = ['zn', 'vrs', 'comfort']
    allm = []
    for r, f in MD.features(D, SP):
        if r['day'] < '2026-06-15':
            continue
        x = {'zn': float(logit(min(max(SP[str(r['gid'])]['walk_neutral'], 1e-4), 1 - 1e-4))), 'vrs': f['vrs'],
             'comfort': f['comfort']}
        o = vp.get(r['gid'])
        allm.append({'r': r, 'x': [x[c] for c in cols], 'pm': o['pm'] if o else None, 'vol': o['vol'] if o else 0})
    out = []
    for k in range(weeks):
        t0, t1 = start + k * 7 * S.DAY, start + (k + 1) * 7 * S.DAY
        tr = [m for m in allm if m['r']['t'] < t0]
        w = I.fit(np.array([m['x'] for m in tr]), np.array([m['r']['win'] for m in tr], dtype=float), l2=1.0)
        for m in allm:
            r = m['r']
            if not (t0 <= r['t'] < t1) or m['pm'] is None or m['vol'] < 20000:
                continue
            p = float(expit(np.dot(w, m['x'])))
            for side in (1, 0):
                mine, px = (p, m['pm']) if side else (1 - p, 1 - m['pm'])
                if mine - (px + SLIP) < edge:
                    continue
                cost = px + SLIP + FEE * px * (1 - px)
                if not 0.05 <= cost <= 0.95:
                    continue
                won = (r['win'] == 1) == (side == 1)
                us, them = ('a', 'b') if side else ('b', 'a')
                out.append({'gid': r['gid'], 'mid': r['mid'], 'side_a': side, 't': r['t'], 'week': k, 'day': r['day'], 'map': r['map'], 'n': r['n'], 'bo': r['bo'], 'tier': r['tier'],
                            'vol': m['vol'], 'price': px, 'cost': cost, 'mine': mine, 'edge': mine - px,
                            'won': won, 'ret': (1 / cost if won else 0) - 1,
                            'rank_us': r['r' + us], 'rank_them': r['r' + them], 'team': r[us + 'n'], 'opp': r[them + 'n'],
                            'event': r['event']})
    return out


def band_rank(b):
    ranks = [x for x in (b['rank_us'], b['rank_them'])]
    worst = max(x if x else 999 for x in ranks)
    best = min(x if x else 999 for x in ranks)
    if worst <= 20:
        return '1 both top 20'
    if worst <= 50:
        return '2 both top 50'
    if best <= 50:
        return '3 one top 50, one below'
    if worst < 999:
        return '4 both ranked 51+'
    return '5 at least one unranked'


SPLITS = [
    ('rank level of the match', band_rank),
    ('we bet on', lambda b: '1 the better-ranked team' if (b['rank_us'] or 999) < (b['rank_them'] or 999)
     else ('2 the worse-ranked team' if (b['rank_us'] or 999) > (b['rank_them'] or 999) else '3 both unranked')),
    ('best of', lambda b: f'Bo{b["bo"]}'),
    ('map number', lambda b: f'map {b["n"]}'),
    ('tier (bo3.gg)', lambda b: {'s': '1 S', 'a': '2 A', 'b': '3 B', 'c': '4 C'}.get(b['tier'], b['tier'])),
    ('price paid for our side', lambda b: '1 under 35c (underdog)' if b['price'] < 0.35 else '2 35-50c' if b['price'] < 0.5
     else '3 50-65c' if b['price'] < 0.65 else '4 65c+ (favourite)'),
    ('how far the model is from the price', lambda b: '1 6-10c' if b['edge'] < 0.10 else '2 10-15c' if b['edge'] < 0.15
     else '3 15-25c' if b['edge'] < 0.25 else '4 25c+'),
    ('map', lambda b: b['map']),
    ('market volume', lambda b: '1 $20-50k' if b['vol'] < 50000 else '2 $50-200k' if b['vol'] < 200000 else '3 $200k+'),
]


def table(bets, title):
    print(f'\n{title}: {len(bets)} bets, won {np.mean([b["won"] for b in bets]):.0%}, '
          f'{np.mean([b["ret"] for b in bets]) * 100:+.1f}% a bet, ${sum(b["ret"] for b in bets):+.1f} at $1')
    for name, f in SPLITS:
        groups = {}
        for b in bets:
            groups.setdefault(f(b), []).append(b)
        cells = []
        for g in sorted(groups):
            s = groups[g]
            roi = np.mean([b['ret'] for b in s])
            se = np.std([b['ret'] for b in s]) / max(np.sqrt(len(s)), 1)
            cells.append(f'{g.split(" ", 1)[-1] if g[0].isdigit() and " " in g else g}: {len(s)} bets {roi * 100:+.0f}% '
                         f'(won {np.mean([b["won"] for b in s]):.0%} at {np.mean([b["price"] for b in s]) * 100:.0f}c, +-{se * 100:.0f})')
        print(f'  {name}:')
        for c in cells:
            print(f'      {c}')


def main():
    edge = float(sys.argv[1]) if len(sys.argv) > 1 else 0.06
    bets = collect(edge)
    json.dump(bets, open(os.path.join(CACHE, 'losers_bets.json'), 'w'))
    table(bets, f'ALL 12 WEEKS (edge {edge:.2f})')
    table([b for b in bets if b['day'] < '2026-11-02'], 'SEP-OCT (weeks 1-8)')
    table([b for b in bets if b['day'] >= '2026-11-02'], 'NOVEMBER (weeks 9-12)')
    worst = sorted(bets, key=lambda b: b['ret'])
    lost = [b for b in bets if not b['won']]
    print(f'\nlosing bets: {len(lost)}; the events with the most losing $:')
    ev = {}
    for b in bets:
        e = ev.setdefault(b['event'], [0, 0.0])
        e[0] += 1
        e[1] += b['ret']
    for name, (n, r) in sorted(ev.items(), key=lambda kv: kv[1][1])[:8]:
        print(f'    {name[:50]:50s} {n:3d} bets ${r:+.1f}')
    print('  the events with the most winning $:')
    for name, (n, r) in sorted(ev.items(), key=lambda kv: -kv[1][1])[:8]:
        print(f'    {name[:50]:50s} {n:3d} bets ${r:+.1f}')


if __name__ == '__main__':
    main()
