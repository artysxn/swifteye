"""Older bo3.gg results for the strength score's history (29 Nov 2026): the team table's own fetchers (teamtable/build.py),
pointed at this folder's cache so the committed team table is not touched.

    python hist_fetch.py 2026-05-01 2026-08-28    -> cache/bo3/matches/<day>.json, cache/bo3/games.jsonl
"""
import datetime as dt
import os
import pathlib
import sys

HERE = pathlib.Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / 'teamtable'))
import build  # noqa: E402

build.CACHE = HERE / 'cache' / 'bo3'
(build.CACHE / 'matches').mkdir(parents=True, exist_ok=True)


def main():
    start, end = dt.date.fromisoformat(sys.argv[1]), dt.date.fromisoformat(sys.argv[2])
    ms = build.fetch_matches(start, end, offline=False)
    ids = [g['id'] for m in ms if m.get('status') == 'finished' for g in m.get('games') or []
           if g.get('status') == 'finished' and g.get('map')]
    print(f'{len(ms)} matches, {len(ids)} finished maps; fetching halves and pistols', flush=True)
    build.fetch_games(ids, offline=False)
    print('done', flush=True)


if __name__ == '__main__':
    main()
