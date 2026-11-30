"""The frozen best rule + 1/8 Kelly on July-August, never used for anything (owner, 30 Nov 2026).

    python julaug.py      (after pm_hist.py fetched Jul-Aug, edge.py / vs_pm.py rebuilt)

Rule, exactly as chosen on Sep-Nov: teams + map names model (each week fitted only on earlier weeks, from 15 Jun),
$20k+ map markets, price 5 min before the match + 2c + fee, model ahead by 6c+, underdog only (under 50c), not both
teams top 50, no 10+ point move of the match price against our team in the last 3 hours. Stakes: 1/8 Kelly of the
wallet (at most 10% a bet) and, for reference, a fixed $5. $100 from Mon 6 Jul; 9 weeks to Sun 6 Sep. Then one run
from 6 Jul straight through to 29 Nov (21 weeks).
"""
import json
import os
import sys
import time

import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import strength as S  # noqa: E402
import losers as L  # noqa: E402
import sim  # noqa: E402
import sizing as Z  # noqa: E402
from scores import metrics  # noqa: E402

JUL6 = S.epoch('2026-07-06')


def rule(bets):
    return sorted([b for b in bets if b['price'] < 0.5 and not ((b['rank_us'] or 999) <= 50 and (b['rank_them'] or 999) <= 50)
                   and not (b['move_us'] is not None and b['move_us'] <= -0.10)], key=lambda b: b['t_place'])


def weekly(bets, stake_fn, start):
    """Wallet at the end of each week (Kelly or fixed), sequential settlement as in sizing.run."""
    out = []
    k = 0
    while True:
        t1 = start + (k + 1) * 7 * S.DAY
        part = [b for b in bets if b['t_settle'] < t1]
        if not part and k > 30:
            break
        r = Z.run(part, stake_fn)
        out.append((time.strftime('%d %b', time.gmtime(start + k * 7 * S.DAY)), r['final'], len(part)))
        if len(part) == len(bets):
            break
        k += 1
    return out


def main():
    allb = sim.late_moves(L.collect(0.06, start=JUL6, weeks=9))
    best = rule(allb)
    vp = json.load(open(os.path.join(HERE, 'cache', 'vs_pm.json')))
    jul = [o for o in vp if '2026-07-06' <= o['day'] < '2026-09-07']
    print(f'July-August: {len(jul)} maps with a Polymarket price 5 min before the match '
          f'({sum(1 for o in jul if o["vol"] >= 20000)} liquid); 6c bets {len(allb)}, after the rule {len(best)}')
    if jul:
        y = np.array([o['win'] for o in jul], dtype=float)
        a, b = metrics([o['model'] for o in jul], y), metrics([o['pm'] for o in jul], y)
        print(f'  accuracy (sides model of vs_pm.py): model Brier {a["brier"]:.4f} / {a["acc"]:.1%}, '
              f'Polymarket {b["brier"]:.4f} / {b["acc"]:.1%}')
    for name, fn in (('1/8 Kelly (cap 10%)', Z.kelly(0.125, 0.10)), ('fixed $5', lambda b, eq: 5.0)):
        r = Z.run(best, fn)
        won = sum(b['won'] for b in best)
        print(f'\n{name}: $100 -> ${r["final"]:.2f} on {r["bets"]} bets (won {won}, '
              f'{sum(b["ret"] for b in best) / max(len(best), 1) * 100:+.1f}% a bet), deepest drop ${r["maxdd"]:.2f} '
              f'({r["maxdd_pct"]:.0%}), lowest ${r["low"]:.2f}')
        print('   week ends: ' + ' | '.join(f'{d} ${v:.0f}' for d, v, n in weekly(best, fn, JUL6)))
    # straight through: 6 Jul -> 29 Nov
    later = rule(sim.late_moves(L.collect(0.06)))
    both = sorted(best + later, key=lambda b: b['t_place'])
    r = Z.run(both, Z.kelly(0.125, 0.10))
    print(f'\n6 JUL -> 29 NOV, 1/8 Kelly: $100 -> ${r["final"]:.2f} on {r["bets"]} bets, deepest drop {r["maxdd_pct"]:.0%}, '
          f'lowest ${r["low"]:.2f}')
    json.dump({'julaug': [dict(b) for b in best]}, open(os.path.join(HERE, 'out', 'julaug_bets.json'), 'w'))


if __name__ == '__main__':
    main()
