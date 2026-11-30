"""Does the map model know anything Polymarket's map price does not? (29 Nov 2026)

    python edge.py      -> cache/edge.json + report

Every Polymarket CS2 event since 25 Aug (pm_hist.py + pm_fetch.py) is tied to its bo3.gg match (start within 6 h, team
names); each "Map N Winner" market to map N. Market probability = the minute price 1 minute before the map began.
Fitted on maps before 16 Nov, judged on 16-29 Nov:
  market            the price as it is
  market, rescaled  a * logit(price)                     (is the market over- or under-confident?)
  market + model    a * logit(price) + b * logit(model)  (does the model add anything?)
  market + parts    a * logit(price) + the model's parts (strength, VRS, pick, previous map, map pool, map form)
"""
import bisect
import calendar
import json
import os
import re
import sys
import time

import numpy as np
from scipy.optimize import minimize
from scipy.special import expit, logit

HERE = os.path.dirname(os.path.abspath(__file__))
CACHE = os.path.join(HERE, 'cache')
sys.path.insert(0, HERE)
from compare import sim, price_at  # noqa: E402

TEST_FROM = '2026-11-16'
TIE_FROM = '2026-06-20'      # events tied to bo3.gg matches from this day


def events():
    ev = {}
    for f in ('pm_hist_events.jsonl', 'pm_events.jsonl'):
        p = os.path.join(CACHE, f)
        if os.path.exists(p):
            for line in open(p):
                if line.strip():
                    e = json.loads(line)
                    ev.setdefault(str(e['eid']), e)
    return list(ev.values())


def tie(evs, maps):
    """[(event, bo3 match id, flip)]: flip = Polymarket's first outcome is bo3's second team."""
    matches = sorted({(r['mstart'], r['mid'], r['an'], r['bn']) for r in maps})
    starts = [m[0] for m in matches]
    out, used = [], {}
    for e in evs:
        mw = [m for m in e['markets'] if m['type'] == 'moneyline' and len(m['outcomes']) == 2]
        if not mw or not mw[0].get('start'):
            continue
        st = calendar.timegm(time.strptime(mw[0]['start'][:19], '%Y-%m-%d %H:%M:%S'))
        x, y = mw[0]['outcomes']
        lo, hi = bisect.bisect_left(starts, st - 6 * 3600), bisect.bisect_right(starts, st + 6 * 3600)
        best = None
        for ms, mid, an, bn in matches[lo:hi]:
            s1, s2 = min(sim(x, an), sim(y, bn)), min(sim(x, bn), sim(y, an))
            s, flip = (s1, False) if s1 >= s2 else (s2, True)
            s -= abs(ms - st) / 86400
            if best is None or s > best[0]:
                best = (s, mid, flip)
        if best and best[0] >= 0.6:
            if best[1] in used and used[best[1]][0] >= best[0]:
                continue
            used[best[1]] = (best[0], e, best[2])
    return [(e, mid, flip) for mid, (s, e, flip) in used.items()]


def build():
    maps = json.load(open(os.path.join(CACHE, 'maps.json')))
    P = {r['gid']: r for r in json.load(open(os.path.join(CACHE, 'preds.json')))['maps']}
    SP = json.load(open(os.path.join(CACHE, 'strength_preds.json')))
    by_match = {}
    for r in maps:
        by_match.setdefault(r['mid'], {})[r['n']] = r
    evs = events()
    tied = tie(evs, [r for r in maps if r['day'] >= TIE_FROM])
    rows = []
    for e, mid, flip in tied:
        mw = [m for m in e['markets'] if m['type'] == 'moneyline'][0]
        for m in e['markets']:
            g = re.match(r'Map (\d) Winner', m['title'])
            if not g or not m['tokens'] or len(m['outcomes']) != 2:
                continue
            r = by_match[mid].get(int(g.group(1)))
            if not r or r['gid'] not in P or 'p_walk' not in P[r['gid']]:
                continue
            f = os.path.join(CACHE, 'pm_prices', f"{m['tokens'][0]}.json")
            if not os.path.exists(f):
                continue
            hist = json.load(open(f))
            px, age = price_at(hist, r['t'] - 60) if hist else (None, None)
            if px is None:
                continue
            res = m['prices']
            if len(res) == 2 and max(res) > 0.9 and ((res[0] > 0.5) != flip) != (r['win'] == 1):
                continue                                   # Polymarket and bo3.gg disagree on the winner: skip
            # the match-winner price at the same moment, for reference
            pm_match = None
            fm = os.path.join(CACHE, 'pm_prices', f"{mw['tokens'][0]}.json") if mw['tokens'] else None
            if fm and os.path.exists(fm):
                hm = json.load(open(fm))
                pmx, _ = price_at(hm, r['t'] - 60) if hm else (None, None)
                if pmx is not None:
                    pm_match = (1 - pmx) if flip else pmx
            q = P[r['gid']]
            sp = SP.get(str(r['gid']), {})
            rows.append({'gid': r['gid'], 'day': r['day'], 'n': r['n'], 'map': r['map'], 'tier': r['tier'],
                         'a': r['an'], 'b': r['bn'], 'win': r['win'], 'pm': (1 - px) if flip else px, 'age': age,
                         'pm_match': pm_match, 'vol': m['vol'], 'cid': m.get('cid'), 'tok': m['tokens'][0], 'flip': flip,
                         't': r['t'], 'p_walk': q['p_walk'], 'z_str': q['z_walk'],
                         'vrs': q['vrs'], 'pick': q['pick'], 'prev': q['prev'], 'comfort': q['comfort'],
                         'd_de': sp.get('d_de', 0.0), 'd_th': sp.get('d_th', 0.0)})
    json.dump(rows, open(os.path.join(CACHE, 'edge.json'), 'w'))
    return rows


