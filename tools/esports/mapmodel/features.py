"""Extra pre-map features for every map (29 Nov 2026, owner's ideas 1 and 6), from maps of earlier days only.

    python features.py      -> cache/features.json  {gid: {feature: value for team a minus team b}}

Per team, over its last 15 maps (unranked = 300 Valve points):
  form          mean of (won - model's chance) over the last 10 maps: playing above / below what was expected
  rshare        mean round share over the last 10 maps, minus 0.5
  sos           mean Valve points of the opponents met (strength of schedule)                     / 400
  sos2          mean of those opponents' own sos (opponents' opponents)                            / 400
  disc          performance rating - own Valve points: perf = mean opponent points + 400 (W - L) / n / 400
  opp_disc      mean disc of the opponents met (were the previous opponents over- or under-ranked) / 400
  total         disc + opp_disc + (sos2 - sos) : the combined "rank discrepancy" score
  n30, n90, nall  log(1 + maps played in the last 30 / 90 days / ever)   (games played)
  rest          log(1 + days since the last map)
"""
import json
import math
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
CACHE = os.path.join(HERE, 'cache')
sys.path.insert(0, HERE)
import strength as S  # noqa: E402

KEYS = ['form', 'rshare', 'sos', 'sos2', 'disc', 'opp_disc', 'total', 'n30', 'n90', 'nall', 'rest']


def main():
    M = json.load(open(os.path.join(CACHE, 'maps.json')))
    P = {r['gid']: r for r in json.load(open(os.path.join(CACHE, 'preds.json')))['maps']}
    hist = {}          # team -> [(t, opp, won, round share, opp points, own points, p_model or None)]
    out = {}
    j = 0
    cache_day = {}

    def stats(team, T):
        key = (team, T)
        if key in cache_day:
            return cache_day[key]
        h = hist.get(team, [])
        last15 = h[-15:]
        last10 = h[-10:]
        res = {'n30': math.log1p(sum(1 for x in h if T - x[0] < 30 * S.DAY)),
               'n90': math.log1p(sum(1 for x in h if T - x[0] < 90 * S.DAY)),
               'nall': math.log1p(len(h)),
               'rest': math.log1p((T - h[-1][0]) / S.DAY) if h else math.log1p(60)}
        f = [x[2] - x[6] for x in last10 if x[6] is not None]
        res['form'] = sum(f) / len(f) if f else 0.0
        res['rshare'] = (sum(x[3] for x in last10) / len(last10) - 0.5) if last10 else 0.0
        if last15:
            opp_pts = [x[4] for x in last15]
            res['sos'] = (sum(opp_pts) / len(opp_pts) - 300) / 400
            wins = sum(x[2] for x in last15)
            perf = sum(opp_pts) / len(opp_pts) + 400 * (2 * wins - len(last15)) / len(last15)
            res['disc'] = (perf - last15[-1][5]) / 400
            res['_opps'] = [x[1] for x in last15]
        else:
            res['sos'], res['disc'], res['_opps'] = 0.0, 0.0, []
        cache_day[key] = res
        return res

    def second(team, T):
        s = stats(team, T)
        if 'sos2' not in s:
            opp = [stats(o, T) for o in s['_opps']]
            s['sos2'] = sum(o['sos'] for o in opp) / len(opp) if opp else 0.0
            s['opp_disc'] = sum(o['disc'] for o in opp) / len(opp) if opp else 0.0
            s['total'] = s['disc'] + s['opp_disc'] + (s['sos2'] - s['sos'])
        return s

    for r in M:
        T = S.epoch(r['day'])
        while j < len(M) and M[j]['t'] < T:
            q = M[j]
            pa, pb = q['pa'] or 300, q['pb'] or 300
            n = q['sa'] + q['sb']
            pq = P.get(q['gid'], {}).get('p_walk')
            hist.setdefault(q['a'], []).append((q['t'], q['b'], q['win'], q['sa'] / n if n else 0.5, pb, pa, pq))
            hist.setdefault(q['b'], []).append((q['t'], q['a'], 1 - q['win'], q['sb'] / n if n else 0.5, pa, pb,
                                                None if pq is None else 1 - pq))
            j += 1
        sa, sb = second(r['a'], T), second(r['b'], T)
        out[r['gid']] = {k: sa[k] - sb[k] for k in KEYS}
    json.dump(out, open(os.path.join(CACHE, 'features.json'), 'w'))
    print(f'features for {len(out)} maps: {KEYS}')


if __name__ == '__main__':
    main()
