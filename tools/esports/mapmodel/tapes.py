"""Real trades of Polymarket map markets, to see how old the "price" at map start really is (29 Nov 2026).

    python tapes.py      -> cache/tapes/<condition>.json  [[ts, price of outcome 0, size], ...], then the staleness check

Fetched for every thin map market (< $2k volume) tied to a map in edge.json, plus 300 bigger ones for comparison.
"""
import json
import os
import sys
from concurrent.futures import ThreadPoolExecutor

import numpy as np
from scipy.special import expit, logit

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import pm_fetch  # noqa: E402
from pm_fetch import get  # noqa: E402
import edge as E  # noqa: E402

TAPES = os.path.join(HERE, 'cache', 'tapes')


def tape(cid):
    f = os.path.join(TAPES, f'{cid}.json')
    if os.path.exists(f):
        return json.load(open(f))
    rows, cursor = [], ''
    for _ in range(20):
        j = get(f'https://data-api.polymarket.com/v2/trades?taker_only=false&condition={cid}&limit=1000'
                + (f'&cursor={cursor}' if cursor else ''))
        if not j:
            break
        for t in j.get('data') or []:
            p = float(t['price'])
            rows.append([int(t['timestamp']), p if int(t['outcome_index']) == 0 else 1 - p, float(t['size'])])
        cursor = (j.get('pagination') or {}).get('next_cursor') if (j.get('pagination') or {}).get('has_more') else ''
        if not cursor:
            break
    rows.sort()
    json.dump(rows, open(f, 'w'))
    return rows


def main():
    os.makedirs(TAPES, exist_ok=True)
    rows = json.load(open(os.path.join(HERE, 'cache', 'edge.json')))
    thin = [r for r in rows if r['vol'] < 2000 and r.get('cid')]
    rng = np.random.default_rng(3)
    big = [r for r in rows if r['vol'] >= 2000 and r.get('cid')]
    big = [big[i] for i in rng.choice(len(big), min(300, len(big)), replace=False)]
    todo = thin + big
    pm_fetch.GAP = 0.12
    with ThreadPoolExecutor(4) as ex:
        tapes = list(ex.map(lambda r: tape(r['cid']), todo))
    print(f'tapes: {len(thin)} thin markets, {len(big)} bigger ones')
    for lab, group, tp in (('thin (< $2k)', thin, tapes[:len(thin)]), ('bigger', big, tapes[len(thin):])):
        ages, same = [], []
        for r, tr in zip(group, tp):
            before = [t for t in tr if t[0] < r['t'] - 60]
            if not before:
                ages.append(np.inf)
                continue
            ages.append((r['t'] - 60 - before[-1][0]) / 60)
            last = before[-1][1]
            pm0 = (1 - r['pm']) if r['flip'] else r['pm']           # history price of outcome 0
            same.append(abs(last - pm0) < 0.0051)
        a = np.array(ages)
        print(f'  {lab:13s} n {len(a):4d}: last real trade before the map: median {np.median(a[np.isfinite(a)]):.0f} min ago; '
              f'none at all {np.mean(~np.isfinite(a)):.0%}; older than 1 h {np.mean(a > 60):.0%}; '
              f'history price = that last trade {np.mean(same):.0%}')
    # the edge test again, only where a real trade happened in the 30 minutes before the map
    for r, tr in zip(todo, tapes):
        before = [t for t in tr if t[0] < r['t'] - 60]
        r['trade_age'] = (r['t'] - 60 - before[-1][0]) / 60 if before else 1e9
    by = {r['gid']: r for r in todo}
    for r in rows:
        r['zm'] = float(logit(min(max(r['pm'], 0.01), 0.99)))
        r['zmod'] = float(logit(min(max(r['p_walk'], 1e-3), 1 - 1e-3)))
        if r['gid'] in by:
            r['trade_age'] = by[r['gid']]['trade_age']
    tr = [r for r in rows if r['day'] < E.TEST_FROM]
    X = np.array([[r['zm'], r['zmod']] for r in tr])
    w = E.fit(X, np.array([r['win'] for r in tr], dtype=float))
    print(f'  market + model weights (fit period): {w.round(3).tolist()}')
    for lab, f in (('thin, real trade <= 30 min before', lambda r: r['vol'] < 2000 and r.get('trade_age', 1e9) <= 30),
                   ('thin, last trade older / none', lambda r: r['vol'] < 2000 and r.get('trade_age', 1e9) > 30),
                   ('bigger sample, trade <= 30 min', lambda r: r['vol'] >= 2000 and r.get('trade_age', 1e9) <= 30),
                   ('bigger sample, older', lambda r: r['vol'] >= 2000 and 30 < r.get('trade_age', -1) < 1e9)):
        for per, sel in (('fit period', lambda r: r['day'] < E.TEST_FROM), ('test', lambda r: r['day'] >= E.TEST_FROM)):
            s = [r for r in rows if f(r) and sel(r)]
            if len(s) < 10:
                continue
            y = np.array([r['win'] for r in s], dtype=float)
            base = E.ll(np.array([r['pm'] for r in s]), y).mean()
            comb = E.ll(expit(np.array([[r['zm'], r['zmod']] for r in s]) @ w), y).mean()
            print(f'    {lab:36s} {per:10s} n {len(s):4d}: market {base:.4f}  market+model {comb:.4f}  gain {base - comb:+.4f}')


if __name__ == '__main__':
    main()
