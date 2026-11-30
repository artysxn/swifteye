"""Stress tests of 1/8 Kelly on the best map rule (owner, 30 Nov 2026).

    python kelly_tests.py      (Sep-Nov bets from losers.collect / sim.late_moves)

1. Settings around the chosen ones, on the real sequence of bets: Kelly fraction 1/12, 1/8, 1/6; cap 5 / 10 / 15% of
   the wallet a bet; minimum edge 4 / 6 / 8c; paying 2c or 3c over the minute price; late-move filter on / off.
2. Luck: 5,000 replays from $100, (a) the 249 bets drawn again with replacement in random order, (b) whole WEEKS drawn
   again with replacement (keeps bad stretches like November together): end wallet, deepest drop, chance to finish
   below $100, chance to touch $50.
"""
import json
import os
import sys

import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import losers as L  # noqa: E402
import sim  # noqa: E402
import sizing as Z  # noqa: E402


def best_rule(bets, edge=0.06, late=True):
    """edge = the model's chance minus (price + the extra cents paid), as in losers.collect"""
    return sorted([b for b in bets if b['mine'] - (b['price'] + L.SLIP) >= edge - 1e-9 and b['price'] < 0.5
                   and not ((b['rank_us'] or 999) <= 50 and (b['rank_them'] or 999) <= 50)
                   and not (late and b['move_us'] is not None and b['move_us'] <= -0.10)], key=lambda b: b['t_place'])


def seq_kelly(rets_costs_mines, k=0.125, cap=0.10, start=100.0):
    """Sequential (one bet at a time) Kelly path; returns end wallet, deepest drop share, lowest wallet."""
    w, peak, dd, low = start, start, 0.0, start
    for ret, cost, mine in rets_costs_mines:
        fr = max(0.0, min(k * (mine - cost) / (1 - cost), cap))
        s = fr * w
        w += s * ret
        peak = max(peak, w)
        dd = max(dd, (peak - w) / peak)
        low = min(low, w)
    return w, dd, low


def main():
    rows = []
    for slip in (0.02, 0.03):
        L.SLIP = slip
        allb = sim.late_moves(L.collect(0.04))
        for edge in (0.04, 0.06, 0.08):
            L.SLIP = slip
            for late in (True, False):
                bets = best_rule(allb, edge, late)
                for kf, kl in ((1 / 12, '1/12'), (1 / 8, '1/8'), (1 / 6, '1/6')):
                    for cap in (0.05, 0.10, 0.15):
                        r = Z.run(bets, Z.kelly(kf, cap))
                        rows.append((slip, edge, late, kl, cap, len(bets), r))
    print('1. SETTINGS AROUND THE CHOSEN ONE (real sequence, $100 from 7 Sep; chosen = +2c, 6c edge, late filter, 1/8, 10%)')
    print(f'   {"cost":>5s} {"edge":>5s} {"late":>5s} {"kelly":>5s} {"cap":>4s} {"bets":>5s} {"end":>10s} {"drop":>6s} {"Nov":>10s}')
    for slip, edge, late, kl, cap, n, r in rows:
        if kl == '1/8' or (slip == 0.02 and edge == 0.06 and late):
            mark = '  <- chosen' if (slip, round(edge, 2), late, kl, cap) == (0.02, 0.06, True, '1/8', 0.10) else ''
            print(f'   +{slip * 100:.0f}c {edge * 100:4.0f}c {"on" if late else "off":>5s} {kl:>5s} {cap:4.0%} {n:5d} '
                  f'${r["final"]:9.2f} {r["maxdd_pct"]:6.0%} {r["nov"]:+10.2f}{mark}')
    # 2. luck
    L.SLIP = 0.02
    bets = best_rule(sim.late_moves(L.collect(0.06)))
    trip = [(b['ret'], b['cost'], b['mine']) for b in bets]
    rng = np.random.default_rng(7)
    res = []
    for _ in range(5000):
        pick = rng.integers(0, len(trip), len(trip))
        res.append(seq_kelly([trip[i] for i in pick]))
    weeks = {}
    for b in bets:
        weeks.setdefault(int((b['t_place'] - sim_start()) // (7 * 86400)), []).append((b['ret'], b['cost'], b['mine']))
    wk = sorted(weeks)
    res_w = []
    for _ in range(5000):
        seq = []
        for k in rng.choice(wk, len(wk)):
            seq += weeks[k]
        res_w.append(seq_kelly(seq))
    print(f'\n2. LUCK: 5,000 replays of 1/8 Kelly (cap 10%) from $100 over the same number of bets ({len(bets)})')
    for lab, rr in (('bets drawn again', res), ('whole weeks drawn again', res_w)):
        e = np.array([x[0] for x in rr])
        d = np.array([x[1] for x in rr])
        lo = np.array([x[2] for x in rr])
        print(f'   {lab:24s} end wallet: 5% ${np.percentile(e, 5):7.0f} | 25% ${np.percentile(e, 25):7.0f} | median '
              f'${np.median(e):7.0f} | 75% ${np.percentile(e, 75):7.0f} | 95% ${np.percentile(e, 95):7.0f}; '
              f'deepest drop median {np.median(d):.0%}, worst 5% {np.percentile(d, 95):.0%}; '
              f'ends below $100 {np.mean(e < 100):.1%}; touches $50 {np.mean(lo <= 50):.1%}')
    # the same with the edge halved (if the model is only half as good as it looks)
    half = [(r_ if False else None) for r_ in ()]
    res_h = []
    for _ in range(5000):
        pick = rng.integers(0, len(bets), len(bets))
        seq = []
        for i in pick:
            b = bets[i]
            # halve the realised profit per bet: keep the losers, shrink the winners' payout towards break-even
            seq.append((b['ret'] - 0.5 * np.mean([x['ret'] for x in bets]), b['cost'], b['mine']))
        res_h.append(seq_kelly(seq))
    e = np.array([x[0] for x in res_h])
    print(f'   {"if the edge were half":24s} end wallet: 5% ${np.percentile(e, 5):7.0f} | median ${np.median(e):7.0f} | '
          f'95% ${np.percentile(e, 95):7.0f}; ends below $100 {np.mean(e < 100):.1%}')


def sim_start():
    return 1788739200


if __name__ == '__main__':
    main()
