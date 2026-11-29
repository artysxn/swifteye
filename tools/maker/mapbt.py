"""Backtest of resting orders on map-winner markets (owner, 27 Nov 2026). The bot's way of trading, on a map market:
  - a decision at every recorded change of the map market's book; orders are live 0.6 s after the data they were decided on;
  - entries: a buy a cent above the best bid and/or a sale a cent under the best ask (= a buy of the other team), only where the
    spread is S cents or more, the middle inside lo..hi, and the entry's signal allows it; base 10.2 shares, at most 2 lots a side;
  - a fill: a public taker trade at or through our price while our order is live (we are a cent better than the book, so first in
    line), up to our size; trade times are data-api whole seconds, moved 3 s earlier (they lag the book ~3 s), and our order has
    to be live from 1 s before that until then;
  - the sale: a cent inside the other side where the spread is 2c+ (the shares are sellable 0.65 s after the fill); under 5 shares
    nothing can be offered (Polymarket's minimum), so they wait; whatever is held at the end is settled at the map's result.
Every price in the recorded team's frame; a sale of it = a buy of the other team (same profit).

  python -I tools/maker/mapbt.py --grid            # the rule grid, chosen on the early days, judged on the late ones
  python -I tools/maker/mapbt.py --rule '{"S": 5}'  # one rule, by day and by sport

Only decided maps count (both halves of a result known). Reads research/mapdata/g*.pkl."""
import argparse
import collections
import itertools
import json
import os
import random
import sys
import time

import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import mappat as MP  # noqa: E402

DEBUG = []
BASE = dict(S=4, lo=0.10, hi=0.90, shares=10.2, lots=2, exit_sp=2, sides='both', sig=None, sig_min=0.0, live_ms=600, settle_ms=650,
            lag_ms=3000, slack_ms=1000, sports=None, maps=None, no_entry_after_s=None, give_up_s=None)


def signal(name, ctx, s):
    """The entry's signal for side s (+1 buy the recorded team, -1 sell it); None = no signal rule."""
    if name is None:
        return 1.0
    if name == 'main120':          # the match winner moved our way in the last 120 s (cents)
        return ctx['main120'] * s if ctx['main120'] is not None else None
    if name == 'main30':
        return ctx['main30'] * s if ctx['main30'] is not None else None
    if name == 'own120':           # the map market itself moved our way (momentum) / against (reversal: use sig_min < 0 ... )
        return ctx['own120'] * s if ctx['own120'] is not None else None
    if name == 'rev120':           # the map market moved AGAINST this side in the last 120 s: offer after the move (reversal)
        return -ctx['own120'] * s if ctx['own120'] is not None else None
    if name == 'rev30':
        return -ctx['own30'] * s if ctx['own30'] is not None else None
    if name == 'mrev120':          # the match winner moved against this side in the last 120 s
        return -ctx['main120'] * s if ctx['main120'] is not None else None
    if name == 'fgap':             # Fonbet's map price above our side's middle
        return ctx['fgap'] * s if ctx['fgap'] is not None else None
    raise ValueError(name)


