"""Resting orders on BOTH sides of a game at once (25 Nov 2026, owner: "investigate resting orders on both sides
instantly (or for both teams at different times)").

Buying one team below the middle and selling it above the middle at the same time (= buying the other team) is the
plain market maker: when both fill, the spread is locked in whatever the result. The bots rest a side only where the
model expects a gain AND the bookmakers' last 30 s are not against it, so most of the time only one side rests.
Each variant below is the same wallet replay (four live rules, late-game rule, 1 s reaction, $175, 10 shares an order),
changing only which side may rest:
  as the bots     model > 0 and bookmakers not against, per side
  both, always    every side whenever the spread is 5c+ (no model, no bookmaker rule)
  bookmakers only no model: a side rests unless the bookmakers moved against it
  model only      no bookmaker rule: a side rests where the model expects a gain
  both + model    both sides whenever the model expects a gain on EITHER side (the other side comes along)
Also counted: ROUND TRIPS = a buy and a sale in the same game closed against each other by an exit fill.
  python -I tools/maker/two_sided.py
"""
import datetime as dt, json, os, sys
import numpy as np
HERE = os.path.dirname(os.path.abspath(__file__))
for d in ('.', '../signals', '../waves'): sys.path.insert(0, os.path.join(HERE, d))
import backtest4 as B4, makerlib as ML, makersteer as MS, model as MD
H = os.path.expanduser('~/swifteye')
rng = np.random.default_rng(0)


