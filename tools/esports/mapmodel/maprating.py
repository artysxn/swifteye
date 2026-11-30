"""Map ratings: how good each team is on each map, from its results on that map only (owner's design, 30 Nov 2026).

    python maprating.py            -> out/map_ratings.csv + top teams per map
    python maprating.py --test     -> also the walk-forward check: does it predict the test maps (16-29 Nov)?

Per map, every team that played it gets a rating (Elo scale: 400 points = 10 to 1):
  - each map it played counts as a win or a loss against that opponent, weighted by recency (exp(-age / 60 days));
  - the opponent's strength is the opponent's OWN rating on this map, blended with its Valve points only as far as the
    opponent has few maps there (VRS worth K_VRS maps of evidence); the team's own Valve points are never used for its
    own rating;
  - the opponent's rating is computed the same way from ITS opponents, and so on: the ratings are solved together
    until nothing moves (every generation of enemies' enemies counts);
  - one virtual draw against the team's own average opponent keeps an unbeaten record finite (24-0 is very high, not
    infinite).
No rating where a team has fewer than MIN_MAPS maps on the map in the last 120 days ('-').
Score (0-100) = chance to beat the average top-30 team on that map; rank = place among the teams rated on that map.
"""
import csv
import json
import math
import os
import sys
import time

import numpy as np
from scipy.optimize import minimize_scalar
from scipy.special import expit

HERE = os.path.dirname(os.path.abspath(__file__))
CACHE = os.path.join(HERE, 'cache')
sys.path.insert(0, HERE)
DAY = 86400
POOL = ['Ancient', 'Anubis', 'Cache', 'Dust2', 'Inferno', 'Mirage', 'Nuke']
TAU = 60 * DAY
K_VRS = 2.0
K_DRAW = 1.0
MIN_MAPS = 5
L10 = math.log(10) / 400


def vrs_scale(M):
    """Valve points -> Elo points: fitted on every map where both teams were ranked."""
    d = np.array([(r['pa'] - r['pb']) for r in M if r['pa'] and r['pb']], dtype=float)
    y = np.array([r['win'] for r in M if r['pa'] and r['pb']], dtype=float)
    f = lambda k: -np.mean(y * np.log(expit(L10 * k * d)) + (1 - y) * np.log(expit(-L10 * k * d)))
    return minimize_scalar(f, bounds=(0.01, 3), method='bounded').x


def latest_points(M, T):
    pts = {}
    for r in M:
        if r['t'] >= T:
            break
        for s in 'ab':
            pts[r[s]] = r['p' + s] or 300
    return pts


def rate(games, teams, v, T):
    """games: list of (i, j, i_won, t) on one map (team indices); v: VRS Elo of each team. Returns r, n (weighted maps)."""
    if not games:
        return {}, {}
    idx = {t: k for k, t in enumerate(teams)}
    gi = np.array([idx[g[0]] for g in games] + [idx[g[1]] for g in games])
    gj = np.array([idx[g[1]] for g in games] + [idx[g[0]] for g in games])
    y = np.array([g[2] for g in games] + [1 - g[2] for g in games], dtype=float)
    w = np.exp(-(T - np.array([g[3] for g in games] * 2, dtype=float)) / TAU)
    K = len(teams)
    n = np.bincount(gi, w, K)
    vv = np.array([v[t] for t in teams], dtype=float)
    r = vv.copy()
    for _ in range(300):
        s = (n * r + K_VRS * vv) / (n + K_VRS)                    # opponent strength: own map rating + a little VRS
        opp_avg = np.bincount(gi, w * s[gj], K) / np.maximum(n, 1e-9)
        e = expit(L10 * (r[gi] - s[gj]))
        f = np.bincount(gi, w * (y - e), K)
        h = np.bincount(gi, w * e * (1 - e), K) * L10
        ev = expit(L10 * (r - opp_avg))                           # one virtual draw against the own average opponent
        f += K_DRAW * (0.5 - ev)
        h += K_DRAW * ev * (1 - ev) * L10
        step = np.clip(f / np.maximum(h, 1e-9), -150, 150)
        r = r + 0.7 * step
        if np.max(np.abs(step)) < 0.01:
            break
    return {t: float(r[k]) for k, t in enumerate(teams)}, {t: float(n[k]) for k, t in enumerate(teams)}


def ratings_at(M, T, kappa, maps=POOL, window_days=200):
    """{map: {team: (rating, weighted maps)}} from every map played before T (and after T - window)."""
    pts = latest_points(M, T)
    v = {}
    out = {}
    for mp in maps + ['all']:
        games = [(r['a'], r['b'], r['win'], r['t']) for r in M
                 if r['t'] < T and T - r['t'] < window_days * DAY and (mp == 'all' or r['map'] == mp)]
        teams = sorted({g[0] for g in games} | {g[1] for g in games})
        for t in teams:
            v[t] = 1000 + kappa * (pts.get(t, 300) - 300)
        r, n = rate(games, teams, v, T)
        out[mp] = {t: (r[t], n[t]) for t in teams}
    return out