def sim(g, mp, c):
    """One map market -> closed trades [(day, game, pnl $, shares, how, entry ms, sport)]."""
    if mp['result'] is None or len(mp['book']) == 0 or len(mp['trades']) == 0:
        return []
    if c['sports'] and g['sport'] not in c['sports']:
        return []
    if c['maps'] and mp['map'] not in c['maps']:
        return []
    bk, tr = mp['book'], mp['trades']
    main = MP.Series(g['main'])
    fon = g['fonbet'].get(mp['map']) if mp['map'] is not None else None
    fs = MP.Series(fon, 600_000) if fon is not None and len(fon) else None
    bks = MP.Series(bk)
    # events: book rows (decisions) and trades (fills), in time order
    tt = tr[:, 0] * 1000 - c['lag_ms']
    ev = sorted([(bk[i, 0], 0, i) for i in range(len(bk))] + [(tt[j], 1, j) for j in range(len(tr))])
    orders = {}            # side -> dict(px, size, live_from, live_to, kind)   (live_to None = still live)
    hist = []              # pulled orders: (side, px, live_from, live_to, size_left_ref)
    lots = []              # [shares (+ long / - short), price, fill ms]
    cash = 0.0
    out = []
    first_ms = bk[0, 0]

    def pos():
        return sum(l[0] for l in lots)

    def want_orders(t, row):
        bid, ask = row[1], row[2]
        if np.isnan(bid) or np.isnan(ask):
            return {}
        sp = round(100 * (ask - bid))
        m = (bid + ask) / 2
        w = {}
        p = pos()
        if abs(p) >= 5 - 1e-9 and sp >= c['exit_sp'] and t - max(l[2] for l in lots) >= c['settle_ms']:
            s = -1 if p > 0 else 1                       # the sale side
            px = round(ask - 0.01, 2) if s < 0 else round(bid + 0.01, 2)
            w[s] = dict(px=px, size=round(abs(p), 2), kind='exit')
        if sp < c['S'] or not (c['lo'] <= m <= c['hi']):
            return w
        if c['no_entry_after_s'] is not None and (t - first_ms) / 1000 > c['no_entry_after_s']:
            return w
        ctx = None
        for s in (1, -1):
            if s in w or (c['sides'] == 'buy' and s < 0) or (c['sides'] == 'sell' and s > 0):
                continue
            if p * s < 0:                                # holding the other side: its sale is the order there
                continue
            if abs(p + s * c['shares']) > c['lots'] * c['shares'] + 1e-9:
                continue
            if c['sig']:
                if ctx is None:
                    ctx = context(t, row)
                v = signal(c['sig'], ctx, s)
                if v is None or not v > c['sig_min']:
                    continue
            w[s] = dict(px=round(bid + 0.01, 2) if s > 0 else round(ask - 0.01, 2), size=c['shares'], kind='entry')
        return w

    def context(t, row):
        m0 = (row[1] + row[2]) / 2
        ctx = {}
        for W in (30, 120):
            if mp['side']:
                b0, b1 = MP.mid(main.at(t - W * 1000)), MP.mid(main.at(t))
                ctx[f'main{W}'] = None if b0 is None or b1 is None else 100 * mp['side'] * (b1 - b0)
            else:
                ctx[f'main{W}'] = None
            a0 = MP.mid(bks.at(t - W * 1000))
            ctx[f'own{W}'] = None if a0 is None else 100 * (m0 - a0)
        ctx['fgap'] = None
        if fs is not None and mp['side']:
            f = fs.at(t)
            if f is not None and not np.isnan(f[1]) and not np.isnan(f[2]) and f[1] > 1 and f[2] > 1:
                ph = (1 / f[1]) / (1 / f[1] + 1 / f[2])
                ctx['fgap'] = 100 * ((ph if mp['side'] > 0 else 1 - ph) - m0)
        return ctx

    for t, kind, i in ev:
        if kind == 0 and c['give_up_s'] and lots and not np.isnan(bk[i, 1]) and not np.isnan(bk[i, 2]):
            keep = []
            for l in lots:
                if t - l[2] >= c['give_up_s'] * 1000:
                    px = bk[i, 1] if l[0] > 0 else bk[i, 2]
                    out.append((time.strftime('%Y-%m-%d', time.localtime(l[2] / 1000)), g['match'], l[0] * (px - l[1]), abs(l[0]), 'give-up', l[2], g['sport']))
                else:
                    keep.append(l)
            lots[:] = keep
        if kind == 0:
            w = want_orders(t, bk[i])
            for s in (1, -1):
                o, n = orders.get(s), w.get(s)
                if o and n and abs(o['px'] - n['px']) < 1e-9 and o['kind'] == n['kind']:
                    o['size'] = n['size'] if n['kind'] == 'exit' else o['size']
                    continue
                if o:
                    o['live_to'] = t + c['live_ms']
                    hist.append((s, o))
                    del orders[s]
                if n:
                    orders[s] = dict(n, live_from=t + c['live_ms'], live_to=None, left=n['size'])
        else:
            _, p, td, n = tr[i]
            s = -int(td)                                  # the resting side a taker trade can fill
            cands = [o for (ss, o) in hist if ss == s and o['live_to'] is not None and o['live_to'] > t and o['live_from'] <= t - c['slack_ms']]
            o = orders.get(s)
            if o and o['live_from'] <= t - c['slack_ms']:
                cands.append(o)
            hist = [(ss, oo) for (ss, oo) in hist if oo['live_to'] > t - 5000]
            for o in cands:
                if o['left'] <= 1e-9:
                    continue
                if (s > 0 and p <= o['px'] + 1e-9) or (s < 0 and p >= o['px'] - 1e-9):
                    q = min(n, o['left'])
                    if c.get('debug'):
                        DEBUG.append((t, s, o['px'], q, o['kind'], p, o['live_from'], o['live_to']))
                    o['left'] -= q
                    n -= q
                    sh = s * q
                    # net against the lots held (oldest first): a sale closes, an entry adds
                    rem = sh
                    while rem and lots and np.sign(lots[0][0]) == -np.sign(rem):
                        take = min(abs(lots[0][0]), abs(rem))
                        pnl = take * (o['px'] - lots[0][1]) * np.sign(lots[0][0])
                        out.append((time.strftime('%Y-%m-%d', time.localtime(lots[0][2] / 1000)), g['match'], pnl, take, 'sale' if o['kind'] == 'exit' else 'other side', lots[0][2], g['sport']))
                        lots[0][0] -= np.sign(lots[0][0]) * take
                        rem -= np.sign(rem) * take
                        if abs(lots[0][0]) < 1e-9:
                            lots.pop(0)
                    if abs(rem) > 1e-9:
                        lots.append([rem, o['px'], t])
                    if n <= 1e-9:
                        break
    R = float(mp['result'])
    for sh, px, ft in lots:
        out.append((time.strftime('%Y-%m-%d', time.localtime(ft / 1000)), g['match'], sh * (R - px), abs(sh), 'result', ft, g['sport']))
    return out


