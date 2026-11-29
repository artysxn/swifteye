"""Every Polymarket Counter-Strike event (series 10310) listed in a date range, with its match and map markets and their
minute price histories (29 Nov 2026). Read-only, cached, safe to re-run.

    python pm_hist.py 2026-08-25 2026-11-29   -> cache/pm_hist_events.jsonl, cache/pm_prices/<token>.json
"""
import calendar
import datetime as dt
import json
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import pm_fetch  # noqa: E402
from pm_fetch import CACHE, get  # noqa: E402
PAGE = 20         # bigger pages are refused (406): each event carries ~90 KB of markets
LIST_GAP = 1.5    # seconds between listing pages (~1.8 MB each), so the collector keeps its share of the line


def slim(e):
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
    return {'eid': str(e['id']), 'slug': e.get('slug'), 'title': e.get('title'), 'eventDate': e.get('eventDate'),
            'startDate': e.get('startDate'), 'endDate': e.get('endDate'), 'markets': mk}


def main():
    d0 = dt.date.fromisoformat(sys.argv[1])
    d1 = dt.date.fromisoformat(sys.argv[2])
    outf = os.path.join(CACHE, 'pm_hist_events.jsonl')
    have = set()
    if os.path.exists(outf):
        have = {json.loads(l)['eid'] for l in open(outf) if l.strip()}
    n_new = 0
    with open(outf, 'a') as fo:
        d = d0
        while d <= d1:
            off = 0
            while True:
                pm_fetch.GAP = LIST_GAP
                j = get(f'https://gamma-api.polymarket.com/events?series_id=10310&closed=true&limit={PAGE}&offset={off}'
                        f'&start_date_min={d}T00:00:00Z&start_date_max={d + dt.timedelta(1)}T00:00:00Z')
                if not j:
                    break
                for e in j:
                    if str(e['id']) in have or not (e.get('title') or '').startswith('Counter-Strike:'):
                        continue
                    have.add(str(e['id']))
                    fo.write(json.dumps(slim(e)) + '\n')
                    n_new += 1
                if len(j) < PAGE:
                    break
                off += PAGE
            fo.flush()
            print(f'  listed {d}: {n_new} new events so far', flush=True)
            d += dt.timedelta(1)
    rows = [json.loads(l) for l in open(outf) if l.strip()]
    todo = []
    for r in rows:
        for m in r['markets']:
            if not m['tokens'] or m['vol'] <= 0 or not m.get('start'):
                continue
            tok = m['tokens'][0]
            if os.path.exists(os.path.join(CACHE, 'pm_prices', f'{tok}.json')):
                continue
            st = calendar.timegm(time.strptime(m['start'][:19], '%Y-%m-%d %H:%M:%S'))
            todo.append((tok, st - 24 * 3600, st + 10 * 3600))
    print(f'events {len(rows)}; price histories to fetch: {len(todo)}', flush=True)
    pm_fetch.GAP = 0.12           # ~8 requests a second over 4 threads
    done = [0]

    def one(item):
        tok, a, b = item
        j = get(f'https://clob.polymarket.com/prices-history?market={tok}&startTs={a}&endTs={b}&fidelity=1')
        if j is not None:
            with open(os.path.join(CACHE, 'pm_prices', f'{tok}.json'), 'w') as f:
                json.dump([[p['t'], p['p']] for p in j.get('history', [])], f)
        done[0] += 1
        if done[0] % 500 == 0:
            print(f'  prices {done[0]}/{len(todo)}', flush=True)
    from concurrent.futures import ThreadPoolExecutor
    with ThreadPoolExecutor(4) as ex:
        list(ex.map(one, todo))
    print('done', flush=True)


if __name__ == '__main__':
    main()