def table(M, kappa):
    T = max(r['t'] for r in M) + 1
    R = ratings_at(M, T, kappa)
    names, rank_now, played = {}, {}, {}
    for r in M:
        for s, o in (('a', 'b'), ('b', 'a')):
            names[r[s]] = r[s + 'n'] or names.get(r[s])
            rank_now[r[s]] = r['r' + s]
            if T - r['t'] < 120 * DAY:
                rec = played.setdefault((r[s], r['map']), [0, 0])
                won = (r['win'] == 1) == (s == 'a')
                rec[0 if won else 1] += 1
    top30 = sorted([t for t in rank_now if rank_now[t]], key=lambda t: rank_now[t])[:30]
    rows = []
    for t in names:
        rec_all = [played.get((t, mp), [0, 0]) for mp in POOL]
        total = sum(a + b for a, b in rec_all)
        if total < 10 and not (rank_now.get(t) and rank_now[t] <= 60):
            continue
        row = {'team': names[t], 'vrs_rank': rank_now.get(t) or ''}
        for mp in POOL + ['all']:
            if t not in R[mp]:
                continue
            ref = [R[mp][u][0] for u in top30 if u in R[mp]]
            ref = float(np.mean(ref)) if ref else 1500.0
            wl = played.get((t, mp), [0, 0]) if mp != 'all' else [sum(a for a, b in rec_all), sum(b for a, b in rec_all)]
            if mp != 'all' and wl[0] + wl[1] < MIN_MAPS:
                continue
            row[mp] = round(100 * float(expit(L10 * (R[mp][t][0] - ref))), 1)
            row[mp + '_rec'] = f'{wl[0]}-{wl[1]}'
            row[mp + '_elo'] = round(R[mp][t][0])
        rows.append(row)
    for mp in POOL + ['all']:
        rated = sorted([r for r in rows if mp in r], key=lambda r: -r[mp])
        for k, r in enumerate(rated, 1):
            r[mp + '_rank'] = k
        for r in rows:
            r.setdefault(mp + '_of', len(rated))
    rows.sort(key=lambda r: -(r.get('all') or 0))
    cols = ['team', 'vrs_rank']
    for mp in ['all'] + POOL:
        cols += [mp, mp + '_rank', mp + '_rec', mp + '_elo']
    os.makedirs(os.path.join(HERE, 'out'), exist_ok=True)
    with open(os.path.join(HERE, 'out', 'map_ratings.csv'), 'w', newline='') as f:
        wr = csv.DictWriter(f, fieldnames=cols, extrasaction='ignore')
        wr.writeheader()
        wr.writerows(rows)
    return rows


def main():
    M = json.load(open(os.path.join(CACHE, 'maps.json')))
    kappa = vrs_scale(M)
    print(f'Valve points -> Elo: x{kappa:.3f} (a 400-point Valve gap = {400 * kappa:.0f} Elo = '
          f'{expit(L10 * 400 * kappa):.0%} to win a map)')
    rows = table(M, kappa)
    print(f'{len(rows)} teams -> out/map_ratings.csv  (score = chance vs the average top-30 team on that map; '
          f'rank among rated teams; record last 120 days; "-" = fewer than {MIN_MAPS} maps)')
    hdr = f'{"team":18s} {"VRS":>4s} {"all":>5s} ' + ' '.join(f'{m[:7]:>14s}' for m in POOL)
    print(hdr)
    for r in rows[:30]:
        cells = []
        for mp in POOL:
            cells.append(f'{r[mp]:4.0f} #{r[mp + "_rank"]:<3d}{r[mp + "_rec"]:>6s}' if mp in r else f'{"-":>14s}')
        print(f'{r["team"][:18]:18s} {str(r["vrs_rank"]):>4s} {r.get("all", 0):5.1f} ' + ' '.join(cells))
    for mp in POOL:
        rated = sorted([r for r in rows if mp in r], key=lambda r: -r[mp])[:5]
        print(f'  best on {mp:8s}: ' + ', '.join(f'{r["team"]} (VRS {r["vrs_rank"] or "-"}, {r[mp + "_rec"]})' for r in rated))
    if '--test' in sys.argv:
        test(M, kappa)


def test(M, kappa):
    """Walk-forward: ratings recomputed at each day's start; P(a wins) from the map rating difference."""
    from scores import metrics
    out = {}
    days = sorted({r['day'] for r in M if r['day'] >= '2026-07-01'})
    t0 = time.time()
    for d in days:
        T = int(time.mktime(time.strptime(d, '%Y-%m-%d')) - time.timezone)
        T = int(__import__('calendar').timegm(time.strptime(d, '%Y-%m-%d')))
        R = ratings_at(M, T, kappa, window_days=200)
        pts = latest_points(M, T)
        for r in M:
            if r['day'] != d:
                continue
            ra = R[r['map']].get(r['a']) if r['map'] in R else None
            rb = R[r['map']].get(r['b']) if r['map'] in R else None
            # a team without maps here: its strength = its pooled rating ('all') or Valve points
            def strength(t, x):
                if x:
                    return (x[1] * x[0] + K_VRS * (1000 + kappa * (pts.get(t, 300) - 300))) / (x[1] + K_VRS)
                y = R['all'].get(t)
                return y[0] if y else 1000 + kappa * (pts.get(t, 300) - 300)
            out[r['gid']] = (strength(r['a'], ra), strength(r['b'], rb))
    print(f'walk-forward map ratings for {len(out)} maps in {time.time() - t0:.0f} s')
    json.dump({str(k): v for k, v in out.items()}, open(os.path.join(CACHE, 'maprating_wf.json'), 'w'))
    P = {r['gid']: r for r in json.load(open(os.path.join(CACHE, 'preds.json')))['maps']}
    te = [r for r in M if r['day'] >= '2026-11-16' and r['gid'] in out and r['gid'] in P and 'p_walk' in P[r['gid']]]
    y = [r['win'] for r in te]
    pr = [float(expit(L10 * (out[r['gid']][0] - out[r['gid']][1]))) for r in te]
    for name, p in (('map rating alone', pr), ('our model', [P[r['gid']]['p_walk'] for r in te])):
        m = metrics(p, y)
        print(f'  test 16-29 Nov, {name:18s} Brier {m["brier"]:.4f}  logloss {m["logloss"]:.4f}  right {m["acc"]:.1%}  (n {m["n"]})')


if __name__ == '__main__':
    main()
