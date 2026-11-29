"""Map-winner markets as a resting-orders market (owner, 27 Nov 2026: "Develop & backtest & replay map winner markets first").
Builds one file per game with everything a backtest needs, in ONE price frame per map market: the token the recorder follows.

  python -I tools/maker/mapdata.py build [--since 2026-11-21] [--games N]

Per game (~/swifteye/research/mapdata/g<match>.pkl):
  sport, title, home/away names, main = the match winner's home book (ts_ms, bid, ask, bid_size, ask_size) from pm_quotes,
  maps = [{cid, map (1, 2, 3 ...), tok (recorded token), other, name (its team), side (+1: that team is the match's home,
           -1: away, 0: unknown), result (1/0 for tok, None if not decided), book (ts_ms, bid, ask, bid_size, ask_size) from
           pm_sister_quotes, trades (ts_s, price in tok's frame, +1 taker bought tok / -1 sold, size) from data-api v2}],
  fonbet = {map: (ts_ms, home price, away price)} from book_part_quotes where Fonbet's map winner is recorded.
Reads the database by match_id / book_event_id only. Gamma events and trades are cached in research/mapdata/cache/ (an event is
fetched again while a map market of it is still open; a market's trades while it is open). 1 s between public calls."""
import argparse
import gzip
import json
import os
import pickle
import sqlite3
import sys
import time
import urllib.request

import numpy as np

H = os.path.expanduser('~/swifteye')
OUT = os.path.join(H, 'research', 'mapdata')
CACHE = os.path.join(OUT, 'cache')


def fetch(url):
    r = urllib.request.Request(url, headers={'User-Agent': 'research-script/1.0', 'Accept-Encoding': 'gzip'})
    with urllib.request.urlopen(r, timeout=25) as f:
        b = f.read()
        if f.headers.get('Content-Encoding') == 'gzip':
            b = gzip.decompress(b)
    time.sleep(1.0)
    return json.loads(b)


def jload(p):
    try:
        return json.load(open(p))
    except Exception:
        return None


def event(ev):
    p = os.path.join(CACHE, f'e_{ev}.json')
    d = jload(p)
    if d and (d.get('_closed') or time.time() - d.get('_at', 0) < 3600):
        return d
    d = fetch(f'https://gamma-api.polymarket.com/events/{ev}')
    kids = [m for m in d.get('markets', []) if (m.get('sportsMarketType') or '').lower() == 'child_moneyline']
    d['_closed'] = bool(kids) and all(m.get('closed') for m in kids)
    d['_at'] = time.time()
    json.dump(d, open(p, 'w'))
    return d


def trades(cid, closed):
    p = os.path.join(CACHE, f't_{cid}.json')
    d = jload(p)
    if d and (d.get('closed') or (not closed and time.time() - d.get('at', 0) < 3600)):
        return d['rows']
    rows, cur = [], None
    for _ in range(40):
        x = fetch(f'https://data-api.polymarket.com/v2/trades?condition={cid}&limit=1000' + (f'&cursor={cur}' if cur else ''))
        page = x.get('data') or [] if isinstance(x, dict) else []
        rows += [[z['token_id'], z['side'], float(z['price']), float(z['size']), int(z['timestamp'])] for z in page]
        cur = (x.get('pagination') or {}).get('next_cursor') if isinstance(x, dict) else None
        if not page or not cur:
            break
    json.dump({'closed': closed, 'at': time.time(), 'rows': rows}, open(p, 'w'))
    return rows


def norm(s):
    return ''.join(ch for ch in (s or '').lower() if ch.isalnum())


