"""Player-rating features per map (29 Nov 2026, owner's idea 5), from bo3.gg player lines of earlier days only.

    python players.py      -> cache/player_features.json {gid: {feature: team a minus team b}}

Rating per player per map: the public approximation of HLTV 2.0 from KAST, kills, deaths, assists and ADR per round.
For the five players of each team on this map (the lineup, known before the map):
  p_rating   their average rating over their last 20 maps (any team)
  p_form     last 5 maps minus their last 30 (playing above / below their own average)
  p_map      their average on THIS map (last 90 days, 3+ maps) minus their average on all maps in the same 90 days
  p_cont     share of the five who played 3+ of the team's last 5 maps (roster continuity; stand-ins lower it)
"""
import json
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
CACHE = os.path.join(HERE, 'cache')
sys.path.insert(0, HERE)
import strength as S  # noqa: E402

KEYS = ['p_rating', 'p_form', 'p_map', 'p_cont']


def rating(k, d, a, adr, kast, rounds):
    if not rounds or k is None or d is None:
        return None
    kpr, dpr, apr = k / rounds, d / rounds, (a or 0) / rounds
    kast = kast if kast is not None else 70
    adr = adr if adr is not None else 75
    impact = 2.13 * kpr + 0.42 * apr - 0.41
    return 0.0073 * kast + 0.3591 * kpr - 0.5329 * dpr + 0.2372 * impact + 0.0032 * adr + 0.1587


def main():
    M = json.load(open(os.path.join(CACHE, 'maps.json')))
    lines = {}
    for l in open(os.path.join(CACHE, 'players.jsonl')):
        if l.strip():
            j = json.loads(l)
            lines[j['gid']] = j['p']
    ph = {}            # player -> [(t, map, rating)]
    th = {}            # team -> [(t, set of players)]
    out = {}
    j = 0
    for r in M:
        T = S.epoch(r['day'])
        while j < len(M) and M[j]['t'] < T:
            q = M[j]
            rows = lines.get(q['gid']) or []
            for team in (q['a'], q['b']):
                ps = {p[0] for p in rows if p[1] == team and p[0]}
                if ps:
                    th.setdefault(team, []).append((q['t'], ps))
            for p in rows:
                rt = rating(p[2], p[3], p[4], p[5], p[6], q['sa'] + q['sb'])
                if p[0] and rt is not None:
                    ph.setdefault(p[0], []).append((q['t'], q['map'], rt))
            j += 1
        rows = lines.get(r['gid'])
        if not rows:
            continue
        feats = {}
        for side, team in (('a', r['a']), ('b', r['b'])):
            lineup = [p[0] for p in rows if p[1] == team and p[0]]
            if len(lineup) < 4:
                feats = None
                break
            pr, pf, pmap = [], [], []
            for pl in lineup:
                h = ph.get(pl, [])
                if h:
                    pr.append(sum(x[2] for x in h[-20:]) / len(h[-20:]))
                if len(h) >= 10:
                    pf.append(sum(x[2] for x in h[-5:]) / 5 - sum(x[2] for x in h[-30:]) / len(h[-30:]))
                recent = [x for x in h if T - x[0] < 90 * S.DAY]
                on = [x[2] for x in recent if x[1] == r['map']]
                if len(on) >= 3 and recent:
                    pmap.append(sum(on) / len(on) - sum(x[2] for x in recent) / len(recent))
            last5 = th.get(team, [])[-5:]
            cont = sum(1 for pl in lineup if sum(pl in ps for _, ps in last5) >= 3) / len(lineup) if last5 else 0.0
            feats[side] = {'p_rating': sum(pr) / len(pr) if pr else 1.0, 'p_form': sum(pf) / len(pf) if pf else 0.0,
                           'p_map': sum(pmap) / len(pmap) if pmap else 0.0, 'p_cont': cont}
        if feats:
            out[r['gid']] = {k: feats['a'][k] - feats['b'][k] for k in KEYS}
    json.dump(out, open(os.path.join(CACHE, 'player_features.json'), 'w'))
    print(f'player features for {len(out)} maps (of {len(M)}); lines for {len(lines)} maps')


if __name__ == '__main__':
    main()
