"""Does leaving out suspicious matches help the map-model bets? (owner, 30 Nov 2026)

    python sus.py [edge]      (default 0.06)

The bets are those of losers.py (strict forward test, map names only, $20k+ map markets, price 5 min before + 2c + fee).
Signs of a suspicious match, from Polymarket's own data (all 12 weeks):
  money for the level   the match market's volume against what is normal for the two teams' Valve ranks and the tier
                        (log volume fitted on log ranks + tier over every tied match; residual = how many times more)
  late one-sided move   the match price in the last 3 hours before the start (to 5 min before) moved 10+ points;
                        split into moved AGAINST the team we bet on, or TOWARD it
and the collector's own suspicion table (cs2_activity: score, big bets on the underdog), which starts on 4 Nov.
"""
import json
import math
import os
import sqlite3
import sys

import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
CACHE = os.path.join(HERE, 'cache')
sys.path.insert(0, HERE)
import edge as E  # noqa: E402
import losers as L  # noqa: E402
from compare import price_at  # noqa: E402

DB = os.path.expanduser('~/swifteye/oddsfeed.db')


def roi(s):
    if not s:
        return '  0 bets'
    r = np.array([b['ret'] for b in s])
    return f'{len(s):3d} bets {r.mean() * 100:+6.1f}% (+-{r.std() / math.sqrt(len(s)) * 100:.0f}) ${r.sum():+6.1f}'


def main():
    edge = float(sys.argv[1]) if len(sys.argv) > 1 else 0.06
    bets = L.collect(edge)
    maps = json.load(open(os.path.join(CACHE, 'maps.json')))
    first = {r['mid']: r for r in maps if r['n'] == 1}
    tied = E.tie(E.events(), [r for r in maps if r['day'] >= '2026-08-20'])
    ev = {}
    for e, mid, flip in tied:
        mw = [m for m in e['markets'] if m['type'] == 'moneyline' and m['tokens']]
        if mw and mid in first:
            ev[mid] = (e, mw[0], flip)
    # money for the level: log volume ~ log ranks + tier, over every tied match
    X, Y, keys = [], [], []
    for mid, (e, mw, flip) in ev.items():
        r = first[mid]
        ra, rb = r['ra'] or 400, r['rb'] or 400
        X.append([1, math.log(min(ra, rb)), math.log(max(ra, rb))] + [1.0 if r['tier'] == t else 0.0 for t in 'sab'])
        Y.append(math.log1p(mw['vol']))
        keys.append(mid)
    X, Y = np.array(X), np.array(Y)
    beta = np.linalg.lstsq(X, Y, rcond=None)[0]
    resid = dict(zip(keys, Y - X @ beta))
    # late move of the match price (team a's chance), 3 h -> 5 min before the start
    move = {}
    for mid, (e, mw, flip) in ev.items():
        f = os.path.join(CACHE, 'pm_prices', f"{mw['tokens'][0]}.json")
        if not os.path.exists(f):
            continue
        h = json.load(open(f))
        t0 = first[mid]['t']
        p1, _ = price_at(h, t0 - 300)
        p0, _ = price_at(h, t0 - 3 * 3600)
        if p1 is not None and p0 is not None:
            a1, a0 = ((1 - p1), (1 - p0)) if flip else (p1, p0)
            move[mid] = a1 - a0
    # the collector's suspicion table (from 4 Nov), by Polymarket event id
    db = sqlite3.connect('file:' + DB + '?mode=ro', uri=True, timeout=30)
    act = {str(r[0]): r[1:] for r in db.execute('SELECT event_id, score, big_dog, big_fav, big_share, volume FROM cs2_activity')}
    db.close()
    for b in bets:
        b['resid'] = resid.get(b['mid'])
        mv = move.get(b['mid'])
        b['move_us'] = None if mv is None else (mv if b['side_a'] else -mv)     # + = moved toward our team
        e = ev.get(b['mid'])
        a = act.get(str(e[0]['eid'])) if e else None
        b['sus_score'], b['big_dog'] = (a[0], a[1]) if a else (None, None)
    known = [b for b in bets if b['resid'] is not None]
    print(f'{len(bets)} bets (edge {edge:.2f}); with the match market tied: {len(known)}; with a late move: '
          f'{sum(1 for b in bets if b["move_us"] is not None)}; in the collector\'s suspicion table: '
          f'{sum(1 for b in bets if b["sus_score"] is not None)}')
    print(f'money for the level fitted on {len(Y)} matches: log volume = {beta[0]:.2f} {beta[1]:+.2f} log(best rank) '
          f'{beta[2]:+.2f} log(worst rank) + tier')
    periods = (('all 12 weeks', lambda b: True), ('Sep-Oct', lambda b: b['day'] < '2026-11-02'),
               ('November', lambda b: b['day'] >= '2026-11-02'))
    tests = [
        ('MONEY FOR THE LEVEL', [
            ('normal (under 2x the usual)', lambda b: b['resid'] is not None and b['resid'] < math.log(2)),
            ('2-4x the usual', lambda b: b['resid'] is not None and math.log(2) <= b['resid'] < math.log(4)),
            ('4x+ the usual (sus)', lambda b: b['resid'] is not None and b['resid'] >= math.log(4))]),
        ('LATE ONE-SIDED MOVE (match price, last 3 h)', [
            ('quiet (under 10 points)', lambda b: b['move_us'] is not None and abs(b['move_us']) < 0.10),
            ('moved 10+ TOWARD our team', lambda b: b['move_us'] is not None and b['move_us'] >= 0.10),
            ('moved 10+ AGAINST our team (sus)', lambda b: b['move_us'] is not None and b['move_us'] <= -0.10)]),
    ]
    for title, groups in tests:
        print(f'\n{title}')
        for lab, f in groups:
            print(f'  {lab:34s} ' + ' | '.join(f'{p}: {roi([b for b in bets if f(b) and sel(b)])}' for p, sel in periods))
    clean = lambda b: (b['resid'] is None or b['resid'] < math.log(4)) and (b['move_us'] is None or b['move_us'] > -0.10)
    print('\nLEAVING OUT both sus signs (4x+ money, or a 10+ point move against our team):')
    for lab, f in (('all bets', lambda b: True), ('clean only', clean), ('the sus ones', lambda b: not clean(b))):
        print(f'  {lab:34s} ' + ' | '.join(f'{p}: {roi([b for b in bets if f(b) and sel(b)])}' for p, sel in periods))
    flt = lambda b: b['price'] < 0.5 and not ((b['rank_us'] or 999) <= 50 and (b['rank_them'] or 999) <= 50)
    print('  with the underdog / not-both-top-50 filter:')
    for lab, f in (('filter', flt), ('filter + clean', lambda b: flt(b) and clean(b))):
        print(f'  {lab:34s} ' + ' | '.join(f'{p}: {roi([b for b in bets if f(b) and sel(b)])}' for p, sel in periods))
    nov = [b for b in bets if b['sus_score'] is not None]
    if nov:
        cut = float(np.median([b['sus_score'] for b in nov]))
        print(f'\nTHE COLLECTOR\'S SUSPICION SCORE (November bets in its table, median score {cut:.0f}):')
        for lab, f in (('score under the median', lambda b: b['sus_score'] < cut), ('score at or above the median', lambda b: b['sus_score'] >= cut),
                       ('big bets on the underdog: none', lambda b: not b['big_dog']), ('big bets on the underdog: some', lambda b: b['big_dog'])):
            print(f'  {lab:34s} {roi([b for b in nov if f(b)])}')


if __name__ == '__main__':
    main()
