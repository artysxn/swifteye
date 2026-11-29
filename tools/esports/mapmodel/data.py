"""One clean row per CS2 map played, from the team table's cache (tools/esports/teamtable/out).

    python data.py      -> cache/maps.json

Each row (team a = the match's first-listed team, b = the second):
  gid, mid, n (map number in the match), map, t (map start, epoch s), bo, tier, event
  a, b, an, bn (bo3.gg team ids and names), win (1 = a won), sa, sb (rounds)
  halves: [[side of a ('CT'/'T'), rounds a, rounds b, overtime], ...] in order; [] when not recorded or not adding up
  pistols: [[round, side of a, a won], ...]
  start: a's starting side or None; picker: 'a' / 'b' / None (maps 1-2 of a Bo3, 1-4 of a Bo5: the team that started T,
         because the picker's opponent chooses the side and nearly always takes CT; deciders and Bo1s have none)
  ra, rb: Valve ranks (VRS) of a and b in the newest monthly list dated before the match, None = not ranked
  pa, pb: their Valve points in that list (cache/vrs/standings_*.md, fetched from Valve's GitHub repository)
"""
import bisect
import calendar
import csv
import glob
import json
import os
import time

HERE = os.path.dirname(os.path.abspath(__file__))
TT = os.path.join(HERE, '..', 'teamtable', 'out')
MAPS = {'de_dust2': 'Dust2', 'de_ancient': 'Ancient', 'de_mirage': 'Mirage', 'de_nuke': 'Nuke', 'de_cache': 'Cache',
        'de_inferno': 'Inferno', 'de_anubis': 'Anubis', 'de_train': 'Train', 'de_overpass': 'Overpass', 'de_vertigo': 'Vertigo'}


def ts(s):
    return calendar.timegm(time.strptime(s[:19], '%Y-%m-%dT%H:%M:%S'))


def norm(s):
    return ''.join(ch for ch in (s or '').lower() if ch.isalnum())


def standings():
    """{snapshot date: [(rank, points, name)]} from cache/vrs (Valve's monthly global lists)."""
    out = {}
    for f in sorted(glob.glob(os.path.join(HERE, 'cache', 'vrs', 'standings_*.md'))):
        d = os.path.basename(f)[10:20].replace('_', '-')
        rows = []
        for line in open(f, encoding='utf-8'):
            c = [x.strip() for x in line.split('|')]
            if len(c) > 4 and c[1].isdigit():
                rows.append((int(c[1]), int(c[2]), c[3]))
        if rows:
            out[d] = rows
    return out


def load_matches():
    """bo3.gg matches from the team table's cache and from this folder's older-history cache (hist_fetch.py)."""
    ms, G = {}, {}
    for root in (os.path.join(HERE, 'cache', 'bo3'), os.path.join(TT, 'cache')):
        for f in sorted(glob.glob(os.path.join(root, 'matches', '*.json'))):
            for m in json.load(open(f)):
                ms[m['id']] = m                 # the team table's copy wins (read last)
        gf = os.path.join(root, 'games.jsonl')
        if os.path.exists(gf):
            for line in open(gf):
                j = json.loads(line)
                G[j['id']] = j
    return sorted(ms.values(), key=lambda m: m['start']), G


