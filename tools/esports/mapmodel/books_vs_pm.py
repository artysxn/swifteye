"""Bet Polymarket's CS2 match price toward the bookmakers' consensus, with strictly pre-match prices (29 Nov 2026).

    python books_vs_pm.py

Cutoff = 10 minutes before the earlier of Polymarket's listed start and bo3.gg's map-1 start. Each book's last price
before the cutoff, only if that book had not suspended or closed the market yet (no live prices). Polymarket's price =
its own minute price (CLOB prices-history) at the cutoff, and the collector's Polymarket record for comparison.
Bets: the side where median(books) - (Polymarket + 1c) >= edge, $1 each, held to the result.
"""
import calendar
import json
import os
import sqlite3
import sys
import time

import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
CACHE = os.path.join(HERE, 'cache')
sys.path.insert(0, HERE)
from compare import sim, price_at  # noqa: E402

DB = os.path.expanduser('~/swifteye/oddsfeed.db')
PROPORTIONAL = '--proportional' in sys.argv
FEE = 0.05          # Polymarket taker fee per share: FEE * p * (1 - p)


def power_devig(ph, pa):
    """Margin removed with the power method: k with ph^k + pa^k = 1 (proportional overrates underdogs)."""
    from scipy.optimize import brentq
    if ph + pa <= 1:
        return ph / (ph + pa)
    k = brentq(lambda k: ph ** k + pa ** k - 1, 1.0, 10.0)
    return ph ** k


