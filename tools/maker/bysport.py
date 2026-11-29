"""Which sports / regions lose for the resting-orders bot? (owner, 28 Nov 2026: "Are there any other single sports or regions that
we should avoid according to the data from all 10+ days?")

Every closed trade of the bot's rules in INDEPENDENT sets of games, grouped by sport and region (from the league name):
  BT 17-23 Nov   backtest (backtest4 via btcheck.py --dump; walk-forward model calls)
  R 24-26 Nov    one-engine replay, simbatch 'sza' (base)
  R 26-27 night  one-engine replay, 'szn' (base)
  R 27 day       one-engine replay, 'd27dep' (base)
  R 27-28 night  one-engine replay, 'n28' (base)
and, not independent of those, the live paper copy F5 (26 Nov 06:37 - now) as a cross-check.
A group is a candidate to avoid only if it loses in total AND in most of the sets where it has 3+ trades.

  python -I tools/maker/bysport.py [--bt ~/swifteye/research/bt_base_1723.json] [--min 3]"""
import argparse
import collections
import json
import os
import sqlite3
import time

H = os.path.expanduser('~/swifteye')
T = lambda s: time.mktime(time.strptime(s, '%Y-%m-%d %H:%M')) * 1000


def region(sport, L, home):
    L = L or ''
    L0 = L.lower()
    h = home or ''
    if sport == 'hockey':
        if any(x in L for x in ('AHL', 'NHL', 'American Hockey', 'ECHL', 'OHL', 'WHL', 'QMJHL')):
            return 'hockey: North America'
        if any(x in L0 for x in ('liiga', 'shl', 'allsvenskan', 'norway', 'denmark', 'mestis')):
            return 'hockey: Nordic'
        if any(x in L0 for x in ('khl', 'vhl', 'mhl', 'kontinental')):
            return 'hockey: KHL / Russia'
        return 'hockey: central Europe & other'
    if sport == 'basketball':
        if L in ('NCAAB', 'NCAA') or 'ncaa' in L0 or 'college' in L0:
            return 'basketball: US college'
        if 'nba' in L0.replace('nbb', '') and 'nbl' not in L0:
            return 'basketball: NBA'
        if 'euroleague' in L0 or 'eurocup' in L0:
            return 'basketball: Euroleague / EuroCup'
        if any(x in L0 for x in ('wc 2027', 'fiba', 'world cup', 'world championship')):
            return 'basketball: FIBA qualifiers ' + ('Americas' if 'americ' in L0 else 'Asia' if 'asia' in L0 else 'Europe' if 'europ' in L0 else '?')
        if any(x in L0 for x in ('brazil', 'nbb', 'mexico', 'lnbp', 'argentina', 'chile', 'puerto', 'venezuela', 'colombia', 'dominican')):
            return 'basketball: Latin America'
        if any(x in L0 for x in ('australia', 'nbl', 'china', 'cba', 'japan', 'b.league', 'korea', 'kbl', 'philippin')):
            return 'basketball: Asia / Oceania'
        return 'basketball: Europe domestic & other'
    if sport == 'tennis':
        lvl = ('ITF' if any(x in L for x in ('ITF', 'M15', 'M25', 'W15', 'W35', 'W50', 'W75', 'W100', 'World Tennis'))
               else 'Challenger / 125' if ('Challenger' in L or '125' in L) else 'ATP / WTA' if any(x in L for x in ('ATP', 'WTA')) else 'level unknown')
        return f'tennis: {lvl} {"doubles" if "/" in h else "singles"}'
    if sport in ('cs2', 'valorant', 'dota2', 'lol'):
        w = set(L0.replace('/', ' ').replace(':', ' ').replace('-', ' ').split())
        if any(x in L0 for x in ('major', 'blast', 'iem', 'esl pro', 'dreamleague', 'the international')) or {'masters', 'champions'} & w:
            t = 'top events'
        elif any(x in L0 for x in ('south america', 'gamers club', 'brazil', 'latam', 'argentina')):
            t = 'South America'
        elif any(x in L0 for x in ('nodwin', 'asia', 'india', 'china', 'pacific', 'japan', 'korea', 'oceania')) or 'sea' in w:
            t = 'Asia / Pacific'
        else:
            t = 'Europe & other tier 2-3'
        return f'{sport}: {t}'
    return sport


def chunked(b, a, z):
    """Closed trades of a simbatch base, each counted in the chunk where it was ENTERED (the chunks' closing tails overlap)."""
    L = (T(z) - T(a)) / 4
    out = []
    for k in range(4):
        lo, hi = T(a) + k * L, T(a) + (k + 1) * L
        p = f'{H}/simbatch/{b}/chunk{k}/simvar/{b}/base/journal.jsonl'
        if not os.path.exists(p):
            continue
        for l in open(p):
            r = json.loads(l)
            if r.get('kind') == 'close':
                e = r['t'] - 1000 * r.get('held_s', 0)
                if lo <= e < hi:
                    out.append((e, r['g'], r['pnl'], r.get('shares', 0)))
    return out