def other_side_positive(S, P):
    """For each fill row: does the model call the OTHER side positive at about the same second of the same game?"""
    out = np.zeros(len(S.Fm), bool)
    key = {}
    for i in np.flatnonzero(np.isfinite(P) & (P > 0)):
        key.setdefault((int(S.gm[i]), int(S.sg[i])), []).append(int(S.tms[i] // 1000))
    for k in key: key[k].sort()
    import bisect
    for i in range(len(S.Fm)):
        v = key.get((int(S.gm[i]), -int(S.sg[i])))
        if not v: continue
        u = int(S.tms[i] // 1000); j = bisect.bisect_left(v, u - 60)
        out[i] = j < len(v) and v[j] <= u + 60
    return out


def one_side_only(S, P):
    """True where this side's call is at least the other side's (both near the same second of the same game), so
    that only ONE side of a game ever rests: the better-called one."""
    import bisect
    calls = {}
    for i in np.flatnonzero(np.isfinite(P)):
        calls.setdefault((int(S.gm[i]), int(S.sg[i])), []).append((int(S.tms[i] // 1000), float(P[i])))
    for k in calls: calls[k].sort()
    keys = {k: [x[0] for x in v] for k, v in calls.items()}
    out = np.ones(len(S.Fm), bool)
    for i in np.flatnonzero(np.isfinite(P) & (P > 0)):
        k = (int(S.gm[i]), -int(S.sg[i]))
        v = calls.get(k)
        if not v: continue
        u = int(S.tms[i] // 1000); j = bisect.bisect_left(keys[k], u - 60)
        near = [c for t, c in v[j:j + 50] if t <= u + 60]
        if near and max(near) > P[i]:
            out[i] = False
    return out


def variants(S, P, base_entry):
    both_model = base_entry & ((np.isfinite(P) & (P > 0)) | other_side_positive(S, P))
    return {'as the bots (model + bookmakers)': (dict(rule='fam30'), base_entry & np.isfinite(P) & (P > 0)),
            'ONE side only (the better-called side)': (dict(rule='fam30'), base_entry & np.isfinite(P) & (P > 0) & one_side_only(S, P)),
            'both sides, always': (dict(rule='none'), base_entry),
            'both sides, bookmakers only': (dict(rule='fam30'), base_entry),
            'model only (no bookmaker rule)': (dict(rule='none'), base_entry & np.isfinite(P) & (P > 0)),
            'both sides when the model likes either': (dict(rule='fam30'), both_model)}


def run(S, entry, kw, LR, w0=175.0, days=None, t_from=None, undec=()):
    r = S.run(w0=w0, size=10.0, capm=2, entry_mask=entry, L=1, days=days, **kw, **LR)
    cl = r['closed']
    if t_from is not None:
        keep = np.array([not (h == 1 and int(S.sgame[int(g)]) in undec) for h, g in zip(cl[:, 3], cl[:, 4])], bool) if len(cl) else np.array([], bool)
        cl = cl[keep]
    exits = cl[cl[:, 3] == 0]
    return r, cl, len(exits)


def main():
    # ---- 17-23 Nov
    sig = os.path.join(H, 'research/lab')
    S = B4.Sim4(sig, 'makersteer_causal.npz'); P = np.load(os.path.join(sig, 'makersteer_causal_bt4_calls.npy'))
    rowday = S.rowday
    model_days = sorted({d_ for d_ in S.days_all if np.isfinite(P[rowday == d_]).any()})
    days = [d_ for d_ in S.days_all if d_ <= model_days[-1] and d_ in model_days]; S.set_days(days)      # model days only (18-23 Nov)
    LR = B4.live_rules(S, os.path.join(H, 'oddsfeed.db')); base = S.has & B4.late_ok(S)
    d1, d2 = [x for x in days if x <= '2026-11-20'], [x for x in days if x >= '2026-11-21']
    # ---- 24-25 Nov
    sig2 = os.path.join(H, 'research/live24')
    model = MD.Model(os.path.join(H, 'maker/model.npz')); nf = len(model.names); qL = MS.FN.index('q_L')
    S2 = B4.Sim4(sig2, 'makersteer_causal.npz')
    t_from = dt.datetime(2026, 11, 24, 18, 37).timestamp() * 1000
    c1 = MS.CONFIGS.index((0, 2, 1))
    P2 = np.full(len(S2.Fm), np.nan)
    for i in np.flatnonzero(S2.has & S2.live & (S2.tms >= t_from) & (S2.ci == c1)):
        row = np.nan_to_num(S2.FX[i, :nf]).astype(np.float64); row[qL] = 1.0; P2[i] = model.call(row)
    S2.set_days(sorted(set(S2.rowday[S2.tms >= t_from].tolist())))
    LR2 = B4.live_rules(S2, os.path.join(H, 'oddsfeed.db'), since_ms=t_from)
    base2 = S2.has & B4.late_ok(S2) & (S2.tms >= t_from)
    undec = {int(S2.sgame[g]) for g in range(S2.NG) if S2.swon[g] < 0}
    V1, V2 = variants(S, P, base), variants(S2, P2, base2)
    print('10 shares an order, four live rules + late-game rule, 1 s reaction, $175.')
    def wr(cl):
        if not len(cl): return 'no trades'
        w_, l_ = cl[cl[:, 0] > 1e-9, 0], cl[cl[:, 0] <= 1e-9, 0]
        ex, rs = cl[cl[:, 3] != 1], cl[cl[:, 3] == 1]
        return (f'won {100 * len(w_) / len(cl):3.0f}% | win ${w_.mean() if len(w_) else 0:+.2f}, loss ${l_.mean() if len(l_) else 0:+.2f} | ${cl[:, 0].sum() / len(cl):+.3f} a trade | '
                f'exits won {100 * np.mean(ex[:, 0] > 1e-9) if len(ex) else 0:3.0f}% (${ex[:, 0].sum():+.0f}), held to the result {100 * len(rs) / len(cl):3.0f}% won {100 * np.mean(rs[:, 0] > 1e-9) if len(rs) else 0:3.0f}% (${rs[:, 0].sum():+.0f})')
    WR = []
    print(f'   {"which side may rest":<40} | 18-23 Nov wallet (halves)            | trades, closed by exits, held to the result | against the bots      | live period 24-25 Nov')
    ref = None
    for name in V1:
        kw, m = V1[name]
        r, cl, nex = run(S, m, kw, LR)
        h1 = run(S, m, kw, LR, days=d1)[0]['final']; h2 = run(S, m, kw, LR, days=d2)[0]['final']
        if ref is None: ref = r
        dd, lo, hi = ML.paired(ref, r, rng)
        kw2, m2 = V2[name]
        r2, cl2, nex2 = run(S2, m2, kw2, LR2, t_from=t_from, undec=undec)
        WR.append((name, wr(cl), wr(cl2)))
        print(f'   {name:<40} | ${r["final"]:>7.2f} (${h1:>6.2f} / ${h2:>6.2f}) | {len(cl):>5}, {nex:>5}, {np.mean(cl[:, 3] == 1) * 100:3.0f}%            | '
              + ('the base             ' if r is ref else f'${dd:>+7.2f} [{lo:+.0f}..{hi:+.0f}]').ljust(21) + f' | ${cl2[:, 0].sum():>+7.2f} ({len(cl2)} trades, {np.mean(cl2[:, 3] == 1) * 100 if len(cl2) else 0:.0f}% to the result)')


    print('\nWIN RATES. 18-23 Nov:')
    for name, a_, _ in WR: print(f'   {name:<40} {a_}')
    print('Live period 24-25 Nov:')
    for name, _, b_ in WR: print(f'   {name:<40} {b_}')


if __name__ == '__main__':
    main()