def fit(X, y, l2=0.5):
    Xa, ya = np.vstack([X, -X]), np.concatenate([y, 1 - y])

    def f(w):
        z = Xa @ w
        return -(np.sum(ya * z - np.logaddexp(0, z)) - 0.5 * l2 * w @ w), -(Xa.T @ (ya - expit(z)) - l2 * w)
    return minimize(f, np.r_[1.0, np.zeros(X.shape[1] - 1)], jac=True, method='L-BFGS-B').x


def ll(p, y):
    p = np.clip(p, 1e-4, 1 - 1e-4)
    return -(y * np.log(p) + (1 - y) * np.log(1 - p))


def main():
    rows = build()
    for r in rows:
        r['zm'] = float(logit(min(max(r['pm'], 0.01), 0.99)))
        r['zmod'] = float(logit(min(max(r['p_walk'], 1e-3), 1 - 1e-3)))
    tr = [r for r in rows if r['day'] < TEST_FROM]
    te = [r for r in rows if r['day'] >= TEST_FROM]
    print(f'Polymarket map prices tied to bo3.gg maps: {len(rows)} (train {len(tr)}: {min(r["day"] for r in tr)} .. 15 Nov; '
          f'test {len(te)}: 16 .. 29 Nov)')
    yt = np.array([r['win'] for r in te], dtype=float)
    ytr = np.array([r['win'] for r in tr], dtype=float)
    base_te = ll(np.array([r['pm'] for r in te]), yt)
    print(f'  market as it is:       train {ll(np.array([r["pm"] for r in tr]), ytr).mean():.4f}   test {base_te.mean():.4f}'
          f'   (model alone: train {ll(np.array([r["p_walk"] for r in tr]), ytr).mean():.4f}, '
          f'test {ll(np.array([r["p_walk"] for r in te]), yt).mean():.4f})')
    specs = {'market, rescaled': ['zm'], 'market + model': ['zm', 'zmod'],
             'market + parts': ['zm', 'z_str', 'vrs', 'pick', 'prev', 'comfort', 'd_de']}
    rng = np.random.default_rng(1)
    for name, cols in specs.items():
        X = np.array([[r[c] for c in cols] for r in tr])
        w = fit(X, ytr)
        Xt = np.array([[r[c] for c in cols] for r in te])
        lt = ll(expit(Xt @ w), yt)
        d = lt - base_te
        boots = [d[rng.integers(0, len(d), len(d))].mean() for _ in range(2000)]
        print(f'  {name:22s} train {ll(expit(X @ w), ytr).mean():.4f}   test {lt.mean():.4f}  '
              f'(vs market {d.mean():+.4f}, 90% range {np.percentile(boots, 5):+.4f} .. {np.percentile(boots, 95):+.4f})  '
              f'w ' + ' '.join(f'{c} {v:+.3f}' for c, v in zip(cols, w)))
    # fresh prices only (traded within 30 min of the map), where the market price is real
    for lab, sel in (('price under 30 min old', lambda r: r['age'] is not None and r['age'] <= 1800),
                     ('price older', lambda r: r['age'] is None or r['age'] > 1800)):
        s = [r for r in te if sel(r)]
        if s:
            ys = np.array([r['win'] for r in s], dtype=float)
            print(f'  test, {lab:24s} n {len(s):4d}: market {ll(np.array([r["pm"] for r in s]), ys).mean():.4f}, '
                  f'model {ll(np.array([r["p_walk"] for r in s]), ys).mean():.4f}')
    # betting on the test days with "market + model" (fitted on train): buy the side it prefers at price + 1c
    X = np.array([[r['zm'], r['zmod']] for r in tr])
    w = fit(X, ytr)
    print('  bets on the test days, market + model, buy at the price + 1c, hold:')
    for edge in (0.02, 0.04, 0.06):
        n, ret = 0, 0.0
        for r in te:
            p = expit(w[0] * r['zm'] + w[1] * r['zmod'])
            for side in (1, 0):
                q, cost = (p, r['pm'] + 0.01) if side else (1 - p, 1 - r['pm'] + 0.01)
                if q - cost >= edge and 0.05 <= cost <= 0.95:
                    n += 1
                    ret += (1 / cost if (r['win'] == 1) == (side == 1) else 0) - 1
        print(f'    edge {edge:.2f}: {n:4d} bets, {ret / max(n, 1) * 100:+.1f}% a bet')


if __name__ == '__main__':
    main()
