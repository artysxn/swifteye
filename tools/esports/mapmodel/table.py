"""The strength table: how good every active team is on every map, from the newest fit (29 Nov 2026).

    python table.py     -> out/strength_table.csv (every team with 10+ maps in 90 days or a VRS top-100 rank) + top 40

Columns: map win chance against an average VRS top-30 team, side unknown, nobody's pick (the full model: strength score
+ second layer); 'rounds' = the strength score itself (log-odds of a round against that reference team, x100) with the
CT / T split and the pistol win chance; maps = maps played in the last 90 days (all / per map).
"""
import csv
import json
import math
import os
import sys

import numpy as np
from scipy.special import expit, logit

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import strength as S  # noqa: E402

POOL = ['Ancient', 'Anubis', 'Cache', 'Dust2', 'Inferno', 'Mirage', 'Nuke']


def load():
    D = S.Data()
    x = np.array(json.load(open(os.path.join(S.CACHE, 'fit_latest.json'))))
    w = json.load(open(os.path.join(S.CACHE, 'preds.json')))['weights']
    return D, x, w


def team_info(D):
    """Latest name, Valve rank / points and recent maps of every team."""
    info = {}
    now = max(r['t'] for r in D.M)
    for r in D.M:
        for side in 'ab':
            tid = r[side]
            it = info.setdefault(tid, {'name': r[side + 'n'], 'rank': None, 'points': None, 'maps': {}, 'n90': 0, 'last': 0})
            it['name'] = r[side + 'n'] or it['name']
            if r['r' + side]:
                it['rank'], it['points'] = r['r' + side], r['p' + side]
            if r['t'] >= it['last']:
                it['last'] = r['t']
                it['rank_now'] = r['r' + side]
                it['points_now'] = r['p' + side]
            if now - r['t'] < 90 * S.DAY:
                it['n90'] += 1
                it['maps'][r['map']] = it['maps'].get(r['map'], 0) + 1
    return info


def main():
    D, x, w = load()
    th, de, c, pi, mu, nu, rho, kap, b = S.unpack(D, x)
    info = team_info(D)
    top = sorted([(it['rank_now'], tid) for tid, it in info.items() if it.get('rank_now')])[:30]
    ref = np.mean([th[D.tix[tid]] for _, tid in top])
    ref_pts = np.mean([info[tid]['points_now'] for _, tid in top])
    rows = []
    for tid, it in info.items():
        if it['n90'] < 10 and not (it.get('rank_now') and it['rank_now'] <= 100):
            continue
        i = D.tix[tid]
        rec = {'team': it['name'], 'vrs_rank': it.get('rank_now') or '', 'vrs_points': it.get('points_now') or '',
               'maps_90d': it['n90']}
        vrs = ((it.get('points_now') or 300) - ref_pts) / 400
        for mp in POOL + ['overall']:
            dm = de[i, D.mix[mp]] if mp != 'overall' else 0.0
            m = D.mix[mp] if mp != 'overall' else None
            base = th[i] + dm - ref
            sd = (mu[m] if m is not None else float(np.mean(mu[[D.mix[q] for q in POOL]]))) + c[i]
            nm = nu[m] if m is not None else 0.0
            p = S.race_prob(base, sd, kap * base + pi[i], nm, rho, 0)[0]
            pf = expit(w['z_str'] * logit(min(max(p, 1e-4), 1 - 1e-4)) + w['vrs'] * vrs)
            rec[mp] = round(100 * float(pf), 1)
            if mp != 'overall':
                rec[mp + '_maps'] = it['maps'].get(mp, 0)
        rec['rounds'] = round(100 * float(th[i] - ref), 1)
        rec['ct'] = round(100 * float(th[i] - ref + c[i]), 1)
        rec['t'] = round(100 * float(th[i] - ref - c[i]), 1)
        rec['pistol_pct'] = round(100 * float(expit(kap * (th[i] - ref) + pi[i])), 1)
        rows.append(rec)
    rows.sort(key=lambda r: -r['overall'])
    os.makedirs(os.path.join(HERE, 'out'), exist_ok=True)
    cols = ['team', 'vrs_rank', 'vrs_points', 'maps_90d', 'overall'] + POOL + ['rounds', 'ct', 't', 'pistol_pct'] + \
        [m + '_maps' for m in POOL]
    with open(os.path.join(HERE, 'out', 'strength_table.csv'), 'w', newline='') as f:
        wr = csv.DictWriter(f, fieldnames=cols)
        wr.writeheader()
        wr.writerows(rows)
    print(f'{len(rows)} teams -> out/strength_table.csv  (map win % against an average VRS top-30 team)')
    print(f'{"team":20s} {"VRS":>4s} {"all":>5s} ' + ' '.join(f'{m[:4]:>5s}' for m in POOL) + '  CT/T/pistol')
    for r in rows[:40]:
        print(f'{r["team"][:20]:20s} {str(r["vrs_rank"]):>4s} {r["overall"]:5.1f} '
              + ' '.join(f'{r[m]:5.1f}' if r[m + "_maps"] else '   - ' for m in POOL)
              + f'  {r["ct"]:+.0f}/{r["t"]:+.0f}/{r["pistol_pct"]:.0f}%')


if __name__ == '__main__':
    main()
