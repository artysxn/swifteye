"""Idea #6 (27 Nov 2026): would resting orders on a game's OTHER Polymarket markets (map winners, map handicaps, totals) earn
like the ones on the match winner? First cut, no model: for every taker trade, the price move after it from the side of the
resting order it filled (a maker sold to a taker who bought; bought from one who sold), 1, 5 and 15 minutes later, by the
spread there at the time. The same measure on the match-winner market of the same games is the yardstick.

  python -I tools/maker/sister_markout.py [--days 3] [--games 120]

Books: pm_sister_quotes (extra markets, recorded since 21 Nov) and pm_quotes (match winner), read per match_id only.
Trades: Polymarket's public data-api, taker trades per market, cached in ~/swifteye/research/sister_trades/ (gzip asked for,
1 s between calls, so the line is barely touched). Trade timestamps are whole seconds and lag the book by ~3 s (see the Vision
notes), so the book 'at the trade' is the last quote 4 s before its timestamp."""
import argparse
import bisect
import collections
import gzip
import json
import os
import sqlite3
import time
import urllib.request

H = os.path.expanduser('~/swifteye')
CACHE = os.path.join(H, 'research', 'sister_trades')
HZ = (60, 300, 900)
LAG_MS = 4000
KINDS = ('child_moneyline', 'map_handicap', 'totals', 'spreads')


def fetch(url):
    r = urllib.request.Request(url, headers={'User-Agent': 'research-script/1.0', 'Accept-Encoding': 'gzip'})
    with urllib.request.urlopen(r, timeout=20) as f:
        b = f.read()
        if f.headers.get('Content-Encoding') == 'gzip':
            b = gzip.decompress(b)
    time.sleep(1.0)
    return json.loads(b)


def cached(name, fn):
    p = os.path.join(CACHE, name + '.json')
    if os.path.exists(p):
        return json.load(open(p))
    d = fn()
    json.dump(d, open(p, 'w'))
    return d


def trades(cid, cap):
    def go():                   # data-api v2 (v1 retired): ?condition=, cursor pages; each row is a taker trade
        out, cur = [], None
        while len(out) < cap:
            x = fetch(f'https://data-api.polymarket.com/v2/trades?condition={cid}&limit=1000' + (f'&cursor={cur}' if cur else ''))
            page = x.get('data') or [] if isinstance(x, dict) else []
            out += [{'a': t['token_id'], 's': t['side'], 'p': float(t['price']), 'n': float(t['size']), 't': int(t['timestamp'])} for t in page]
            cur = (x.get('pagination') or {}).get('next_cursor') if isinstance(x, dict) else None
            if not page or not cur:
                break
        return out
    return cached('t_' + cid, go)


