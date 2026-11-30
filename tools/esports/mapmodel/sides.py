"""Starting side, pick and pistol / side round rates in the map model (owner, 30 Nov 2026).

    python sides.py      -> cache/sides.json + the same 888-map score as mapknown.py, now knowing sides and pick

Known before the first real round of a map: the two teams, the map, who picked it (Bo3 maps 1-2: the team that starts T,
since the other team chose the side) and who starts CT or T (deciders: right after the knife round).
Per team, from earlier days only, recency-weighted (exp(-age / 90 days)), shrunk towards the average with a few
virtual rounds so small samples stay modest:
  pistol rate on CT and on T             (rounds 1 and 13)          overall and on this map
  round rate on CT and on T, pistols out                            overall and on this map
Paired the way the map is played: round 1 = a's pistol on its start side against b's on the other side, round 13 the
reverse; first half = a's rounds on its start side against b's on the other side, second half the reverse.
Features (logit differences, a minus b): pist1, pist13, half1, half2 (+ _m on this map); start (+1 a starts CT);
pick (+1 a picked); z_side = the round model's map chance from the actual start side (deciders included).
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

TAU = 90 * S.DAY
K_PIST = 8          # virtual pistols at the average
K_ROUND = 40        # virtual rounds at the average
POOL = ['Ancient', 'Anubis', 'Cache', 'Dust2', 'Inferno', 'Mirage', 'Nuke']


def lg(p):
    return math.log(p / (1 - p))


def make_rates(M):
    """rates(team, T, map) -> shrunk pistol / round rates on CT and T (overall and on the map), from events before T."""
    # events per team: (t, map, side 'CT'/'T', kind 'p' pistol / 'r' rounds, won, played)
    ev = {}
    for r in M:
        for k, (side, ra, rb, ot) in enumerate(r['halves']):
            if ot:
                continue
            pist = {p[0]: p for p in r['pistols']}
            p = pist.get(1 if k == 0 else 13)
            n, wa = ra + rb, ra
            if p is not None and p[1] == side and 0 <= wa - p[2] <= n - 1:
                other = 'T' if side == 'CT' else 'CT'
                ev.setdefault(r['a'], []).append((r['t'], r['map'], side, 'p', p[2], 1))
                ev.setdefault(r['b'], []).append((r['t'], r['map'], other, 'p', 1 - p[2], 1))
                n, wa = n - 1, wa - p[2]
            other = 'T' if side == 'CT' else 'CT'
            if n > 0:
                ev.setdefault(r['a'], []).append((r['t'], r['map'], side, 'r', wa, n))
                ev.setdefault(r['b'], []).append((r['t'], r['map'], other, 'r', n - wa, n))
    for t in ev:
        ev[t].sort()
    # global averages (for the shrinkage): CT pistol / round rates per map
    tot = {}
    for t, es in ev.items():
        for (tt, mp, side, kind, won, n) in es:
            for key in ((mp, side, kind), ('all', side, kind)):
                a = tot.setdefault(key, [0.0, 0.0])
                a[0] += won
                a[1] += n
    avg = {k: v[0] / v[1] for k, v in tot.items() if v[1] > 0}

    def rates(team, T, mp):
        """Shrunk pistol and round rates of a team on each side, overall and on map mp, from events before T."""
        acc = {}
        for (tt, m_, side, kind, won, n) in ev.get(team, ()):
            if tt >= T:
                break
            w = math.exp(-(T - tt) / TAU)
            for scope in ('all', m_):
                a = acc.setdefault((scope, side, kind), [0.0, 0.0])
                a[0] += w * won
                a[1] += w * n
        out = {}
        for side in ('CT', 'T'):
            for kind, K in (('p', K_PIST), ('r', K_ROUND)):
                base = avg.get(('all', side, kind), 0.5)
                a = acc.get(('all', side, kind), [0.0, 0.0])
                overall = (a[0] + K * base) / (a[1] + K)
                b = acc.get((mp, side, kind), [0.0, 0.0])
                mbase = overall + (avg.get((mp, side, kind), base) - base)      # team level, shifted by the map's side bias
                onmap = (b[0] + K * mbase) / (b[1] + K)
                out[(side, kind)] = overall
                out[(side, kind, 'm')] = onmap
        return out

    return rates, avg


def side_features(D, x, rates, a, b, mp, T, start, picker):
    """The features of a map from the teams, the map, the start side of a ('CT'/'T'/None) and the picker ('a'/'b'/None)."""
    f = {'start': 0.0, 'pick': {'a': 1.0, 'b': -1.0}.get(picker, 0.0)}
    ia, ib, m = D.tix[a], D.tix[b], D.mix[mp]
    s = (1 if start == 'CT' else -1) if start else 0
    p = S.map_prob(D, x, np.array([ia]), np.array([ib]), np.array([m]), np.array([s]))[0]
    f['z_side'] = float(logit(min(max(p, 1e-4), 1 - 1e-4)))
    for k in ('pist1', 'pist13', 'half1', 'half2', 'pist1_m', 'pist13_m', 'half1_m', 'half2_m'):
        f[k] = 0.0
    if start:
        f['start'] = 1.0 if start == 'CT' else -1.0
        ra, rb = rates(a, T, mp), rates(b, T, mp)
        s1, s2 = start, ('T' if start == 'CT' else 'CT')
        for suf, sel in (('', ()), ('_m', ('m',))):
            f['pist1' + suf] = lg(ra[(s1, 'p') + sel]) - lg(rb[(s2, 'p') + sel])
            f['pist13' + suf] = lg(ra[(s2, 'p') + sel]) - lg(rb[(s1, 'p') + sel])
            f['half1' + suf] = lg(ra[(s1, 'r') + sel]) - lg(rb[(s2, 'r') + sel])
            f['half2' + suf] = lg(ra[(s2, 'r') + sel]) - lg(rb[(s1, 'r') + sel])
    return f


BEST = ['z_side', 'vrs', 'comfort', 'start', 'pick', 'pist1', 'pist13', 'half1', 'half2']


def main():
    D = S.Data()
    M = D.M
    raw, avg = make_rates(M)
    memo = {}

    def rates(team, T, mp):
        if (team, T, mp) not in memo:
            memo[(team, T, mp)] = raw(team, T, mp)
        return memo[(team, T, mp)]
    F = np.load(os.path.join(CACHE, 'fits.npz'))
    days, XS = list(F['days']), F['x']
    feats = {}
    for r in M:
        if r['day'] < '2026-06-15':
            continue
        T = S.epoch(r['day'])
        if T not in days:
            continue
        feats[r['gid']] = side_features(D, XS[days.index(T)], rates, r['a'], r['b'], r['map'], T, r['start'], r['picker'])
    json.dump({str(k): v for k, v in feats.items()}, open(os.path.join(CACHE, 'sides.json'), 'w'))
    print(f'side / pistol features for {len(feats)} maps; start side known on '
          f'{sum(1 for v in feats.values() if v["start"])}; average CT pistol win {avg[("all", "CT", "p")]:.3f}, '
          f'CT round win {avg[("all", "CT", "r")]:.3f}')
    score(D, feats)


def score(D, SF):
    SP = json.load(open(os.path.join(CACHE, 'strength_preds.json')))
    rows = MD.features(D, SP)
    for r, f in rows:
        f['zn'] = float(logit(min(max(SP[str(r['gid'])]['walk_neutral'], 1e-4), 1 - 1e-4)))
        f.update(SF.get(r['gid'], {}))
    rows = [(r, f) for r, f in rows if 'z_side' in f]
    train = [(r, f) for r, f in rows if MD.TRAIN_FROM <= r['day'] < S.TEST_FROM]
    test = [(r, f) for r, f in rows if r['day'] >= S.TEST_FROM]
    ytr = np.array([r['win'] for r, _ in train], dtype=float)
    y = np.array([r['win'] for r, _ in test], dtype=float)
    variants = [
        ('teams + map (as before)', ['zn', 'vrs', 'comfort']),
        ('+ start side (round model)', ['z_side', 'vrs', 'comfort', 'start']),
        ('+ who picked', ['z_side', 'vrs', 'comfort', 'start', 'pick']),
        ('+ pistol rates by side', ['z_side', 'vrs', 'comfort', 'start', 'pick', 'pist1', 'pist13']),
        ('+ side round rates', ['z_side', 'vrs', 'comfort', 'start', 'pick', 'pist1', 'pist13', 'half1', 'half2']),
        ('+ the same on this map', ['z_side', 'vrs', 'comfort', 'start', 'pick', 'pist1', 'pist13', 'half1', 'half2',
                                    'pist1_m', 'pist13_m', 'half1_m', 'half2_m']),
    ]
    print(f'\nEVERY MAP 16-29 Nov ({len(y)}), live (refitted each morning); second layer fitted 1 Jul - 15 Nov ({len(train)})')
    print(f'  {"":28s} {"Brier":>7s} {"logloss":>8s} {"right":>6s}   weights of the new parts')
    best = None
    for name, cols in variants:
        w = I.fit(np.array([[f[c] for c in cols] for r, f in train]), ytr, l2=1.0)
        p = expit(np.array([[f[c] for c in cols] for r, f in test]) @ w)
        m = metrics(p, y)
        extra = ' '.join(f'{c} {v:+.3f}' for c, v in zip(cols, w) if c not in ('zn', 'z_side', 'vrs', 'comfort'))
        print(f'  {name:28s} {m["brier"]:7.4f} {m["logloss"]:8.4f} {m["acc"]:6.1%}   {extra}')
        best = (name, p, cols, w)
    wb = I.fit(np.array([[f[c] for c in BEST] for r, f in train]), ytr, l2=1.0)
    json.dump({'cols': BEST, 'w': wb.tolist()}, open(os.path.join(CACHE, 'sides_model.json'), 'w'))
    # calibration of the last variant + the 'teams + map' one
    for name, cols in (variants[0], variants[-1]):
        w = I.fit(np.array([[f[c] for c in cols] for r, f in train]), ytr, l2=1.0)
        p = expit(np.array([[f[c] for c in cols] for r, f in test]) @ w)
        fav = np.maximum(p, 1 - p)
        won = np.where(p >= 0.5, y, 1 - y)
        cells = []
        for lo, hi in ((0.5, 0.55), (0.55, 0.6), (0.6, 0.65), (0.65, 0.7), (0.7, 0.8), (0.8, 1.01)):
            k = (fav >= lo) & (fav < hi)
            if k.any():
                cells.append(f'{lo:.0%}-{min(hi, 1):.0%}: {k.sum()}, said {fav[k].mean():.0%} won {won[k].mean():.0%}')
        print(f'  calibration, {name}: ' + ' | '.join(cells) + f'  (favourites expected {fav.sum():.0f}, won {won.sum():.0f})')
    # deciders vs picked maps, and side known vs not
    w = I.fit(np.array([[f[c] for c in variants[-1][1]] for r, f in train]), ytr, l2=1.0)
    w0 = I.fit(np.array([[f[c] for c in variants[0][1]] for r, f in train]), ytr, l2=1.0)
    for lab, sel in (('picked maps', lambda r, f: f['pick'] != 0), ('deciders / Bo1 (side from the knife)', lambda r, f: f['pick'] == 0 and f['start'] != 0),
                     ('start side unknown (no round data)', lambda r, f: f['start'] == 0)):
        s = [(r, f) for r, f in test if sel(r, f)]
        if not s:
            continue
        ys = np.array([r['win'] for r, _ in s], dtype=float)
        a = metrics(expit(np.array([[f[c] for c in variants[0][1]] for r, f in s]) @ w0), ys)
        b = metrics(expit(np.array([[f[c] for c in variants[-1][1]] for r, f in s]) @ w), ys)
        print(f'  {lab:38s} {len(s):3d} maps: teams + map {a["brier"]:.4f} / {a["acc"]:.0%}  ->  with sides + pick + pistols {b["brier"]:.4f} / {b["acc"]:.0%}')


if __name__ == '__main__':
    main()
