"""Wallet simulation of the best map rule: $100 from Mon 7 Sep 2026, a fixed $5 a bet (owner, 30 Nov 2026).

    python sim.py      -> out/sim_wallet.json + summary

Bets = the strict forward test (losers.collect: each week's model fitted only on earlier weeks, teams + map names,
$20k+ map markets, price 5 min before the match + 2c + fee, model ahead by 6c+). Rules:
  best      underdog only (price under 50c), not both teams top 50, no 10+ point move of the match price against our
            team in the last 3 hours
  all       every 6c bet, no filters
Each bet locks $5 from 5 minutes before the match until its map ends (taken as start + 1 h); with less than $5 free the
bet is skipped. Payout = $5 / cost per share if the team won.
"""
import json
import math
import os
import sys

import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
CACHE = os.path.join(HERE, 'cache')
sys.path.insert(0, HERE)
import edge as E  # noqa: E402
import losers as L  # noqa: E402
from compare import price_at  # noqa: E402

STAKE, START_CASH = 5.0, 100.0


def late_moves(bets):
    maps = json.load(open(os.path.join(CACHE, 'maps.json')))
    first = {r['mid']: r for r in maps if r['n'] == 1}
    tied = E.tie(E.events(), [r for r in maps if r['day'] >= E.TIE_FROM])
    move = {}
    for e, mid, flip in tied:
        mw = [m for m in e['markets'] if m['type'] == 'moneyline' and m['tokens']]
        if not mw or mid not in first:
            continue
        f = os.path.join(CACHE, 'pm_prices', f"{mw[0]['tokens'][0]}.json")
        if not os.path.exists(f):
            continue
        h = json.load(open(f))
        t0 = first[mid]['t']
        p1, _ = price_at(h, t0 - 300)
        p0, _ = price_at(h, t0 - 3 * 3600)
        if p1 is not None and p0 is not None:
            move[mid] = ((1 - p1) - (1 - p0)) if flip else (p1 - p0)
    for b in bets:
        mv = move.get(b['mid'])
        b['move_us'] = None if mv is None else (mv if b['side_a'] else -mv)
        b['t_place'] = first[b['mid']]['t'] - 300
        b['t_settle'] = b['t'] + 3600
    return bets


def run(bets):
    ev = []
    for i, b in enumerate(bets):
        ev.append((b['t_place'], 1, i))
        ev.append((b['t_settle'], 0, i))
    ev.sort()
    cash, locked, placed = START_CASH, 0.0, set()
    curve, skipped, peak, maxdd, low = [], 0, START_CASH, 0.0, START_CASH
    for t, kind, i in ev:
        b = bets[i]
        if kind == 1:
            if cash >= STAKE:
                cash -= STAKE
                locked += STAKE
                placed.add(i)
            else:
                skipped += 1
        elif i in placed:
            locked -= STAKE
            cash += STAKE * (1 + b['ret'])
            eq = cash + locked
            peak = max(peak, eq)
            maxdd = max(maxdd, peak - eq)
            low = min(low, eq)
            curve.append((t, round(eq, 2)))
    pl = [bets[i] for i in placed]
    return {'final': cash + locked, 'bets': len(pl), 'skipped': skipped, 'won': sum(b['won'] for b in pl),
            'staked': STAKE * len(pl), 'profit': sum(STAKE * b['ret'] for b in pl), 'maxdd': maxdd, 'low': low,
            'curve': curve}


def main():
    bets = late_moves(L.collect(0.06))
    best = [b for b in bets if b['price'] < 0.5 and not ((b['rank_us'] or 999) <= 50 and (b['rank_them'] or 999) <= 50)
            and not (b['move_us'] is not None and b['move_us'] <= -0.10)]
    out = {}
    import time
    for name, bs in (('best rule', best), ('all 6c bets, no filters', bets)):
        r = run(sorted(bs, key=lambda b: b['t_place']))
        out[name] = r
        print(f'\n{name.upper()}: $100 -> ${r["final"]:.2f} ({r["profit"]:+.2f})  |  {r["bets"]} bets of $5 '
              f'(${r["staked"]:.0f} staked), won {r["won"]} ({r["won"] / max(r["bets"], 1):.0%}), '
              f'{r["profit"] / max(r["staked"], 1) * 100:+.1f}% a bet  |  deepest drop ${r["maxdd"]:.2f}, lowest wallet '
              f'${r["low"]:.2f}, skipped for lack of cash {r["skipped"]}')
        wk = {}
        for t, eq in r['curve']:
            k = int((t - 1788739200) // (7 * 86400))          # weeks from Mon 7 Sep 2026 00:00 UTC
            wk[k] = eq
        line, last = [], START_CASH
        for k in range(12):
            if k in wk:
                last = wk[k]
            line.append(f'{time.strftime("%d %b", time.gmtime(1788739200 + k * 7 * 86400))} ${last:.0f}')
        print('   wallet at the end of each week: ' + ' | '.join(line))
    json.dump(out, open(os.path.join(HERE, 'out', 'sim_wallet.json'), 'w'))


if __name__ == '__main__':
    main()