def live(folder, a):
    out = []
    for l in open(f'{H}/{folder}/journal.jsonl'):
        try:
            r = json.loads(l)
        except Exception:
            continue
        if r.get('kind') == 'close':
            e = r['t'] - 1000 * r.get('held_s', 0)
            if e >= T(a):
                out.append((e, r['g'], r['pnl'], r.get('shares', 0)))
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--bt', default=os.path.join(H, 'research', 'bt_base_1723.json'))
    ap.add_argument('--min', type=int, default=3)
    ap.add_argument('--out')
    a = ap.parse_args()
    db = sqlite3.connect('file:' + H + '/oddsfeed.db?mode=ro', uri=True, timeout=30)
    info = {}

    def grp(g):
        if g not in info:
            r = db.execute('SELECT sport, league, home FROM matches WHERE id = ?', (int(g),)).fetchone()
            info[g] = region(*r) if r else '?'
        return info[g]
    S = []
    if os.path.exists(os.path.expanduser(a.bt)):
        S.append(('BT 17-23', [(t[0], t[1], t[2], t[3]) for t in json.load(open(os.path.expanduser(a.bt)))]))
    S += [('R 24-26', chunked('sza', '2026-11-24 18:37', '2026-11-26 17:26')), ('R 26-27 n', chunked('szn', '2026-11-26 20:00', '2026-11-27 06:00')),
          ('R 27 day', chunked('d27dep', '2026-11-27 07:00', '2026-11-27 17:30')), ('R 27-28 n', chunked('n28', '2026-11-27 17:30', '2026-11-28 06:30'))]
    S = [(n, cs) for n, cs in S if cs]
    X = ('live F5', live('maker_f5', '2026-11-26 06:37'))
    lines = []
    say = lambda s='': (lines.append(s), print(s))
    say('sets: ' + ' | '.join(f'{n}: {len(cs)} trades ${sum(c[2] for c in cs):+.2f}' for n, cs in S) + f' || cross-check {X[0]}: {len(X[1])} trades ${sum(c[2] for c in X[1]):+.2f}')
    say(f'cents a share (trades) per set; a set counts as a loss / win only with {a.min}+ trades; total $ over the independent sets')
    agg = collections.defaultdict(lambda: collections.defaultdict(lambda: [0.0, 0, 0.0]))
    night = collections.defaultdict(lambda: [0.0, 0, 0.0, 0.0, 0, 0.0])
    for n, cs in S + [X]:
        for e, g, p, sh in cs:
            k = grp(g)
            agg[k][n][0] += p
            agg[k][n][1] += 1
            agg[k][n][2] += sh
            if n != X[0]:
                hr = time.localtime(e / 1000).tm_hour
                j = 0 if hr < 8 else 3
                night[k][j] += p
                night[k][j + 1] += 1
                night[k][j + 2] += sh
    rows = []
    for k, d in agg.items():
        tot = sum(d[n][0] for n, _ in S if n in d)
        cnt = sum(d[n][1] for n, _ in S if n in d)
        sh = sum(d[n][2] for n, _ in S if n in d)
        neg = sum(1 for n, _ in S if n in d and d[n][1] >= a.min and d[n][0] < 0)
        pos = sum(1 for n, _ in S if n in d and d[n][1] >= a.min and d[n][0] > 0)
        rows.append((tot, k, d, cnt, sh, neg, pos))
    rows.sort()
    hdr = f'{"group":38s} | ' + ' | '.join(f'{n:>15s}' for n, _ in S) + f' | {"total":>8s} {"n":>4s} {"c/sh":>6s} | lose/win sets | {X[0]:>15s} | night 00-08 / rest'
    say(hdr)
    for tot, k, d, cnt, sh, neg, pos in rows:
        if cnt < a.min:
            continue
        cells = [(f'{100 * d[n][0] / max(d[n][2], 1e-9):+6.1f}c ({d[n][1]:3d})' if n in d and d[n][1] else f'{"-":>15s}') for n, _ in S]
        xd = d.get(X[0])
        xc = f'{xd[0]:+7.2f} ({xd[1]:3d})' if xd and xd[1] else f'{"-":>15s}'
        nn = night[k]
        nc = (f'{100 * nn[0] / nn[2]:+5.1f}c ({nn[1]}) / ' if nn[1] else '- / ') + (f'{100 * nn[3] / nn[5]:+5.1f}c ({nn[4]})' if nn[4] else '-')
        flag = '  << AVOID?' if tot < 0 and neg >= 2 and neg > pos else ''
        say(f'{k:38s} | ' + ' | '.join(f'{c:>15s}' for c in cells) + f' | {tot:+8.2f} {cnt:4d} {100 * tot / max(sh, 1e-9):+6.1f} | {neg} / {pos}{"":9s} | {xc:>15s} | {nc}{flag}')
    if a.out:
        open(os.path.expanduser(a.out), 'w').write('\n'.join(lines) + '\n')


if __name__ == '__main__':
    main()
