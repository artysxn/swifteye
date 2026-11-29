"""The map model against Polymarket's own map-winner prices on the test days (29 Nov 2026).

    python compare.py      -> cache/compare.json + report

Polymarket events come from the collector (17-29 Nov; pm_fetch.py). Each event is matched to a bo3.gg match by start time
(within 6 h) and team names; each "Map N Winner" market to that match's map N. Market probability = the minute price
(CLOB prices-history) just before the map began (1 minute before bo3.gg's map start), so the market already knows the
veto, the side and the earlier maps, like the model. Also kept: the price before the match began (map 1's start).
"""
import bisect
import calendar
import difflib
import json
import os
import re
import sys
import time

import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
CACHE = os.path.join(HERE, 'cache')
STOP = {'team', 'esports', 'esport', 'gaming', 'gg', 'club', 'the', 'e', 'sports', 'cs', 'cs2'}


def norm(s):
    w = re.findall(r'[a-z0-9]+', (s or '').lower())
    k = [x for x in w if x not in STOP]
    return ''.join(k or w)


def sim(x, y):
    a, b = norm(x), norm(y)
    if not a or not b:
        return 0.0
    if a == b:
        return 1.0
    if len(a) >= 3 and len(b) >= 3 and (a in b or b in a):
        return 0.9
    return difflib.SequenceMatcher(None, a, b).ratio()


def price_at(hist, t):
    """Last minute price at or before t, and its age in seconds."""
    ts = [h[0] for h in hist]
    i = bisect.bisect_right(ts, t) - 1
    if i < 0:
        return None, None
    return hist[i][1], t - hist[i][0]


def main():
    maps = json.load(open(os.path.join(CACHE, 'maps.json')))
    preds = {r['gid']: r for r in json.load(open(os.path.join(CACHE, 'preds.json')))['maps']}
    by_match = {}
    for r in maps:
        by_match.setdefault(r['mid'], {})[r['n']] = r
    matches = sorted({(r['mstart'], r['mid'], r['an'], r['bn']) for r in maps if r['day'] >= '2026-11-15'})
    starts = [m[0] for m in matches]
    evs = [json.loads(l) for l in open(os.path.join(CACHE, 'pm_events.jsonl')) if l.strip()]
    out, unmatched, used = [], 0, {}
    for e in evs:
        mw = [m for m in e['markets'] if m['type'] == 'moneyline']
        st = None
        if mw and mw[0].get('start'):
            st = calendar.timegm(time.strptime(mw[0]['start'][:19], '%Y-%m-%d %H:%M:%S'))
        elif e.get('start_ms'):
            st = e['start_ms'] // 1000
        if not st or not mw or len(mw[0]['outcomes']) != 2:
            unmatched += 1
            continue
        x, y = mw[0]['outcomes']
        lo, hi = bisect.bisect_left(starts, st - 6 * 3600), bisect.bisect_right(starts, st + 6 * 3600)
        best = None
        for ms, mid, an, bn in matches[lo:hi]:
            s1 = min(sim(x, an), sim(y, bn))
            s2 = min(sim(x, bn), sim(y, an))
            s, flip = (s1, False) if s1 >= s2 else (s2, True)
            s -= abs(ms - st) / 86400          # prefer the closer start
            if best is None or s > best[0]:
                best = (s, mid, flip)
        if not best or best[0] < 0.6:
            unmatched += 1
            continue
        _, mid, flip = best
        if mid in used:                      # two events on one match: keep the better name match
            unmatched += 1
            continue
        used[mid] = e['eid']
        for m in e['markets']:
            g = re.match(r'Map (\d) Winner', m['title'])
            if not g or not m['tokens'] or len(m['outcomes']) != 2:
                continue
            r = by_match[mid].get(int(g.group(1)))
            if not r or r['gid'] not in preds:
                continue
            f = os.path.join(CACHE, 'pm_prices', f"{m['tokens'][0]}.json")
            if not os.path.exists(f):
                continue
            hist = json.load(open(f))
            if not hist:
                continue
            # token 0 = outcome 0 = x; a = bo3's first team; x is a unless flipped
            px, age = price_at(hist, r['t'] - 60)
            first = by_match[mid].get(1)
            pp, age_pre = price_at(hist, (first['t'] if first else r['t']) - 60)
            if px is None:
                continue
            pa = (1 - px) if flip else px
            ppa = None if pp is None else ((1 - pp) if flip else pp)
            # the market's own result must agree with bo3.gg's winner
            res = m['prices']
            agree = None
            if len(res) == 2 and max(res) > 0.9:
                x_won = res[0] > 0.5
                agree = (x_won != flip) == (r['win'] == 1)
            P = preds[r['gid']]
            out.append({'gid': r['gid'], 'mid': mid, 'eid': e['eid'], 'n': r['n'], 'day': r['day'], 'map': r['map'],
                        'a': r['an'], 'b': r['bn'], 'pm_x': x, 'flip': flip, 'win': r['win'], 'tier': r['tier'],
                        'pm': pa, 'pm_age': age, 'pm_pre': ppa, 'pm_pre_age': age_pre, 'vol': m['vol'],
                        'agree': agree, 'p_walk': P.get('p_walk'), 'p_frozen': P.get('p_frozen'),
                        'p_str_walk': P.get('p_str_walk')})
    json.dump(out, open(os.path.join(CACHE, 'compare.json'), 'w'))
    print(f'events {len(evs)}, matched {len(used)}, unmatched {unmatched}; map markets matched {len(out)}; '
          f'result disagreements {sum(1 for o in out if o["agree"] is False)}')
    report(out)


