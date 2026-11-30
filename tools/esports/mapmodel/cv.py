"""Train on 10 weeks, test on the other 2, every combination (owner, 30 Nov 2026).

    python cv.py

12 full weeks, Mon 7 Sep - Sun 29 Nov 2026. For each of the 66 ways to hold out 2 weeks:
  - the model's second layer (sides model: strength score from the actual start side, Valve points, map pool depth,
    start side, pick, pistol and round rates by side) is fitted on every map of the 10 training weeks;
  - the blend a * logit(Polymarket) + b * logit(model) is fitted on the Polymarket-priced maps of the training weeks;
  - the 2 test weeks are scored: Brier of model / Polymarket / blend on maps with a Polymarket price 5 min before the
    match (decider sides unknown, as then), and bets on $20k+ markets at that price + 1c + fee where the model or the
    blend is ahead by the edge.
The strength score itself is always walk-forward (only results before each map), in every fold.
Pooled view: each map's chance = the average over the 11 folds that held its week out; every map counted once.
"""
import itertools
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
from scores import metrics  # noqa: E402

FEE = 0.05
SLIP = float(os.environ.get('SLIP', '0.01'))     # paid above the minute price (liquid markets: trades sit ~2c from it)
START = S.epoch('2026-09-07')
WEEKS = 12
EDGES = (0.03, 0.06, 0.10)


