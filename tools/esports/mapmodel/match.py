"""Match-winner probabilities from the map model, against bookmakers and Polymarket on the test days (29 Nov 2026).

    python match.py      -> cache/match_compare.json + report

P(team a wins the series) from the map model, map by map: maps 1-2 (Bo3) are the picked maps with their known sides;
the decider is the leftover map when it was played (known after the veto, before the match), otherwise the average
over the pool maps not picked; the "previous map" feature follows each branch of the series.
Bookmaker prices: the collector's records (17-29 Nov; table changes, market 1x2), each book's last price before map 1
began, without the margin (1/odds normalised), turned to team a by the book's own team names.
"""
import bisect
import json
import math
import os
import sqlite3
import sys

import numpy as np
from scipy.special import expit, logit

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import strength as S  # noqa: E402
from compare import sim  # noqa: E402

DB = os.path.expanduser('~/swifteye/oddsfeed.db')
POOL = ['Ancient', 'Anubis', 'Cache', 'Dust2', 'Inferno', 'Mirage', 'Nuke']


def main():
    D = S.Data()
    F = np.load(os.path.join(S.CACHE, 'fits.npz'))
    assert list(F['teams']) == D.teams and list(F['maps']) == D.maps, 'fits.npz is from another map table: rerun model.py'
    days, XS = list(F['days']), F['x']
    W = json.load(open(os.path.join(S.CACHE, 'preds.json')))
    w = W['weights']
    hist = {}
    for r in D.M:
        hist.setdefault(r['a'], []).append((r['t'], r['map']))
        hist.setdefault(r['b'], []).append((r['t'], r['map']))

    def comfort(team, mp, t):
        cut = S.epoch(time_day(t))
        return sum(math.exp(-(t - u) / (60 * S.DAY)) for u, m in hist.get(team, ())
                   if m == mp and u < cut and t - u < 120 * S.DAY)

    def p_map(x, r0, mp, picker, start, prev):
        ia, ib = D.tix[r0['a']], D.tix[r0['b']]
        known = (1 if start == 'CT' else -1) if (start and picker) else 0
        ps = S.map_prob(D, x, np.array([ia]), np.array([ib]), np.array([D.mix[mp]]), np.array([known]))[0]
        z = float(logit(min(max(ps, 1e-4), 1 - 1e-4)))
        pa, pb = r0['pa'] or 300, r0['pb'] or 300
        f = {'z_str': z, 'vrs': (pa - pb) / 400, 'pick': {'a': 1, 'b': -1}.get(picker, 0), 'prev': prev,
             'comfort': math.log((1 + comfort(r0['a'], mp, r0['t'])) / (1 + comfort(r0['b'], mp, r0['t']))), 'first': 1.0}
        return float(expit(sum(w[k] * f[k] for k in w)))

    by_match = {}
    for r in D.M:
        if r['day'] >= S.TEST_FROM:
            by_match.setdefault(r['mid'], []).append(r)
    res = {}
    for mid, rows in by_match.items():
        rows.sort(key=lambda r: r['n'])
        r0 = rows[0]
        bo = r0['bo']
        if bo not in (1, 3, 5) or rows[0]['n'] != 1:
            continue
        T = S.epoch(r0['day'])
        if T not in days:
            continue
        x = XS[days.index(T)]
        played = {r['n']: r for r in rows}
        cand = [m for m in POOL if m not in {r['map'] for r in rows}]

        def pk(k, prev):
            if k in played:
                r = played[k]
                return p_map(x, r0, r['map'], r['picker'], r['start'], prev)
            return float(np.mean([p_map(x, r0, m, None, None, prev) for m in cand])) if cand else 0.5

        need = bo // 2 + 1
        memo = {}

        def series(wa, wb, prev):
            if wa == need:
                return 1.0
            if wb == need:
                return 0.0
            key = (wa, wb, prev)
            if key not in memo:
                p = pk(wa + wb + 1, prev)
                memo[key] = p * series(wa + 1, wb, 1) + (1 - p) * series(wa, wb + 1, -1)
            return memo[key]
        wins_a = sum(r['win'] for r in rows)
        res[mid] = {'mid': mid, 'day': r0['day'], 'bo': bo, 'a': r0['an'], 'b': r0['bn'], 'tier': r0['tier'],
                    'p_model': series(0, 0, 0), 'win': 1 if wins_a > len(rows) - wins_a else 0, 't1': r0['t']}
    # bookmakers from the collector, for the matches tied to a Polymarket event (compare.py)
    comp = json.load(open(os.path.join(S.CACHE, 'compare.json')))
    eid_of = {}
    for o in comp:
        eid_of.setdefault(o['mid'], o['eid'])
    evs = {json.loads(l)['eid']: json.loads(l) for l in open(os.path.join(S.CACHE, 'pm_events.jsonl')) if l.strip()}
    db = sqlite3.connect('file:' + DB + '?mode=ro', uri=True, timeout=30)
    n_books = 0
    for mid, eid in eid_of.items():
        if mid not in res or eid not in evs:
            continue
        cm = evs[eid]['match_id']
        cut_ms = (res[mid]['t1'] - 60) * 1000
        names = {(bk, ev): (h, a) for bk, ev, h, a in
                 db.execute('SELECT book, book_event_id, home, away FROM book_events WHERE match_id=?', (cm,))}
        last = {}
        for bk, ev, oc, kind, price, ts in db.execute(
                "SELECT book, book_event_id, outcome, kind, new_price, ts_ms FROM changes WHERE match_id=? AND ts_ms<? "
                "AND market='1x2' ORDER BY ts_ms", (cm, cut_ms)):
            if kind in ('open', 'move', 'resume') and price and price > 1:
                last[(bk, ev, oc)] = (price, ts)
        books = {}
        for (bk, ev, oc), (price, ts) in last.items():
            if oc != 'home' or (bk, ev, 'away') not in last or (bk, ev) not in names:
                continue
            ph, pa_ = 1 / price, 1 / last[(bk, ev, 'away')][0]
            p_home = ph / (ph + pa_)
            h, aw = names[(bk, ev)]
            straight = sim(h, res[mid]['a']) + sim(aw, res[mid]['b'])
            swapped = sim(h, res[mid]['b']) + sim(aw, res[mid]['a'])
            if max(straight, swapped) < 1.2:
                continue
            p_a = p_home if straight >= swapped else 1 - p_home
            age = (cut_ms - max(ts, last[(bk, ev, 'away')][1])) / 3.6e6
            if age > 48:
                continue
            books.setdefault(bk, []).append(p_a)
        res[mid]['books'] = {bk: float(np.mean(v)) for bk, v in books.items()}
        n_books += bool(books)
    db.close()
    out = list(res.values())
    json.dump(out, open(os.path.join(S.CACHE, 'match_compare.json'), 'w'))
    report(out, n_books)


