"""When do map names become known live? Polls bo3.gg every 30 s and logs, per game, the first moment its map name
appears and when the game goes live (30 Nov 2026). Read-only, one request per poll.

    python mapwatch.py [hours]      -> cache/mapwatch.jsonl (one line per change)
"""
import datetime as dt
import gzip
import json
import os
import sys
import time
import urllib.parse
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
OUT = os.path.join(HERE, 'cache', 'mapwatch.jsonl')


def api(path, **params):
    url = 'https://api.bo3.gg/api/v1/' + path + '?' + urllib.parse.urlencode(params, safe='[],')
    req = urllib.request.Request(url, headers={'User-Agent': 'cs-team-table/1.0', 'Accept-Encoding': 'gzip'})
    with urllib.request.urlopen(req, timeout=30) as r:
        raw = r.read()
        if r.headers.get('Content-Encoding') == 'gzip':
            raw = gzip.decompress(raw)
    return json.loads(raw)


def main():
    hours = float(sys.argv[1]) if len(sys.argv) > 1 else 3
    end = time.time() + hours * 3600
    seen = {}
    with open(OUT, 'a') as fo:
        while time.time() < end:
            now = dt.datetime.now(dt.timezone.utc)
            lo = (now - dt.timedelta(hours=4)).strftime('%Y-%m-%dT%H:%M:%SZ')
            hi = (now + dt.timedelta(hours=3)).strftime('%Y-%m-%dT%H:%M:%SZ')
            try:
                r = api('matches', **{'page[limit]': 100, 'sort': 'start_date', 'with': 'teams,games',
                                      'filter[matches.discipline_id][eq]': 1,
                                      'filter[matches.start_date][gt]': lo, 'filter[matches.start_date][lt]': hi})
            except Exception as e:
                fo.write(json.dumps({'t': time.time(), 'error': str(e)[:200]}) + '\n')
                fo.flush()
                time.sleep(30)
                continue
            for m in r['results']:
                for g in m.get('games') or []:
                    key = (m['id'], g['number'])
                    state = (g.get('map_name'), g.get('status'), g.get('begin_at'))
                    if seen.get(key) != state:
                        seen[key] = state
                        fo.write(json.dumps({'t': time.time(), 'mid': m['id'], 'start': m['start_date'], 'mstatus': m['status'],
                                             'teams': [(m.get('team1') or {}).get('name'), (m.get('team2') or {}).get('name')],
                                             'tier': m.get('tier'), 'bo': m.get('bo_type'), 'n': g['number'],
                                             'map': g.get('map_name'), 'status': g.get('status'),
                                             'begin': g.get('begin_at')}) + '\n')
                        fo.flush()
            time.sleep(30)


if __name__ == '__main__':
    main()