class Book:
    def __init__(self, rows):           # rows: (ts_ms, bid, ask) sorted
        self.t = [r[0] for r in rows]
        self.b = [r[1] for r in rows]
        self.a = [r[2] for r in rows]

    def at(self, ms):
        i = bisect.bisect_right(self.t, ms) - 1
        if i < 0 or self.b[i] is None or self.a[i] is None or self.t[i] < ms - 120_000:
            return None
        return self.b[i], self.a[i]


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--days', type=float, default=3)
    ap.add_argument('--games', type=int, default=120)
    ap.add_argument('--cap', type=int, default=3000, help='most trades read per market')
    ap.add_argument('--our-size', type=float, default=0, help='weigh each fill by min(trade size, this) = what a resting order of this size gets (0: the whole trade)')
    a = ap.parse_args()
    os.makedirs(CACHE, exist_ok=True)
    db = sqlite3.connect('file:' + os.path.join(H, 'oddsfeed.db') + '?mode=ro', uri=True, timeout=30)
    tok = json.load(open(os.path.join(H, 'maker_freal', 'tokens.json')))
    since = int((time.time() - a.days * 86400) * 1000)
    # the games: walk the newest rows in slices (no scan by time; rowid order is time order here)
    mx = db.execute('SELECT MAX(rowid) FROM pm_sister_quotes').fetchone()[0]
    games, lo = {}, mx
    while lo > 0 and len(games) < a.games * 3:
        rows = db.execute('SELECT match_id, event_id, kind, ts_ms FROM pm_sister_quotes WHERE rowid > ? AND rowid <= ?', (lo - 200_000, lo)).fetchall()
        lo -= 200_000
        if not rows or max(r[3] for r in rows) < since:
            break
        for m, e, k, t in rows:
            if t >= since and k in KINDS and str(m) in tok:
                games.setdefault(m, e)
        time.sleep(0.2)
    gl = sorted(games)[-a.games:]
    print(f'{len(gl)} games with extra markets in the last {a.days:g} days (of {len(games)} seen)', flush=True)
    # pnl[kind][spread bucket][h] = list of (per-share move, shares)
    pnl = collections.defaultdict(lambda: collections.defaultdict(lambda: collections.defaultdict(list)))
    vol = collections.defaultdict(float)
    per_game = collections.defaultdict(lambda: collections.defaultdict(lambda: [0.0, 0.0]))   # (kind, wide?, h) -> game -> [move x w, w]
    nt = collections.Counter()
    for gi, m in enumerate(gl):
        ev = games[m]
        try:
            e = cached('e_' + ev, lambda: fetch(f'https://gamma-api.polymarket.com/events/{ev}'))
        except Exception as x:
            print('  event', ev, 'not read:', x)
            continue
        side_rows = db.execute('SELECT token, ts_ms, bid, ask FROM pm_sister_quotes WHERE match_id = ? ORDER BY ts_ms', (m,)).fetchall()
        by_tok = collections.defaultdict(list)
        for t, ts, b, ak in side_rows:
            by_tok[t].append((ts, b, ak))
        main_rows = db.execute('SELECT outcome, ts_ms, bid, ask FROM pm_quotes WHERE match_id = ? ORDER BY ts_ms', (m,)).fetchall()
        mb = {o: Book([(ts, b, ak) for oo, ts, b, ak in main_rows if oo == o]) for o in ('home', 'away')}
        books = {tok[str(m)]['home_token']: mb['home'], tok[str(m)]['away_token']: mb['away']}
        kind_of = {tok[str(m)]['home_token']: 'main', tok[str(m)]['away_token']: 'main'}
        cids = {tok[str(m)]['condition']: 'main'}
        for mk in e.get('markets', []):
            try:
                ids = json.loads(mk.get('clobTokenIds') or '[]')
            except Exception:
                ids = []
            k = (mk.get('sportsMarketType') or '').lower()
            if k == 'moneyline' or not ids or not any(i in by_tok for i in ids):
                continue
            kk = k if k in KINDS else 'other'
            cids[mk['conditionId']] = kk
            for i in ids:
                if i in by_tok:
                    books[i] = Book(by_tok[i])
                    kind_of[i] = kk
        for cid, kk in cids.items():
            try:
                tr = trades(cid, a.cap)
            except Exception as x:
                print('  trades of', cid[:10], 'not read:', x)
                continue
            for t in tr:
                bk = books.get(t['a'])
                if bk is None:
                    continue
                ms = t['t'] * 1000
                q = bk.at(ms - LAG_MS)
                if q is None:
                    continue
                sp = round(100 * (q[1] - q[0]))
                bucket = '1c' if sp <= 1 else '2-3c' if sp <= 3 else '4-6c' if sp <= 6 else '7c+'
                nt[kk] += 1
                vol[kk] += t['n'] * t['p']
                for h in HZ:
                    qh = bk.at(ms + h * 1000)
                    if qh is None:
                        continue
                    mid = (qh[0] + qh[1]) / 2
                    mv = (t['p'] - mid) if t['s'] == 'BUY' else (mid - t['p'])
                    w = min(t['n'], a.our_size) if a.our_size else t['n']
                    pnl[kk][bucket][h].append((mv, w))
                    g = per_game[(kk, sp >= 4, h)][m]
                    g[0] += mv * w
                    g[1] += w
        if gi % 10 == 9:
            print(f'  {gi + 1}/{len(gl)} games read', flush=True)
    print()
    print('The price move after a fill, from the resting order\'s side, cents a share (share-weighted); a resting order also pays nothing to enter')
    print(f'{"market":16s} {"spread":6s} | {"trades":>7s} | ' + ' | '.join(f'{h // 60:>2d} min' for h in HZ) + ' | $ traded')
    for kk in ['main'] + [k for k in KINDS + ('other',) if k in pnl]:
        for bucket in ('1c', '2-3c', '4-6c', '7c+'):
            d = pnl[kk].get(bucket)
            if not d:
                continue
            cells = []
            for h in HZ:
                xs = d.get(h) or []
                w = sum(n for _, n in xs)
                cells.append(f'{100 * sum(v * n for v, n in xs) / w:+6.2f}' if w else '   n/a')
            print(f'{kk:16s} {bucket:6s} | {len(d.get(HZ[0], [])):7d} | ' + ' | '.join(cells))
        print(f'{"":16s} all trades {nt[kk]}, ${vol[kk]:,.0f} traded')
    import random
    rng = random.Random(7)
    print()
    print('By game (resampling games, 90% range), cents a share' + (f', each fill capped at {a.our_size:g} shares' if a.our_size else ''))
    for kk in ['main'] + [k for k in KINDS if k in pnl]:
        for wide in (False, True):
            cells = []
            for h in HZ:
                gs = list(per_game[(kk, wide, h)].values())
                if len(gs) < 5:
                    cells.append('       n/a        ')
                    continue
                tot = 100 * sum(x for x, _ in gs) / max(sum(w for _, w in gs), 1e-9)
                xs = []
                for _ in range(2000):
                    smp = [rng.choice(gs) for _ in gs]
                    xs.append(100 * sum(x for x, _ in smp) / max(sum(w for _, w in smp), 1e-9))
                xs.sort()
                cells.append(f'{tot:+6.2f} [{xs[100]:+5.1f}..{xs[1900]:+5.1f}]')
            print(f'{kk:16s} {"4c+" if wide else "<4c":4s} games {len(per_game[(kk, wide, HZ[0])]):3d} | ' + ' | '.join(cells))


if __name__ == '__main__':
    main()