def main():
    teams = json.load(open(os.path.join(TT, 'teams.json')))
    table = standings()
    snaps = sorted(table)
    rank = {}
    for tm in teams['teams']:
        for r in tm['results']:
            s = r['vrs_snapshot']
            if tm['bo3_id'] and r.get('own_vrs'):
                rank.setdefault((tm['bo3_id'], s), []).append(r['own_vrs'])
            if r.get('opponent_id') and r.get('opponent_vrs'):
                rank.setdefault((r['opponent_id'], s), []).append(r['opponent_vrs'])
    rank = {k: min(v) for k, v in rank.items()}
    matches, G = load_matches()
    # Valve name -> bo3 id, for the lists the team table did not tie to bo3.gg (older months): the team table's own
    # roster names first, then the names bo3.gg uses for each team id
    by_name = {}
    for tm in teams['teams']:
        if tm['bo3_id']:
            by_name.setdefault(norm(tm['name']), tm['bo3_id'])
    seen_names = {}
    for m in matches:
        for tid, nm in ((m['t1'], m.get('t1name')), (m['t2'], m.get('t2name'))):
            if tid and nm:
                seen_names.setdefault(norm(nm), {}).setdefault(tid, 0)
                seen_names[norm(nm)][tid] += 1
    for nm, ids in seen_names.items():
        if nm not in by_name:
            by_name[nm] = max(ids, key=ids.get)
    named = 0
    for s, rows in table.items():
        for rk, pt, nm in rows:
            tid = by_name.get(norm(nm))
            if tid and (tid, s) not in rank:
                rank[(tid, s)] = rk
                named += 1
    points = {s: {rk: pt for rk, pt, nm in rows} for s, rows in table.items()}
    print(f'Valve lists {snaps[0]} .. {snaps[-1]}; ranks tied by name for older lists: {named}')
    lookup = {}
    for (tid, s), rk in rank.items():
        if s in points and rk in points[s]:
            lookup.setdefault(str(tid), {})[s] = points[s][rk]
    os.makedirs(os.path.join(HERE, 'cache'), exist_ok=True)
    json.dump({'snapshots': snaps, 'points': lookup}, open(os.path.join(HERE, 'cache', 'vrs_points.json'), 'w'))

    def snap(day):
        i = bisect.bisect_left(snaps, day) - 1          # newest list dated before the match day
        return snaps[i] if i >= 0 else None

    def vrs(team, day):
        s = snap(day)
        return rank.get((team, s)) if s else None

    def pts(team, day):
        s = snap(day)
        rk = rank.get((team, s)) if s else None
        return points.get(s, {}).get(rk) if rk else None

    out = []
    for m in matches:
        if m.get('status') == 'finished':
            a, b = m['t1'], m['t2']
            mstart = ts(m['start'])
            for g in m.get('games') or []:
                if g.get('status') != 'finished' or not g.get('map') or g.get('wid') not in (a, b):
                    continue
                t = ts(g['begin']) if g.get('begin') else mstart + 3600 * (g['n'] - 1)
                awin = 1 if g['wid'] == a else 0
                sa, sb = (g['ws'], g['ls']) if awin else (g['ls'], g['ws'])
                names = {norm(g.get('wn')): g['wid'], norm(g.get('ln')): g['lid']}
                halves, pistols = [], []
                j = G.get(g['id'])
                if j and j.get('halves'):
                    ok = True
                    for h in sorted(j['halves'], key=lambda h: h['o']):
                        w_id = names.get(norm(h['wn']))
                        l_id = names.get(norm(h['ln']))
                        if w_id is None and l_id is not None:
                            w_id = a if l_id == b else b
                        if w_id is None:
                            ok = False
                            break
                        ws = h['ws']
                        other = 'T' if ws == 'CT' else 'CT'
                        if w_id == a:
                            halves.append([ws, h['w'], h['l'], bool(h['ot'])])
                        else:
                            halves.append([other, h['l'], h['w'], bool(h['ot'])])
                    if ok and (sum(x[1] for x in halves), sum(x[2] for x in halves)) != (sa, sb):
                        ok = False
                    if ok and len(halves) >= 2 and halves[0][0] == halves[1][0]:
                        ok = False
                    if not ok:
                        halves = []
                    else:
                        for p in j.get('pistols') or []:
                            w_id = names.get(norm(p['wn']))
                            if w_id is None:
                                continue
                            side_w = p['ws']
                            side_a = side_w if w_id == a else ('T' if side_w == 'CT' else 'CT')
                            pistols.append([p['r'], side_a, 1 if w_id == a else 0])
                start = halves[0][0] if halves else None
                picker = None
                picked = (m['bo'] == 3 and g['n'] <= 2) or (m['bo'] == 5 and g['n'] <= 4) or m['bo'] == 2
                if picked and start:
                    picker = 'a' if start == 'T' else 'b'
                day = time.strftime('%Y-%m-%d', time.gmtime(t))
                raw = g['map'].lower()
                mp = MAPS.get(raw) or MAPS.get('de_' + raw) or g['map']
                out.append({'gid': g['id'], 'mid': m['id'], 'n': g['n'], 'map': mp, 't': t,
                            'day': day, 'bo': m['bo'], 'tier': m.get('tier'), 'event': m.get('event'),
                            'a': a, 'b': b, 'an': m.get('t1name'), 'bn': m.get('t2name'), 'win': awin, 'sa': sa, 'sb': sb,
                            'halves': halves, 'pistols': pistols, 'start': start, 'picker': picker,
                            'ra': vrs(a, day), 'rb': vrs(b, day), 'pa': pts(a, day), 'pb': pts(b, day),
                            'mstart': mstart, 't1': 1})
    out.sort(key=lambda r: (r['t'], r['mid'], r['n']))
    os.makedirs(os.path.join(HERE, 'cache'), exist_ok=True)
    json.dump(out, open(os.path.join(HERE, 'cache', 'maps.json'), 'w'))
    nh = sum(1 for r in out if r['halves'])
    print(f'{len(out)} maps, {nh} with halves, {sum(1 for r in out if r["pistols"])} with pistols, '
          f'{sum(1 for r in out if r["picker"])} with a known picker; '
          f'ranked: both {sum(1 for r in out if r["ra"] and r["rb"])}, one {sum(1 for r in out if bool(r["ra"]) != bool(r["rb"]))}')
    print('from', out[0]['day'], 'to', out[-1]['day'])


if __name__ == '__main__':
    main()
