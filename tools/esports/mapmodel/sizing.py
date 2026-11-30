"""Confidence betting: the stake grows with the model's edge (owner, 30 Nov 2026).

    python sizing.py      -> comparison on the best-rule bets of sim.py ($100 from Mon 7 Sep)

edge = the model's chance minus the price; cost = price + 2c + fee (what one share really costs).
  fixed $5            the baseline (sim.py)
  tiers by edge       $3 at 6-10c, $5 at 10-15c, $8 at 15-25c, $12 at 25c+
  edge-proportional   $5 x edge / 12c, between $2 and $15
  Kelly 1/8, 1/4      a share of the wallet: k x (chance - cost) / (1 - cost), at most 10% / 15% of the wallet a bet
Every stake is locked until its map ends; a bet never takes more than the free cash.
"""
import json
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import losers as L  # noqa: E402
import sim  # noqa: E402

NOV = 1793577600          # Mon 2 Nov 2026 00:00 UTC


def run(bets, stake_fn):
    ev = []
    for i, b in enumerate(bets):
        ev.append((b['t_place'], 1, i))
        ev.append((b['t_settle'], 0, i))
    ev.sort()
    cash, locked, stakes = sim.START_CASH, 0.0, {}
    peak, maxdd, maxdd_pct, low, nov_start = sim.START_CASH, 0.0, 0.0, sim.START_CASH, None
    for t, kind, i in ev:
        b = bets[i]
        eq = cash + locked
        if nov_start is None and t >= NOV:
            nov_start = eq
        if kind == 1:
            s = min(stake_fn(b, eq), cash)
            if s >= 1.0:
                cash -= s
                locked += s
                stakes[i] = s
        elif i in stakes:
            s = stakes[i]
            locked -= s
            cash += s * (1 + b['ret'])
            eq = cash + locked
            peak = max(peak, eq)
            maxdd = max(maxdd, peak - eq)
            maxdd_pct = max(maxdd_pct, (peak - eq) / peak)
            low = min(low, eq)
    final = cash + locked
    return {'final': final, 'bets': len(stakes), 'staked': sum(stakes.values()), 'maxdd': maxdd, 'maxdd_pct': maxdd_pct,
            'low': low, 'nov': final - (nov_start or final), 'nov_start': nov_start or final,
            'avg_stake': sum(stakes.values()) / max(len(stakes), 1)}


def kelly(k, cap):
    def f(b, eq):
        c = b['cost']
        fr = (b['mine'] - c) / (1 - c)
        return max(0.0, min(k * fr, cap)) * eq
    return f


def main():
    bets = sim.late_moves(L.collect(0.06))
    best = sorted([b for b in bets if b['price'] < 0.5 and not ((b['rank_us'] or 999) <= 50 and (b['rank_them'] or 999) <= 50)
                   and not (b['move_us'] is not None and b['move_us'] <= -0.10)], key=lambda b: b['t_place'])
    schemes = [
        ('fixed $5', lambda b, eq: 5.0),
        ('tiers by edge ($3/5/8/12)', lambda b, eq: 3.0 if b['edge'] < 0.10 else 5.0 if b['edge'] < 0.15
         else 8.0 if b['edge'] < 0.25 else 12.0),
        ('edge-proportional ($2-15)', lambda b, eq: min(15.0, max(2.0, 5.0 * b['edge'] / 0.12))),
        ('Kelly 1/8 of the wallet', kelly(0.125, 0.10)),
        ('Kelly 1/4 of the wallet', kelly(0.25, 0.15)),
    ]
    print(f'{len(best)} best-rule bets, $100 from 7 Sep; edges: '
          f'6-10c {sum(1 for b in best if b["edge"] < .10)}, 10-15c {sum(1 for b in best if .10 <= b["edge"] < .15)}, '
          f'15-25c {sum(1 for b in best if .15 <= b["edge"] < .25)}, 25c+ {sum(1 for b in best if b["edge"] >= .25)}')
    print(f'  {"":28s} {"end":>9s} {"staked":>8s} {"avg bet":>8s} {"deepest drop":>17s} {"lowest":>8s} {"November":>16s}')
    out = {}
    for name, f in schemes:
        r = run(best, f)
        out[name] = r
        print(f'  {name:28s} ${r["final"]:8.2f} ${r["staked"]:7.0f} ${r["avg_stake"]:7.2f} '
              f'${r["maxdd"]:7.2f} ({r["maxdd_pct"]:4.0%}) ${r["low"]:7.2f} {r["nov"]:+8.2f} '
              f'({r["nov"] / r["nov_start"] * 100:+.0f}%)')
    # does a bigger edge really win more? return per bet by edge band, Sep-Oct and November
    print('\n  return per $ by edge band (the tiers rest on this):')
    for lab, lo, hi in (('6-10c', 0, .10), ('10-15c', .10, .15), ('15-25c', .15, .25), ('25c+', .25, 9)):
        for per, sel in (('Sep-Oct', lambda b: b['t_place'] < NOV), ('November', lambda b: b['t_place'] >= NOV)):
            s = [b for b in best if lo <= b['edge'] < hi and sel(b)]
            if s:
                print(f'    {lab:7s} {per:9s} {len(s):3d} bets {sum(b["ret"] for b in s) / len(s) * 100:+6.1f}%')
    json.dump(out, open(os.path.join(HERE, 'out', 'sizing.json'), 'w'), indent=1)


if __name__ == '__main__':
    main()
