"""Per-map player lines from bo3.gg (games?with=game_players, 40 maps a request), for maps from a start day (29 Nov 2026).

    python players_fetch.py 2026-07-01   -> cache/players.jsonl  {"gid": id, "p": [[player, team, kills, deaths, assists, adr, kast, fk_diff], ...]}
"""
import json
import os
import pathlib
import sys

HERE = pathlib.Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / 'teamtable'))
import build  # noqa: E402

OUT = HERE / 'cache' / 'players.jsonl'


def main():
    start = sys.argv[1]
    maps = json.load(open(HERE / 'cache' / 'maps.json'))
    have = set()
    if OUT.exists():
        have = {json.loads(l)['gid'] for l in OUT.read_text().splitlines() if l.strip()}
    ids = [r['gid'] for r in maps if r['day'] >= start and r['gid'] not in have]
    print(f'{len(ids)} maps to fetch', flush=True)
    with OUT.open('a') as fo:
        for k in range(0, len(ids), 40):
            chunk = ids[k:k + 40]
            r = build.api('games', **{'page[limit]': 40, 'with': 'game_players',
                                      'filter[games.id][in]': ','.join(map(str, chunk))})
            got = {g['id']: g for g in r['results']}
            for gid in chunk:
                g = got.get(gid)
                rows = []
                for p in (g or {}).get('game_players') or []:
                    rows.append([p.get('player_id'), p.get('team_id'), p.get('kills'), p.get('deaths'), p.get('assists'),
                                 p.get('adr'), p.get('kast'), p.get('first_kills_diff')])
                fo.write(json.dumps({'gid': gid, 'p': rows}) + '\n')
            fo.flush()
            if (k // 40) % 25 == 0:
                print(f'  {k + len(chunk)}/{len(ids)}', flush=True)
    print('done', flush=True)


if __name__ == '__main__':
    main()
