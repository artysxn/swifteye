"""Polymarket prices for the CS2 map-model benchmark (29 Nov 2026).

The collector already knows every Polymarket CS2 event it followed (book_events, book='polymarket', sport='cs2', from
17 Nov). For each event: its markets from Gamma (match winner + "Map N Winner"), then each market's minute price history
from the CLOB, from 24 h before the listed start to 10 h after. Read-only; cached; safe to re-run.

    python pm_fetch.py            -> cache/pm_events.jsonl, cache/pm_prices/<token>.json
"""
import calendar
import json
import os
import sqlite3
import threading
import time
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
CACHE = os.path.join(HERE, 'cache')
DB = os.path.expanduser('~/swifteye/oddsfeed.db')
UA = {'User-Agent': 'research-script/1.0'}
GAP = 0.2
_next = [0.0]
_lock = threading.Lock()


def get(url):
    """GET json; one request per GAP seconds across all threads."""
    for k in range(6):
        with _lock:
            at = max(time.time(), _next[0])
            _next[0] = at + GAP
        wait = at - time.time()
        if wait > 0:
            time.sleep(wait)
        try:
            with urllib.request.urlopen(urllib.request.Request(url, headers=UA), timeout=30) as r:
                return json.load(r)
        except urllib.error.HTTPError as e:
            if e.code == 404:
                return None
            time.sleep(2 * (k + 1))
        except Exception:
            time.sleep(1 + k)
    return None


def main():
    os.makedirs(os.path.join(CACHE, 'pm_prices'), exist_ok=True)
    db = sqlite3.connect('file:' + DB + '?mode=ro', uri=True, timeout=30)
    evs = db.execute("SELECT book_event_id, match_id, home, away, league, start_ms FROM book_events "
                     "WHERE book='polymarket' AND sport='cs2'").fetchall()
    db.close()
    outf = os.path.join(CACHE, 'pm_events.jsonl')
    have = set()
    if os.path.exists(outf):
        have = {json.loads(l)['eid'] for l in open(outf) if l.strip()}
    print(f'{len(evs)} events, {len(evs) - len(have)} to fetch', flush=True)
    with open(outf, 'a') as fo:
        for i, (eid, mid, home, away, league, start_ms) in enumerate(evs, 1):
            if eid in have:
                continue
            e = get(f'https://gamma-api.polymarket.com/events/{eid}')
            if not e:
                continue
            mk = []
            for m in e.get('markets') or []:
                smt = m.get('sportsMarketType')
                if smt not in ('moneyline', 'child_moneyline'):
                    continue
                try:
                    outcomes = json.loads(m.get('outcomes') or '[]')
                    tokens = json.loads(m.get('clobTokenIds') or '[]')
                    prices = [float(x) for x in json.loads(m.get('outcomePrices') or '[]')]
                except Exception:
                    continue
                mk.append({'title': m.get('groupItemTitle') or '', 'q': m.get('question') or '', 'type': smt,
                           'outcomes': outcomes, 'tokens': tokens, 'prices': prices, 'closed': bool(m.get('closed')),
                           'vol': round(float(m.get('volumeNum') or 0)), 'start': m.get('gameStartTime'),
                           'cid': m.get('conditionId')})
            fo.write(json.dumps({'eid': eid, 'match_id': mid, 'home': home, 'away': away, 'league': league,
                                 'start_ms': start_ms, 'slug': e.get('slug'), 'title': e.get('title'),
                                 'startDate': e.get('startDate'), 'endDate': e.get('endDate'), 'markets': mk}) + '\n')
            fo.flush()
            if i % 50 == 0:
                print(f'  events {i}/{len(evs)}', flush=True)
    rows = [json.loads(l) for l in open(outf) if l.strip()]
    todo = []
    for r in rows:
        for m in r['markets']:
            if not m['tokens'] or m['vol'] <= 0:
                continue
            tok = m['tokens'][0]
            p = os.path.join(CACHE, 'pm_prices', f'{tok}.json')
            if os.path.exists(p):
                continue
            st = r['start_ms'] / 1000 if r['start_ms'] else None
            if m.get('start'):
                try:
                    st = calendar.timegm(time.strptime(m['start'][:19], '%Y-%m-%d %H:%M:%S'))
                except Exception:
                    pass
            if not st:
                continue
            todo.append((tok, int(st - 24 * 3600), int(st + 10 * 3600)))
    print(f'price histories to fetch: {len(todo)}', flush=True)
    for i, (tok, a, b) in enumerate(todo, 1):
        j = get(f'https://clob.polymarket.com/prices-history?market={tok}&startTs={a}&endTs={b}&fidelity=1')
        if j is None:
            continue
        with open(os.path.join(CACHE, 'pm_prices', f'{tok}.json'), 'w') as f:
            json.dump([[p['t'], p['p']] for p in j.get('history', [])], f)
        if i % 200 == 0:
            print(f'  prices {i}/{len(todo)}', flush=True)
    print('done', flush=True)


if __name__ == '__main__':
    main()