def run(c, games):
    T = []
    for g in games:
        for mp in g['maps']:
            T += sim(g, mp, c)
    return T


def summary(T, split):
    e = [t for t in T if t[0] < split]
    l = [t for t in T if t[0] >= split]
    f = lambda L: (sum(t[2] for t in L), len(L), sum(t[3] for t in L), sum(t[2] > 0 for t in L))
    return f(e), f(l), f(T)


def by_game_range(T, seed=3):
    gs = collections.defaultdict(float)
    for t in T:
        gs[t[1]] += t[2]
    v = list(gs.values())
    if len(v) < 5:
        return None
    rng = random.Random(seed)
    xs = sorted(sum(rng.choice(v) for _ in v) for _ in range(2000))
    return xs[100], xs[1900], sum(x <= 0 for x in xs) / len(xs)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--split', default='2026-11-24')
    ap.add_argument('--grid', action='store_true')
    ap.add_argument('--rule', default='{}')
    a = ap.parse_args()
    t0 = time.time()
    games = list(MP.load())
    nm = sum(1 for g in games for mp in g['maps'] if mp['result'] is not None)
    print(f'{len(games)} games, {nm} decided map markets ({time.time() - t0:.0f} s to load); early days < {a.split} <= late days', flush=True)
    if not a.grid:
        c = dict(BASE, **json.loads(a.rule))
        T = run(c, games)
        (ep, en, es, ew), (lp, ln, ls, lw), (tp, tn, ts, tw) = summary(T, a.split)
        print(f'rule {json.dumps({k: v for k, v in c.items() if BASE.get(k) != v} or "base")}: {tn} closed, won {tw / max(tn, 1):.0%}, ${tp:+.2f} ({100 * tp / max(ts, 1e-9):+.2f}c a share); early ${ep:+.2f} ({en}), late ${lp:+.2f} ({ln})')
        r = by_game_range(T)
        if r:
            print(f'   by game, 90% range ${r[0]:+.2f} .. ${r[1]:+.2f}, chance it is not above 0: {r[2]:.0%}')
        days = collections.defaultdict(lambda: [0.0, 0])
        for t in T:
            days[t[0]][0] += t[2]
            days[t[0]][1] += 1
        print('   by day: ' + ' | '.join(f'{d[5:]} ${v[0]:+.2f} ({v[1]})' for d, v in sorted(days.items())))
        how = collections.defaultdict(lambda: [0.0, 0])
        for t in T:
            how[t[4]][0] += t[2]
            how[t[4]][1] += 1
        print('   by close: ' + ' | '.join(f'{k} ${v[0]:+.2f} ({v[1]})' for k, v in how.items()))
        sp = collections.defaultdict(lambda: [0.0, 0])
        for t in T:
            sp[t[6]][0] += t[2]
            sp[t[6]][1] += 1
        print('   by sport: ' + ' | '.join(f'{k} ${v[0]:+.2f} ({v[1]})' for k, v in sorted(sp.items(), key=lambda x: -x[1][1])))
        return
    grid = []
    for S, (sig, smin), gu in itertools.product((4, 6, 9), ((None, 0.0), ('rev120', 1.0), ('rev120', 3.0), ('mrev120', 1.0)), (None, 60, 300)):
        grid.append(dict(S=S, sig=sig, sig_min=smin, give_up_s=gu))
    for v in ({'S': 4, 'lo': 0.3, 'hi': 0.7}, {'S': 4, 'lo': 0.3, 'hi': 0.7, 'sig': 'rev120', 'sig_min': 1.0, 'give_up_s': 300},
              {'S': 6, 'sports': ['cs2']}, {'S': 6, 'sports': ['dota2']}, {'S': 6, 'sports': ['valorant']}, {'S': 4, 'lots': 1, 'give_up_s': 120}):
        grid.append(v)
    res = []
    print(f'{"rule":46s} | {"early $":>8s} {"n":>4s} | {"late $":>8s} {"n":>4s} | {"c/sh late":>9s} | late by game 90% range', flush=True)
    for v in grid:
        c = dict(BASE, **v)
        T = run(c, games)
        (ep, en, es, ew), (lp, ln, ls, lw), _ = summary(T, a.split)
        r = by_game_range([t for t in T if t[0] >= a.split])
        res.append((ep, v, lp))
        print(f'{json.dumps(v):46s} | {ep:+8.2f} {en:4d} | {lp:+8.2f} {ln:4d} | {100 * lp / max(ls, 1e-9):+9.2f} | ' + (f'{r[0]:+.2f} .. {r[1]:+.2f} (not above 0: {r[2]:.0%})' if r else ''), flush=True)
    best = max(res, key=lambda x: x[0])
    print(f'\nchosen on the EARLY days: {json.dumps(best[1])} -> early ${best[0]:+.2f}; on the LATE days ${best[2]:+.2f}')


if __name__ == '__main__':
    main()
