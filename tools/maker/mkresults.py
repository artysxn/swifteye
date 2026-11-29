"""results.json for a one-engine replay of recent hours (27 Nov 2026): each game's result from its last Polymarket home quote
(the way paperbot settles: bid >= 97c -> home won 1.0, ask <= 3c -> 0.0, else -1 = not decided), games started in [--from, --to).
Gentle: one query per game id.   python -I tools/maker/mkresults.py --out ~/swifteye/research/night27 --from "2026-11-26 08:00" --to "2026-11-27 07:00" """
import argparse, datetime as dt, json, os, sqlite3

ap = argparse.ArgumentParser()
ap.add_argument('--db', default=os.path.expanduser('~/swifteye/oddsfeed.db'))
ap.add_argument('--out', required=True)
ap.add_argument('--from', dest='a', required=True)
ap.add_argument('--to', dest='b', required=True)
ap.add_argument('--gamma', action='store_true', help='games still undecided by their last quote: ask Polymarket (public events API, as paperbot.official does)')
a = ap.parse_args()
ms = lambda s: int(dt.datetime.strptime(s, '%Y-%m-%d %H:%M').timestamp() * 1000)
db = sqlite3.connect('file:' + a.db + '?mode=ro', uri=True, timeout=30)
games = [g for (g,) in db.execute("SELECT DISTINCT m.id FROM matches m JOIN book_events e ON e.match_id = m.id WHERE e.book = 'polymarket' AND m.start_ms >= ? AND m.start_ms < ?", (ms(a.a), ms(a.b)))]
res = {}
for g in games:
    r = db.execute("SELECT bid, ask FROM pm_quotes WHERE match_id = ? AND outcome = 'home' ORDER BY id DESC LIMIT 1", (g,)).fetchone()
    v = -1.0
    if r:
        bid, ask = r
        if (bid is not None and bid >= 0.97) or (ask is None and bid is not None and bid >= 0.9):
            v = 1.0
        elif (ask is not None and ask <= 0.03) or (bid is None and ask is not None and ask <= 0.1):
            v = 0.0
    res[str(g)] = v
if a.gamma:
    import time, urllib.request
    tok = json.load(open(os.path.expanduser('~/swifteye/maker_freal/tokens.json')))
    asked = 0
    for g, v in list(res.items()):
        t = tok.get(g)
        if v >= 0 or not t or not t.get('event'):
            continue
        try:
            rq = urllib.request.Request(f'https://gamma-api.polymarket.com/events/{t["event"]}', headers={'User-Agent': 'research-script/1.0'})
            e = json.load(urllib.request.urlopen(rq, timeout=5))
            asked += 1
            for mk in e.get('markets', []):
                toks, pr = json.loads(mk.get('clobTokenIds') or '[]'), json.loads(mk.get('outcomePrices') or '[]')
                if t['home_token'] in toks and mk.get('closed') and len(pr) == 2:
                    x = float(pr[toks.index(t['home_token'])])
                    res[g] = 1.0 if x > 0.99 else 0.0 if x < 0.01 else -1.0
        except Exception:
            pass
        time.sleep(0.25)
    print(f'asked Polymarket about {asked} undecided games')
os.makedirs(os.path.expanduser(a.out), exist_ok=True)
json.dump(res, open(os.path.join(os.path.expanduser(a.out), 'results.json'), 'w'))
print(f'{len(res)} games: {sum(v == 1.0 for v in res.values())} home won, {sum(v == 0.0 for v in res.values())} away won, {sum(v < 0 for v in res.values())} not decided')