def main():
    maps = json.load(open(os.path.join(CACHE, 'maps.json')))
    first = {r['mid']: r for r in maps if r['n'] == 1}
    wins = {}
    for r in maps:
        wins.setdefault(r['mid'], []).append(r['win'])
    comp = json.load(open(os.path.join(CACHE, 'compare.json')))
    eid_of = {}
    for o in comp:
        eid_of.setdefault(o['mid'], o['eid'])
    evs = {json.loads(l)['eid']: json.loads(l) for l in open(os.path.join(CACHE, 'pm_events.jsonl')) if l.strip()}
    db = sqlite3.connect('file:' + DB + '?mode=ro', uri=True, timeout=30)
    out = []
    for mid, eid in eid_of.items():
        r1, e = first.get(mid), evs.get(eid)
        if not r1 or not e:
            continue
        w = wins[mid]
        a_won = 1 if sum(w) > len(w) - sum(w) else 0
        mw = [m for m in e['markets'] if m['type'] == 'moneyline' and len(m['outcomes']) == 2]
        if not mw or not mw[0].get('start'):
            continue
        sched = calendar.timegm(time.strptime(mw[0]['start'][:19], '%Y-%m-%d %H:%M:%S'))
        cut = min(sched, r1['t']) - 600
        # Polymarket's own minute price at the cutoff (outcome 0 -> team a by names)
        x, y = mw[0]['outcomes']
        flip = min(sim(x, r1['bn']), sim(y, r1['an'])) > min(sim(x, r1['an']), sim(y, r1['bn']))
        f = os.path.join(CACHE, 'pm_prices', f"{mw[0]['tokens'][0]}.json")
        pm_hist = None
        if os.path.exists(f):
            p, age = price_at(json.load(open(f)), cut)
            if p is not None:
                pm_hist = (1 - p) if flip else p
        cm = e['match_id']
        names = {(bk, ev): (h, aw) for bk, ev, h, aw in
                 db.execute('SELECT book, book_event_id, home, away FROM book_events WHERE match_id=?', (cm,))}
        last, dead = {}, set()
        for bk, ev, oc, kind, price, ts in db.execute(
                "SELECT book, book_event_id, outcome, kind, new_price, ts_ms FROM changes WHERE match_id=? AND ts_ms<? "
                "AND market='1x2' ORDER BY ts_ms", (cm, cut * 1000)):
            if kind in ('suspend', 'close'):
                dead.add((bk, ev))
            elif kind in ('open', 'move', 'resume') and price and price > 1 and (bk, ev) not in dead:
                last[(bk, ev, oc)] = (price, ts)
        books = {}
        for (bk, ev, oc), (price, ts) in last.items():
            if oc != 'home' or (bk, ev, 'away') not in last or (bk, ev) not in names or (bk, ev) in dead:
                continue
            if (cut * 1000 - max(ts, last[(bk, ev, 'away')][1])) > 24 * 3.6e6:
                continue
            ph, pa_ = 1 / price, 1 / last[(bk, ev, 'away')][0]
            h, aw = names[(bk, ev)]
            straight = sim(h, r1['an']) + sim(aw, r1['bn'])
            swapped = sim(h, r1['bn']) + sim(aw, r1['an'])
            if max(straight, swapped) < 1.2:
                continue
            p_home = ph / (ph + pa_) if PROPORTIONAL else power_devig(ph, pa_)
            books.setdefault(bk, []).append(p_home if straight >= swapped else 1 - p_home)
        books = {k: float(np.mean(v)) for k, v in books.items()}
        # Polymarket's recorded order book (collector pm_quotes) in the 10 minutes before the cutoff: last ask per side
        asks = {}
        pmn = [(h, aw) for (bk, ev), (h, aw) in names.items() if bk == 'polymarket']
        for oc, ask, ts in db.execute("SELECT outcome, ask, ts_ms FROM pm_quotes WHERE match_id=? AND ts_ms BETWEEN ? AND ? "
                                      "ORDER BY ts_ms", (cm, (cut - 600) * 1000, cut * 1000)):
            if ask and 0 < ask < 1:
                asks[oc] = ask
        ask_a = ask_b = None
        if pmn and 'home' in asks and 'away' in asks:
            h, aw = pmn[0]
            straight = sim(h, r1['an']) + sim(aw, r1['bn']) >= sim(h, r1['bn']) + sim(aw, r1['an'])
            ask_a, ask_b = (asks['home'], asks['away']) if straight else (asks['away'], asks['home'])
        out.append({'mid': mid, 'day': r1['day'], 'win': a_won, 'pm_hist': pm_hist, 'books': books,
                    'ask_a': ask_a, 'ask_b': ask_b,
                    'tier': r1['tier'], 'mins_before_map': (r1['t'] - cut) / 60})
    db.close()
    rows = [o for o in out if o['pm_hist'] is not None and len([k for k in o['books'] if k not in ('polymarket', 'kalshi')]) >= 3]
    print(f'{len(out)} matches; with Polymarket + 3 or more books priced 10+ min before the start, none live: {len(rows)}; '
          f'margin removed {"proportionally" if PROPORTIONAL else "with the power method"}; fee {FEE} p (1-p)')
    from scores import metrics
    y = np.array([o['win'] for o in rows], dtype=float)
    med = np.array([np.median([v for k, v in o['books'].items() if k not in ('polymarket', 'kalshi')]) for o in rows])
    pmh = np.array([o['pm_hist'] for o in rows])
    for name, p in (('Polymarket (minute price)', pmh), ('bookmakers (median)', med)):
        m = metrics(p, y)
        print(f'  {name:26s} Brier {m["brier"]:.4f}  logloss {m["logloss"]:.4f}  right {m["acc"]:.1%}  calib err {m["calib_err"]:.3f}')
    for edge in (0.02, 0.04, 0.06, 0.08):
        n = ret = 0
        for o, b, pm in zip(rows, med, pmh):
            for side in (1, 0):
                q = pm if side else 1 - pm
                mine, cost = (b if side else 1 - b), q + 0.01 + FEE * q * (1 - q)
                if mine - cost >= edge and 0.05 <= cost <= 0.95:
                    n += 1
                    ret += (1 / cost if (o['win'] == 1) == (side == 1) else 0) - 1
        print(f'  bet toward the books, edge {edge:.2f}: {n:3d} bets, {ret / max(n, 1) * 100:+.1f}% a bet, ${ret:+.1f} at $1')
    ra = [(o, b) for o, b in zip(rows, med) if o['ask_a'] and o['ask_b']]
    print(f'  at the recorded ask (collector order book, {len(ra)} matches; spread a+b-1 median '
          f'{np.median([o["ask_a"] + o["ask_b"] - 1 for o, _ in ra]) * 100:.1f}c):')
    for edge in (0.0, 0.02, 0.04, 0.06):
        n = ret = 0
        for o, b in ra:
            for side in (1, 0):
                ask = o['ask_a'] if side else o['ask_b']
                mine = b if side else 1 - b
                cost = ask + FEE * ask * (1 - ask)
                if mine - cost >= edge and 0.05 <= cost <= 0.95:
                    n += 1
                    ret += (1 / cost if (o['win'] == 1) == (side == 1) else 0) - 1
        print(f'    edge {edge:.2f}: {n:3d} bets, {ret / max(n, 1) * 100:+.1f}% a bet, ${ret:+.1f} at $1')
    json.dump(out, open(os.path.join(CACHE, 'books_vs_pm.json'), 'w'))


if __name__ == '__main__':
    main()