def time_day(t):
    import time
    return time.strftime('%Y-%m-%d', time.gmtime(t))


def ll(p, y):
    p = np.clip(np.asarray(p, dtype=float), 1e-4, 1 - 1e-4)
    return float(-np.mean(y * np.log(p) + (1 - y) * np.log(1 - p)))


def report(out, n_books):
    y = np.array([o['win'] for o in out], dtype=float)
    p = np.array([o['p_model'] for o in out])
    print(f'test matches 16-29 Nov: {len(out)}; model logloss {ll(p, y):.4f}, picks the winner {np.mean((p > .5) == (y == 1)):.3f}'
          f'; matches with bookmaker prices: {n_books}')
    for book in ('pinnacle', 'polymarket', 'kalshi', '1xbit', 'fonbet', 'betcity', 'thunderpick', 'unibet', 'marathon', 'olimp'):
        s = [o for o in out if book in o.get('books', {})]
        if len(s) < 20:
            continue
        ys = np.array([o['win'] for o in s], dtype=float)
        pb = np.array([o['books'][book] for o in s])
        pm = np.array([o['p_model'] for o in s])
        print(f'  {book:12s} n {len(s):4d}  book logloss {ll(pb, ys):.4f} / picks {np.mean((pb > .5) == (ys == 1)):.3f}'
              f'   model {ll(pm, ys):.4f} / {np.mean((pm > .5) == (ys == 1)):.3f}')
    s = [o for o in out if len(o.get('books', {})) >= 3]
    if s:
        ys = np.array([o['win'] for o in s], dtype=float)
        pb = np.array([float(np.median(list(o['books'].values()))) for o in s])
        pm = np.array([o['p_model'] for o in s])
        print(f'  {"median of books":12s} n {len(s):4d}  book logloss {ll(pb, ys):.4f} / picks {np.mean((pb > .5) == (ys == 1)):.3f}'
              f'   model {ll(pm, ys):.4f} / {np.mean((pm > .5) == (ys == 1)):.3f}')
        zb, zm = logit(np.clip(pb, 1e-3, 1 - 1e-3)), logit(np.clip(pm, 1e-3, 1 - 1e-3))
        for wgt in (0.1, 0.2, 0.3):
            print(f'    blend {wgt:.1f} model + {1 - wgt:.1f} books: logloss {ll(expit((1 - wgt) * zb + wgt * zm), ys):.4f}')


if __name__ == '__main__':
    main()