def build(a):
    os.makedirs(CACHE, exist_ok=True)
    db = sqlite3.connect('file:' + os.path.join(H, 'oddsfeed.db') + '?mode=ro', uri=True, timeout=30)
    since = int(time.mktime(time.strptime(a.since, '%Y-%m-%d')) * 1000)
    mx = db.execute('SELECT MAX(rowid) FROM pm_sister_quotes').fetchone()[0]
    games, lo = {}, mx
    while lo > 0:
        for m, e, ts in db.execute("SELECT match_id, event_id, ts_ms FROM pm_sister_quotes WHERE rowid > ? AND rowid <= ? AND kind = 'child_moneyline'", (lo - 300000, lo)):
            if ts >= since:
                games.setdefault(m, e)
        lo -= 300000
        time.sleep(0.1)
    tok = jload(os.path.join(H, 'maker_freal', 'tokens.json')) or {}
    gl = sorted(games)[-a.games:] if a.games else sorted(games)
    print(f'{len(gl)} games with map-winner markets since {a.since}', flush=True)
    done = 0
    for i, m in enumerate(gl):
        try:
            e = event(games[m])
        except Exception as x:
            print('  event', games[m], 'not read:', x, flush=True)
            continue
        sport, home, away, start = db.execute('SELECT sport, home, away, start_ms FROM matches WHERE id = ?', (m,)).fetchone() or (None, None, None, None)
        mk = {(mm.get('sportsMarketType') or '').lower(): mm for mm in e.get('markets', []) if (mm.get('sportsMarketType') or '').lower() == 'moneyline'}.get('moneyline')
        home_name = None
        if mk:
            outs, ids = json.loads(mk.get('outcomes') or '[]'), json.loads(mk.get('clobTokenIds') or '[]')
            ht = (tok.get(str(m)) or {}).get('home_token')
            if ht in ids:
                home_name = outs[ids.index(ht)]
            elif outs and norm(outs[0])[:5] and norm(home)[:5] == norm(outs[0])[:5]:
                home_name = outs[0]
            elif len(outs) > 1 and norm(home)[:5] == norm(outs[1])[:5]:
                home_name = outs[1]
            away_name = [o for o in outs if o != home_name][0] if home_name and len(outs) == 2 else None
        else:
            away_name = None
        rec = {}
        for t, line in db.execute("SELECT DISTINCT token, line FROM pm_sister_quotes WHERE match_id = ? AND kind = 'child_moneyline'", (m,)):
            rec[t] = line
        maps = []
        for mm in e.get('markets', []):
            if (mm.get('sportsMarketType') or '').lower() != 'child_moneyline':
                continue
            ids, outs = json.loads(mm.get('clobTokenIds') or '[]'), json.loads(mm.get('outcomes') or '[]')
            mine = [t for t in ids if t in rec]
            if len(ids) != 2 or not mine:
                continue
            t0 = mine[0]
            other = ids[1 - ids.index(t0)]
            name = outs[ids.index(t0)] if len(outs) == 2 else None
            side = 1 if name and name == home_name else -1 if name and name == away_name else 0
            res = None
            if mm.get('closed'):
                try:
                    px = [float(x) for x in json.loads(mm.get('outcomePrices') or '[]')]
                    if len(px) == 2 and max(px) > 0.99:
                        res = px[ids.index(t0)]
                except Exception:
                    pass
            try:
                tr = trades(mm['conditionId'], bool(mm.get('closed')))
            except Exception as x:
                print('  trades of', mm['conditionId'][:10], 'not read:', x, flush=True)
                continue
            tt = np.array([[r[4], (r[2] if r[0] == t0 else 1 - r[2]), ((1 if r[1] == 'BUY' else -1) * (1 if r[0] == t0 else -1)), r[3]] for r in tr if r[0] in (t0, other)], dtype=float).reshape(-1, 4)
            tt = tt[np.argsort(tt[:, 0], kind='stable')] if len(tt) else tt
            bk = np.array(db.execute('SELECT ts_ms, bid, ask, bid_size, ask_size FROM pm_sister_quotes WHERE match_id = ? AND token = ? ORDER BY ts_ms', (m, t0)).fetchall(), dtype=float).reshape(-1, 5)
            ttl = mm.get('groupItemTitle') or mm.get('question') or ''
            num = rec[t0]
            if num is None:                     # Dota 2's "Game 1 Winner" has no line: the number from the title
                ds = [int(w) for w in ttl.replace('-', ' ').split() if w.isdigit()]
                num = float(ds[0]) if ds else None
            maps.append(dict(cid=mm['conditionId'], map=num, tok=t0, other=other, name=name, side=side, result=res, book=bk, trades=tt,
                             title=mm.get('groupItemTitle') or mm.get('question')))
        main = np.array(db.execute("SELECT ts_ms, bid, ask, bid_size, ask_size FROM pm_quotes WHERE match_id = ? AND outcome = 'home' ORDER BY ts_ms", (m,)).fetchall(), dtype=float).reshape(-1, 5)
        fon = {}
        for (be,) in db.execute("SELECT book_event_id FROM book_events WHERE match_id = ? AND book = 'fonbet'", (m,)):
            rows = db.execute("SELECT ts_ms, line, outcome, price FROM book_part_quotes WHERE book = 'fonbet' AND book_event_id = ? AND kind = 'map' ORDER BY id", (be,)).fetchall()
            cur = {}
            for ts, line, o, p in rows:
                h, w = cur.get(line, (None, None))
                cur[line] = (p, w) if o == 'home' else (h, p) if o == 'away' else (h, w)
                fon.setdefault(line, []).append((ts,) + tuple(np.nan if x is None else x for x in cur[line]))
        fon = {k: np.array(v, dtype=float) for k, v in fon.items()}
        pickle.dump(dict(match=m, sport=sport, home=home, away=away, start=start, title=e.get('title'), main=main, maps=maps, fonbet=fon),
                    open(os.path.join(OUT, f'g{m}.pkl'), 'wb'))
        done += 1
        if i % 20 == 19:
            print(f'  {i + 1}/{len(gl)} games', flush=True)
        time.sleep(0.05)
    print(f'done: {done} games written to {OUT}', flush=True)


if __name__ == '__main__':
    ap = argparse.ArgumentParser()
    ap.add_argument('cmd', choices=['build'])
    ap.add_argument('--since', default='2026-11-21')
    ap.add_argument('--games', type=int, default=0)
    a = ap.parse_args()
    build(a)
