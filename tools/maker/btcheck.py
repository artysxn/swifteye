"""The second test for the overnight loop (26-27 Nov 2026): rule variants on the BACKTEST (backtest4.Sim4, makerlib's wallet
replay with the live rules), 17-23 Nov, with WALK-FORWARD calls (each day's calls from a model trained on earlier days only:
research/lab/makersteer_causal_bt4_calls.npy), so unlike the one-engine replay on these days the calls are out of sample.

  python -I tools/maker/btcheck.py --variants ~/swifteye/simbatch/b1_variants.json [--only sp4 cap3 ...]

Base = maker_freal's config (5.1 shares, $50, 0.75c, 2 deep, 5c entries, 2c sales, late cutoffs, no hockey buys in the first hour).
Settings this backtest has: min_spread_c, exit_min_spread_c, cap_orders, min_call_c, base_shares, late_cutoff_min,
early_cutoff_min, price_lo/price_hi. Other settings (hold, throttle, smart exit, exits after N s ...) are reported as not testable.
Per variant: $ / trades / won, and against the base game by game (90% range by resampling games, chance it is NOT better)."""
import argparse
import collections
import json
import os
import random
import sys

import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import realday as RD  # noqa: E402
import backtest4 as B4  # noqa: E402

H = os.path.expanduser('~/swifteye')
_LR, _live_rules = {}, B4.live_rules


def _cached_live_rules(S, db_path, since_ms=0, books_rule=True):       # the same per-game reads for every variant: once
    k = (id(S), since_ms, books_rule)
    if k not in _LR:
        _LR[k] = _live_rules(S, db_path, since_ms, books_rule)
    return _LR[k]


B4.live_rules = _cached_live_rules
TESTABLE = {'exit_min_call_c', 'narrow_spread_c', 'narrow_min_call_c', 'min_spread_c', 'exit_min_spread_c', 'cap_orders', 'min_call_c', 'base_shares', 'late_cutoff_min', 'early_cutoff_min', 'price_lo', 'price_hi', 'wallet'}


def masks(S, cfg):
    sport = np.array([S.sports[i] for i in S.spi])
    lm = S.col('q_live_min')
    ok = np.ones(len(S.Fm), bool)
    for sp, m in (cfg.get('early_cutoff_min') or {}).items():
        ok &= ~((sport == sp) & (lm < m))
    pr = S.col('q_price')
    ok &= (pr >= float(cfg.get('price_lo', 0.1)) - 1e-9) & (pr <= float(cfg.get('price_hi', 0.9)) + 1e-9)
    return ok


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--variants', required=True)
    ap.add_argument('--only', nargs='*')
    ap.add_argument('--out')
    ap.add_argument('--dump', help='write the base trades (entry ms, game, $, shares, to the result) to this JSON file and stop')
    a = ap.parse_args()
    variants = json.load(open(os.path.expanduser(a.variants)))
    if a.only:
        variants = {k: v for k, v in variants.items() if k in a.only}
    base = json.load(open(os.path.join(H, 'maker_freal', 'config.json')))
    S = RD.load('lab')
    P = np.load(os.path.join(H, 'research/lab/makersteer_causal_bt4_calls.npy'))
    S.set_days(sorted(set(S.rowday.tolist())))
    t0, t1 = float(S.tms[S.has].min()), float(S.tms.max()) + 1
    lines = []
    say = lambda s='': (lines.append(s), print(s, flush=True))

    def one(cfg):
        ex = masks(S, cfg)
        if cfg.get('narrow_spread_c'):          # entries also in narrower spreads, with a higher call there
            ex = ex & ((S.col('q_spread') >= float(cfg['min_spread_c']) - 1e-6) | (P > float(cfg.get('narrow_min_call_c', 1.5))))
            cfg = dict(cfg, min_spread_c=cfg['narrow_spread_c'])
        if cfg.get('exit_min_call_c') is not None:          # the model as the smart exit: a sale only where its call there is above X
            x = float(cfg['exit_min_call_c'])
            base_lr = _cached_live_rules
            def lr(S_, db_, since_ms=0, books_rule=True):
                d = dict(base_lr(S_, db_, since_ms, books_rule))
                d['exit_mask'] = d['exit_mask'] & ~(P <= x)          # no call there (NaN): allowed, as before
                return d
            B4.live_rules = lr
            try:
                return RD.run(S, P, cfg, t0, t1, extra=ex)
            finally:
                B4.live_rules = base_lr
        return RD.run(S, P, cfg, t0, t1, extra=ex)
    tb = one(base)
    if a.dump:
        json.dump([[t[0], t[2], t[3], t[7], t[4]] for t in tb], open(os.path.expanduser(a.dump), 'w'))
        print(f'{len(tb)} base trades, ${sum(t[3] for t in tb):+.2f}, written to {a.dump}')
        return
    bg = collections.defaultdict(float)
    for t in tb:
        bg[t[2]] += t[3]
    say(f'BACKTEST 17-23 Nov (walk-forward calls), base = maker_freal rules: {len(tb)} trades, ${sum(t[3] for t in tb):+.2f}, won {sum(t[3] > 0 for t in tb) / max(len(tb), 1):.0%}')
    say(f'{"variant":14s} | {"$":>8s} | trades | won | c a share | vs base game by game (90% range) | not better')
    res = {}
    for n, v in variants.items():
        bad = sorted(set(v) - TESTABLE)
        if bad:
            say(f'{n:14s} | not testable here ({", ".join(bad)})')
            continue
        cfg = dict(base)
        cfg.update(v)
        tv = one(cfg)
        vg = collections.defaultdict(float)
        for t in tv:
            vg[t[2]] += t[3]
        gs = sorted(set(bg) | set(vg))
        diff = [vg[g] - bg[g] for g in gs]
        rng = random.Random(11)
        xs = sorted(sum(rng.choice(diff) for _ in diff) for _ in range(3000)) if diff else [0.0] * 3000
        nb = sum(x <= 0 for x in xs) / len(xs)
        sh = sum(t[7] for t in tv)
        tot = sum(t[3] for t in tv)
        res[n] = dict(total=tot, vs_base=sum(diff), not_better=nb, trades=len(tv))
        say(f'{n:14s} | {tot:+8.2f} | {len(tv):6d} | {sum(t[3] > 0 for t in tv) / max(len(tv), 1):3.0%} | {100 * tot / max(sh, 1e-9):+9.2f} | {sum(diff):+8.2f} [{xs[150]:+6.2f} .. {xs[2850]:+6.2f}] | {nb:4.0%}')
    if a.out:
        open(os.path.expanduser(a.out), 'w', encoding='utf-8').write('\n'.join(lines) + '\n')
        json.dump(res, open(os.path.expanduser(a.out) + '.json', 'w'), indent=1)


if __name__ == '__main__':
    main()
