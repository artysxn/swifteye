"""Polymarket's other CS2 markets (O/U 2.5 maps, map handicap, map round totals and round handicaps) for the events tied
to bo3.gg matches from a start day, with their minute prices (29 Nov 2026). Read-only, cached.

    python totals_fetch.py 2026-10-16   -> cache/pm_totals.jsonl, cache/pm_prices/<token>.json
"""
import calendar
import json
import os
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import pm_fetch  # noqa: E402
from pm_fetch import CACHE, get  # noqa: E402
import edge as E  # noqa: E402

KEEP = ('totals', 'map_handicap', 'round_over_under_game_1', 'round_over_under_game_2', 'round_over_under_game_3',
        'round_handicap_game_1', 'round_handicap_game_2', 'round_handicap_game_3')


def main():
    start = sys.argv[1]
    maps = json.load(open(os.path.join(CACHE, 'maps.json')))
    tied = E.tie(E.events(), [r for r in maps if r['day'] >= start])
    outf = os.path.join(CACHE, 'pm_totals.jsonl')
    have = set()
    if os.path.exists(outf):
        have = {json.loads(l)['eid'] for l in open(outf) if l.strip()}
    todo = [(e, mid, flip) for e, mid, flip in tied if str(e['eid']) not in have]
    print(f'{len(tied)} tied events from {start}; {len(todo)} to fetch', flush=True)
    pm_fetch.GAP = 0.2                       # ~90 KB an event, ~2 s each: 3 at a time
    import threading
    from concurrent.futures import ThreadPoolExecutor
    lock = threading.Lock()
    done = [0]
    fo = open(outf, 'a')

    def one(item):
        e, mid, flip = item
        j = get(f"https://gamma-api.polymarket.com/events/{e['eid']}")
        mk = []
        for m in (j or {}).get('markets') or []:
            if m.get('sportsMarketType') not in KEEP:
                continue
            try:
                mk.append({'type': m['sportsMarketType'], 'title': m.get('groupItemTitle') or m.get('question'),
                           'line': m.get('line'), 'outcomes': json.loads(m.get('outcomes') or '[]'),
                           'tokens': json.loads(m.get('clobTokenIds') or '[]'),
                           'prices': [float(x) for x in json.loads(m.get('outcomePrices') or '[]')],
                           'vol': round(float(m.get('volumeNum') or 0)), 'start': m.get('gameStartTime'),
                           'cid': m.get('conditionId')})
            except Exception:
                continue
        with lock:
            if j is not None:
                fo.write(json.dumps({'eid': str(e['eid']), 'mid': mid, 'flip': flip, 'markets': mk}) + '\n')
                fo.flush()
            done[0] += 1
            if done[0] % 100 == 0:
                print(f'  events {done[0]}/{len(todo)}', flush=True)
    with ThreadPoolExecutor(3) as ex:
        list(ex.map(one, todo))
    fo.close()
    rows = [json.loads(l) for l in open(outf) if l.strip()]
    toks = []
    for r in rows:
        for m in r['markets']:
            if m['vol'] > 0 and m['tokens'] and m.get('start'):
                tok = m['tokens'][0]
                if not os.path.exists(os.path.join(CACHE, 'pm_prices', f'{tok}.json')):
                    st = calendar.timegm(time.strptime(m['start'][:19], '%Y-%m-%d %H:%M:%S'))
                    toks.append((tok, st - 24 * 3600, st + 10 * 3600))
    print(f'price histories to fetch: {len(toks)}', flush=True)
    pm_fetch.GAP = 0.15
    for i, (tok, a, b) in enumerate(toks, 1):
        j = get(f'https://clob.polymarket.com/prices-history?market={tok}&startTs={a}&endTs={b}&fidelity=1')
        if j is not None:
            json.dump([[p['t'], p['p']] for p in j.get('history', [])], open(os.path.join(CACHE, 'pm_prices', f'{tok}.json'), 'w'))
    print('done', flush=True)


if __name__ == '__main__':
    main()
