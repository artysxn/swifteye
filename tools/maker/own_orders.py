"""Our own real orders in the recorded book (28 Nov 2026, owner: "Run a test to see if they help first", idea 5: decide on the
book WITHOUT our own orders). During a real run the bot's real orders sit in Polymarket's book, so pm_quotes records them and the
bot's next decision reads a market that its own order changed (flaps 17% -> 62%).

  python -I tools/maker/own_orders.py build [--out ~/swifteye/research/own_orders.json]

From maker_freal/real_orders.jsonl (the bot's place / cancel lines, 't' = when it decided): every real order as an interval in the
HOME token's frame: live from 0.15 s after its placement until 0.1 s after its cancel (or the next order on the same key, at most
120 s). Per interval also the home book just before it was live (the price and size there), so a replay can put the market back
as it was without us: paperbot.decide() reads MAKER_CLEAN_ORDERS (this file) and, on the home rows, where our order is alone at the
best price, restores the earlier best; where others share our price, it takes only our size off."""
import argparse
import bisect
import collections
import json
import os
import sqlite3

H = os.path.expanduser('~/swifteye')
LIVE_MS, GONE_MS, MAX_MS = 150, 100, 120_000


def build(a):
    tok = json.load(open(os.path.join(H, 'maker_freal', 'tokens.json')))
    home_of = {}
    for g, t in tok.items():
        home_of[t['home_token']] = (int(g), True)
        home_of[t['away_token']] = (int(g), False)
    ev = collections.defaultdict(list)          # (game, home side, home price) -> [(t, do, size)]
    n = 0
    for l in open(os.path.join(H, 'maker_freal', 'real_orders.jsonl')):
        try:
            r = json.loads(l)
        except Exception:
            continue
        gh = home_of.get(r.get('token'))
        if not gh or r.get('do') not in ('place', 'cancel'):
            continue
        g, is_home = gh
        buy = r['side'] == 'BUY'
        # the home frame: a buy of home = a home bid; a sale of home = a home ask; a buy of away at p = a home ask at 1-p; a sale of away = a home bid
        side = 'bid' if (buy == is_home) else 'ask'
        px = round(r['price'] if is_home else 1 - r['price'], 2)
        ev[(g, side, r['token'], r['side'])].append((int(r['t']), r['do'], px, float(r['size'])))
        n += 1
    db = sqlite3.connect('file:' + os.path.join(H, 'oddsfeed.db') + '?mode=ro', uri=True, timeout=30)
    books = {}

    def book(g):
        if g not in books:
            rows = db.execute("SELECT ts_ms, bid, ask, bid_size, ask_size FROM pm_quotes WHERE match_id = ? AND outcome = 'home' ORDER BY ts_ms", (g,)).fetchall()
            books[g] = ([x[0] for x in rows], rows)
        return books[g]
    out = collections.defaultdict(list)
    for (g, side, _, _), es in ev.items():
        es.sort()
        for i, (t, do, px, size) in enumerate(es):
            if do != 'place':
                continue
            end = None
            for t2, do2, px2, _ in es[i + 1:]:
                if do2 == 'cancel' and abs(px2 - px) < 1e-9:
                    end = t2 + GONE_MS
                    break
                if do2 == 'place':
                    end = t2 + GONE_MS
                    break
            t0 = t + LIVE_MS
            t1 = min(end if end is not None else t0 + MAX_MS, t0 + MAX_MS)
            ts, rows = book(g)
            j = bisect.bisect_right(ts, t0 - 1) - 1
            prev = rows[j] if j >= 0 else None
            pp = (prev[1] if side == 'bid' else prev[2]) if prev else None
            ps = (prev[3] if side == 'bid' else prev[4]) if prev else None
            out[str(g)].append([t0, t1, side, px, size, pp, ps])
    for g in out:
        out[g].sort()
    json.dump(out, open(os.path.expanduser(a.out), 'w'))
    print(f'{n} real order lines -> {sum(len(v) for v in out.values())} live intervals in {len(out)} games -> {a.out}')


if __name__ == '__main__':
    ap = argparse.ArgumentParser()
    ap.add_argument('cmd', choices=['build'])
    ap.add_argument('--out', default=os.path.join(H, 'research', 'own_orders.json'))
    build(ap.parse_args())