def week(t):
    return int((t - START) // (7 * S.DAY))


def bets(rows, prob, edge):
    n, ret = 0, 0.0
    for o, q in zip(rows, prob):
        for side in (1, 0):
            mine, px = (q, o['pm']) if side else (1 - q, 1 - o['pm'])
            if mine - (px + SLIP) < edge:
                continue
            cost = px + SLIP + FEE * px * (1 - px)
            if 0.05 <= cost <= 0.95:
                n += 1
                ret += (1 / cost if (o['win'] == 1) == (side == 1) else 0) - 1
    return n, ret


def main():
    D = S.Data()
    SP = json.load(open(os.path.join(CACHE, 'strength_preds.json')))
    SF = {int(k): v for k, v in json.load(open(os.path.join(CACHE, 'sides.json'))).items()}
    cols = json.load(open(os.path.join(CACHE, 'sides_model.json')))['cols']
    allmaps = []
    for r, f in MD.features(D, SP):
        if r['gid'] not in SF:
            continue
        x = dict(SF[r['gid']])
        x['vrs'], x['comfort'] = f['vrs'], f['comfort']
        allmaps.append((r, x))
    tr_pool = [(r, x) for r, x in allmaps if 0 <= week(r['t']) < WEEKS]
    X_all = np.array([[x[c] for c in cols] for r, x in tr_pool])
    y_all = np.array([r['win'] for r, x in tr_pool], dtype=float)
    wk_all = np.array([week(r['t']) for r, x in tr_pool])
    # Polymarket-priced maps (5 min before the match) with the features as known then (decider sides unknown)
    vp = {o['gid']: o for o in json.load(open(os.path.join(CACHE, 'vs_pm.json')))}
    pmrows = []
    for r, x in allmaps:
        o = vp.get(r['gid'])
        if not o or not (0 <= week(r['t']) < WEEKS):
            continue
        xx = dict(x)
        if xx['pick'] == 0:
            xx['z_side'] = float(logit(min(max(SP[str(r['gid'])]['walk_neutral'], 1e-4), 1 - 1e-4)))
            for k in ('start', 'pist1', 'pist13', 'half1', 'half2'):
                xx[k] = 0.0
        pmrows.append({'gid': r['gid'], 'w': week(r['t']), 'win': r['win'], 'pm': o['pm'], 'vol': o['vol'],
                       'x': [xx[c] for c in cols]})
    print(f'{len(tr_pool)} maps in the 12 weeks (second layer); {len(pmrows)} with a Polymarket price 5 min before the '
          f'match; liquid ($20k+): {sum(1 for o in pmrows if o["vol"] >= 20000)}')
    print('maps with a price per week: ' + ' '.join(str(sum(1 for o in pmrows if o['w'] == k)) for k in range(WEEKS)))
    folds = []
    sums = {o['gid']: {'model': [], 'blend': []} for o in pmrows}
    for test in itertools.combinations(range(WEEKS), 2):
        trm = ~np.isin(wk_all, test)
        w2 = I.fit(X_all[trm], y_all[trm], l2=1.0)
        tr = [o for o in pmrows if o['w'] not in test]
        te = [o for o in pmrows if o['w'] in test]
        pm_tr = np.array([o['pm'] for o in tr])
        mod_tr = expit(np.array([o['x'] for o in tr]) @ w2)
        zb_tr = np.column_stack([logit(np.clip(pm_tr, .01, .99)), logit(np.clip(mod_tr, 1e-3, 1 - 1e-3))])
        wb = I.fit(zb_tr, np.array([o['win'] for o in tr], dtype=float), l2=0.5)
        mod = expit(np.array([o['x'] for o in te]) @ w2)
        pm = np.array([o['pm'] for o in te])
        blend = expit(np.column_stack([logit(np.clip(pm, .01, .99)), logit(np.clip(mod, 1e-3, 1 - 1e-3))]) @ wb)
        y = np.array([o['win'] for o in te], dtype=float)
        for o, a, b in zip(te, mod, blend):
            sums[o['gid']]['model'].append(float(a))
            sums[o['gid']]['blend'].append(float(b))
        liq = [k for k, o in enumerate(te) if o['vol'] >= 20000]
        f = {'test': test, 'n': len(te), 'b_model': metrics(mod, y)['brier'], 'b_pm': metrics(pm, y)['brier'],
             'b_blend': metrics(blend, y)['brier'], 'wb': wb.tolist()}
        for e in EDGES:
            f[('model', e)] = bets([te[k] for k in liq], mod[liq], e)
            f[('blend', e)] = bets([te[k] for k in liq], blend[liq], e)
        folds.append(f)
    print(f'\n66 SPLITS (train 10 weeks, test 2): how often each beats Polymarket\'s Brier on the 2 test weeks')
    bm = np.array([f['b_model'] - f['b_pm'] for f in folds])
    bb = np.array([f['b_blend'] - f['b_pm'] for f in folds])
    print(f'  model alone better than Polymarket in {np.sum(bm < 0)} of 66 splits (average difference {bm.mean():+.4f})')
    print(f'  blend better than Polymarket in        {np.sum(bb < 0)} of 66 splits (average difference {bb.mean():+.4f}); '
          f'blend weights: Polymarket {np.mean([f["wb"][0] for f in folds]):.2f}, model {np.mean([f["wb"][1] for f in folds]):.2f}')
    print('  BETS on $20k+ markets per split (n bets, return a bet): how many splits made money, median and middle half')
    for who in ('model', 'blend'):
        for e in EDGES:
            ns = np.array([f[(who, e)][0] for f in folds])
            rs = np.array([f[(who, e)][1] / max(f[(who, e)][0], 1) for f in folds])
            pos = np.sum([f[(who, e)][1] > 0 for f in folds])
            print(f'    {who:5s} edge {e:.2f}: {ns.mean():5.0f} bets a split; made money in {pos:2d} of 66; return a bet median '
                  f'{np.median(rs) * 100:+.1f}%, middle half {np.percentile(rs, 25) * 100:+.1f}% .. {np.percentile(rs, 75) * 100:+.1f}%')
    # pooled: every map once, predicted only by folds that held its week out
    rows = [o for o in pmrows if sums[o['gid']]['model']]
    mod = np.array([np.mean(sums[o['gid']]['model']) for o in rows])
    bl = np.array([np.mean(sums[o['gid']]['blend']) for o in rows])
    pm = np.array([o['pm'] for o in rows])
    y = np.array([o['win'] for o in rows], dtype=float)
    print(f'\nPOOLED: every one of the {len(rows)} priced maps once, predicted only by models that never saw its week')
    print(f'  {"":12s} {"Brier":>7s} {"logloss":>8s} {"right":>6s}')
    for name, p in (('model', mod), ('Polymarket', pm), ('blend', bl)):
        m = metrics(p, y)
        print(f'  {name:12s} {m["brier"]:7.4f} {m["logloss"]:8.4f} {m["acc"]:6.1%}')
    liq = [k for k, o in enumerate(rows) if o['vol'] >= 20000]
    print(f'  bets on the {len(liq)} liquid maps ($20k+), price 5 min before + 1c + fee:')
    for who, p in (('model', mod), ('blend', bl)):
        for e in EDGES:
            n, r = bets([rows[k] for k in liq], p[liq], e)
            # spread of the return per bet: bootstrap over maps
            per = []
            rng = np.random.default_rng(0)
            idx = np.array(liq)
            for _ in range(400):
                s = rng.choice(idx, len(idx))
                nn, rr = bets([rows[k] for k in s], p[s], e)
                per.append(rr / max(nn, 1))
            print(f'    {who:5s} edge {e:.2f}: {n:4d} bets, {r / max(n, 1) * 100:+.1f}% a bet (${r:+.0f} at $1; '
                  f'90% range {np.percentile(per, 5) * 100:+.1f}% .. {np.percentile(per, 95) * 100:+.1f}%)')
    print('  by week (each predicted by the 11 splits that held it out): bets of the blend at 6c edge and the model at 6c')
    for k in range(WEEKS):
        ks = [i for i in liq if rows[i]['w'] == k]
        n1, r1 = bets([rows[i] for i in ks], bl[ks], 0.06)
        n2, r2 = bets([rows[i] for i in ks], mod[ks], 0.06)
        d0 = time_day(START + k * 7 * S.DAY)
        print(f'    week of {d0}: {len(ks):3d} liquid maps | blend {n1:3d} bets {r1 / max(n1, 1) * 100:+6.1f}% | '
              f'model {n2:3d} bets {r2 / max(n2, 1) * 100:+6.1f}%')


def time_day(t):
    import time
    return time.strftime('%d %b', time.gmtime(t))


def forward():
    """Strictest: each week predicted by layers fitted ONLY on what came before it (as a live bot would)."""
    D = S.Data()
    SP = json.load(open(os.path.join(CACHE, 'strength_preds.json')))
    SF = {int(k): v for k, v in json.load(open(os.path.join(CACHE, 'sides.json'))).items()}
    cols = json.load(open(os.path.join(CACHE, 'sides_model.json')))['cols']
    if os.environ.get('MAPONLY'):
        cols = ['zn', 'vrs', 'comfort']          # only the teams and the map names (no pick, no sides, no pistols)
    vp = {o['gid']: o for o in json.load(open(os.path.join(CACHE, 'vs_pm.json')))}
    allm = []
    for r, f in MD.features(D, SP):
        if r['gid'] not in SF or r['day'] < '2026-07-01':
            continue
        x = dict(SF[r['gid']])
        x['vrs'], x['comfort'] = f['vrs'], f['comfort']
        x['zn'] = float(logit(min(max(SP[str(r['gid'])]['walk_neutral'], 1e-4), 1 - 1e-4)))
        o = vp.get(r['gid'])
        xx = None
        if o:
            xx = dict(x)
            if xx['pick'] == 0:
                xx['z_side'] = float(logit(min(max(SP[str(r['gid'])]['walk_neutral'], 1e-4), 1 - 1e-4)))
                for k in ('start', 'pist1', 'pist13', 'half1', 'half2'):
                    xx[k] = 0.0
        allm.append({'t': r['t'], 'win': r['win'], 'x': [x[c] for c in cols], 'pm': o['pm'] if o else None,
                     'vol': o['vol'] if o else 0, 'xpm': [xx[c] for c in cols] if xx else None})
    res = {('model', e): [0, 0.0] for e in EDGES} | {('blend', e): [0, 0.0] for e in EDGES}
    pooled = {'model': [], 'pm': [], 'blend': [], 'y': []}
    print('\nFORWARD ONLY (each week: layers fitted on everything before it, from 1 Jul / 25 Aug):')
    for k in range(WEEKS):
        t0, t1 = START + k * 7 * S.DAY, START + (k + 1) * 7 * S.DAY
        tr = [m for m in allm if m['t'] < t0]
        w2 = I.fit(np.array([m['x'] for m in tr]), np.array([m['win'] for m in tr], dtype=float), l2=1.0)
        trp = [m for m in tr if m['pm'] is not None]
        mod_tr = expit(np.array([m['xpm'] for m in trp]) @ w2)
        wb = I.fit(np.column_stack([logit(np.clip([m['pm'] for m in trp], .01, .99)), logit(np.clip(mod_tr, 1e-3, 1 - 1e-3))]),
                   np.array([m['win'] for m in trp], dtype=float), l2=0.5)
        te = [m for m in allm if t0 <= m['t'] < t1 and m['pm'] is not None]
        mod = expit(np.array([m['xpm'] for m in te]) @ w2)
        pm = np.array([m['pm'] for m in te])
        bl = expit(np.column_stack([logit(np.clip(pm, .01, .99)), logit(np.clip(mod, 1e-3, 1 - 1e-3))]) @ wb)
        y = np.array([m['win'] for m in te], dtype=float)
        pooled['model'] += mod.tolist()
        pooled['pm'] += pm.tolist()
        pooled['blend'] += bl.tolist()
        pooled['y'] += y.tolist()
        liq = [i for i, m in enumerate(te) if m['vol'] >= 20000]
        line = []
        for who, p in (('model', mod), ('blend', bl)):
            for e in EDGES:
                n, r = bets([te[i] for i in liq], p[liq], e)
                res[(who, e)][0] += n
                res[(who, e)][1] += r
            n, r = bets([te[i] for i in liq], p[liq], 0.06)
            line.append(f'{who} {n:3d} bets {r / max(n, 1) * 100:+6.1f}%')
        mb, pb, bb = metrics(mod, y)['brier'], metrics(pm, y)['brier'], metrics(bl, y)['brier']
        print(f'  week of {time_day(t0)}: {len(te):3d} maps, Brier model {mb:.4f} / Polymarket {pb:.4f} / blend {bb:.4f} | '
              f'6c edge, liquid: ' + ' | '.join(line))
    y = np.array(pooled['y'])
    print(f'  all 12 weeks ({len(y)} maps):  ' + '   '.join(
        f'{n} Brier {metrics(np.array(pooled[k]), y)["brier"]:.4f} right {metrics(np.array(pooled[k]), y)["acc"]:.1%}'
        for n, k in (('model', 'model'), ('Polymarket', 'pm'), ('blend', 'blend'))))
    for who in ('model', 'blend'):
        print(f'  {who:5s} bets, liquid: ' + ' | '.join(
            f'edge {e:.2f}: {res[(who, e)][0]} bets {res[(who, e)][1] / max(res[(who, e)][0], 1) * 100:+.1f}% '
            f'(${res[(who, e)][1]:+.0f})' for e in EDGES))


if __name__ == '__main__':
    if '--forward' in sys.argv:
        forward()
    else:
        main()