def ll(p, y):
    p = np.clip(np.asarray(p, dtype=float), 1e-4, 1 - 1e-4)
    return float(-np.mean(y * np.log(p) + (1 - y) * np.log(1 - p)))


def report(out):
    ok = [o for o in out if o['agree'] is not False and o['p_walk'] is not None]
    y = np.array([o['win'] for o in ok], dtype=float)
    print(f'\nmaps with a Polymarket price and a model price: {len(ok)} (17-29 Nov)')
    for name, key in (('Polymarket, 1 min before the map', 'pm'), ('model, live (walk-forward)', 'p_walk'),
                      ('model, frozen at 16 Nov', 'p_frozen'), ('strength score alone', 'p_str_walk')):
        p = np.array([o[key] for o in ok], dtype=float)
        print(f'  {name:36s} logloss {ll(p, y):.4f}  brier {np.mean((p - y) ** 2):.4f}  '
              f'picks the winner {np.mean((p > 0.5) == (y == 1)):.3f}')
    pre = [o for o in ok if o['pm_pre'] is not None]
    yp = np.array([o['win'] for o in pre], dtype=float)
    print(f'  {"Polymarket before the match (" + str(len(pre)) + ")":36s} logloss '
          f'{ll([o["pm_pre"] for o in pre], yp):.4f}  (model on the same maps {ll([o["p_walk"] for o in pre], yp):.4f})')
    # blend: does the model add anything to the market?
    from scipy.special import logit, expit
    zm = logit(np.clip([o['pm'] for o in ok], 1e-3, 1 - 1e-3))
    zs = logit(np.clip([o['p_walk'] for o in ok], 1e-3, 1 - 1e-3))
    for wgt in (0.0, 0.1, 0.2, 0.3, 0.5):
        print(f'  blend {wgt:.1f} model + {1 - wgt:.1f} market (logit): logloss {ll(expit((1 - wgt) * zm + wgt * zs), y):.4f}')
    # by tier and by map number
    for lab, f in (('tier s/a', lambda o: o['tier'] in ('s', 'a')), ('tier b', lambda o: o['tier'] == 'b'),
                   ('tier c', lambda o: o['tier'] == 'c'), ('map 1', lambda o: o['n'] == 1), ('map 2', lambda o: o['n'] == 2),
                   ('volume < $5k', lambda o: o['vol'] < 5000), ('volume >= $5k', lambda o: o['vol'] >= 5000)):
        s = [o for o in ok if f(o)]
        if not s:
            continue
        ys = np.array([o['win'] for o in s], dtype=float)
        print(f'  {lab:14s} n {len(s):4d}  market {ll([o["pm"] for o in s], ys):.4f} / {np.mean((np.array([o["pm"] for o in s]) > .5) == (ys == 1)):.3f}'
              f'   model {ll([o["p_walk"] for o in s], ys):.4f} / {np.mean((np.array([o["p_walk"] for o in s]) > .5) == (ys == 1)):.3f}')
    # betting where the model disagrees: buy the side the model prefers at the market price + 1c
    print('\n  bets where model - market >= edge (buy at market + 1c, $1 a bet, hold to the result):')
    for key in ('p_walk', 'p_frozen'):
        for edge in (0.03, 0.05, 0.08, 0.12):
            n = stake = ret = 0
            for o in ok:
                for side in (1, 0):
                    pm = o['pm'] if side else 1 - o['pm']
                    pmod = o[key] if side else 1 - o[key]
                    cost = pm + 0.01
                    if pmod - cost >= edge and 0.05 <= cost <= 0.95:
                        won = (o['win'] == 1) == (side == 1)
                        n += 1
                        stake += 1
                        ret += (1 / cost if won else 0) - 1
            print(f'    {key:9s} edge {edge:.2f}: {n:4d} bets, return {ret / max(stake, 1) * 100:+.1f}% a bet')


if __name__ == '__main__':
    main()
