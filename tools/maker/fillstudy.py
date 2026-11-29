"""Profits with realistic fills, and ways to fill more (26 Nov 2026, owner after the first real run: "remeasure the
profits with the fix in mind, then measure if there's a way to fill more, or faster, by either adjusting speed, fill
thresholds, holding longer, whatever").

The wallet replay (backtest4.Sim4: four live rules, late-game rule, $175 per bot), on the week 17-23 Nov (walk-forward
calls) and the live period since 24 Nov 18:37 (the deployed model), for bots A and F as configured, then variants:
  through only   drop the fills where the trade printed EXACTLY at our price (someone may have been at it before us:
                 the 5% of fills the queue could take away); every other fill printed through our price
  entry spread   rest entries in spreads of 3c / 4c / 6c+ instead of 5c+
  exit spread    rest the exit only in spreads of 3c+ instead of 2c+ (holds longer)
  2 s reaction   the order rests 2 s after the data instead of 1 s (what a slower bot loses)
The replay rests an order for every second its conditions hold, i.e. WITHOUT the live bot's pull-and-replace flicker.
  python -I tools/maker/fillstudy.py
"""
import datetime as dt, json, os, sys
import numpy as np
HERE = os.path.dirname(os.path.abspath(__file__))
for d in ('.', '../signals', '../waves'): sys.path.insert(0, os.path.join(HERE, d))
import backtest4 as B4, makersteer as MS, model as MD
H = os.path.expanduser('~/swifteye')
T_LIVE = dt.datetime(2026, 11, 24, 18, 37).timestamp() * 1000


def thru_mask(S):
    """False on fills that printed exactly at our price (one cent better than the old best): queue-sensitive."""
    F = S.Fm
    if F.shape[1] <= 14:
        return np.ones(len(F), bool)
    return ~((F[:, 12] == 0) & (F[:, 14] > 0.5))


def period1():
    sig = os.path.join(H, 'research/lab')
    S = B4.Sim4(sig, 'makersteer_causal.npz'); P = np.load(os.path.join(sig, 'makersteer_causal_bt4_calls.npy'))
    rowday = S.rowday
    model_days = sorted({d_ for d_ in S.days_all if np.isfinite(P[rowday == d_]).any()})
    days = [d_ for d_ in S.days_all if d_ <= model_days[-1]]; S.set_days(days)
    fam30 = S.col('fam_up30', 'fam_dn30')
    elig = S.cfg(0, 2, 1) & S.live & (S.spr >= 4.5) & (fam30 >= 0) & (P > 0)
    low27 = np.full(len(S.Fm), 0.5)
    for d_ in model_days:
        prev = elig & (rowday < d_)
        if prev.sum() >= 100: low27[rowday == d_] = np.quantile(P[prev], 0.27)
    no_model = np.isin(rowday, [d_ for d_ in days if d_ not in model_days]) & S.has
    late = B4.late_ok(S); LR = B4.live_rules(S, os.path.join(H, 'oddsfeed.db'))
    sizeA = np.where(np.nan_to_num(P) >= low27, 20.0, 10.0)
    entry = lambda line: ((np.isfinite(P) & (P > line)) | no_model) & late
    bots = {'A': dict(size_arr=sizeA, entry_mask=entry(0)), 'F': dict(size_arr=sizeA, entry_mask=entry(0.75))}
    return S, bots, LR, None


def period2():
    sig = os.path.join(H, 'research/live24')
    model = MD.Model(os.path.join(H, 'maker/model.npz')); nf = len(model.names); qL = MS.FN.index('q_L')
    S = B4.Sim4(sig, 'makersteer_causal.npz')
    P = np.full(len(S.Fm), np.nan)
    for L in (1, 2):
        cL = MS.CONFIGS.index((0, 2, L))
        for i in np.flatnonzero(S.has & S.live & (S.tms >= T_LIVE) & (S.ci == cL)):
            row = np.nan_to_num(S.FX[i, :nf]).astype(np.float64); row[qL] = 1.0; P[i] = model.call(row)
    S.set_days(sorted(set(S.rowday[S.tms >= T_LIVE].tolist())))
    LR = B4.live_rules(S, os.path.join(H, 'oddsfeed.db'), since_ms=T_LIVE)
    undec = {int(S.sgame[g]) for g in range(S.NG) if S.swon[g] < 0}
    bots = {}
    for k, folder in (('A', 'maker'), ('F', 'maker_f')):
        cfg = json.load(open(os.path.join(H, folder, 'config.json')))
        base, mult = float(cfg.get('base_shares', 10)), float(cfg.get('strong_mult', 2))
        entry = np.isfinite(P) & (P > float(cfg.get('min_call_c', 0.0))) & (S.tms >= T_LIVE) & B4.late_ok(S, B4.LATE_CUTOFF_MIN)
        bots[k] = dict(size=base, size_arr=np.where(np.nan_to_num(P) >= model.c0, base * mult, base), capm=2, entry_mask=entry)
    return S, bots, LR, undec


VARIANTS = [('as now', {}), ('through only (conservative)', dict(thru=True)),
            ('entry spread 4c+', dict(minsp=4)), ('entry spread 3c+', dict(minsp=3)), ('entry spread 6c+', dict(minsp=6)),
            ('exit spread 3c+ (hold longer)', dict(exit_minsp=3)), ('2 s reaction (slower)', dict(L=2)),
            ('entry 4c+ and through only', dict(minsp=4, thru=True))]


def run(S, kw, LR, undec, v):
    kw = dict(kw); LR = dict(LR)
    if v.get('thru'):
        t = thru_mask(S)
        kw['entry_mask'] = kw['entry_mask'] & t
        LR['exit_mask'] = LR['exit_mask'] & t
    r = S.run(w0=175.0, L=v.get('L', 1), minsp=v.get('minsp', 5), exit_minsp=v.get('exit_minsp', 2), **kw, **LR)
    cl = r['closed']
    if undec is not None and len(cl):
        cl = cl[np.array([not (h == 1 and int(S.sgame[int(g)]) in undec) for h, g in zip(cl[:, 3], cl[:, 4])], bool)]
    n = len(cl)
    return n, (float(np.mean(cl[:, 0] > 1e-9)) if n else 0.0), float(cl[:, 0].sum()) if n else 0.0


def main():
    P = {'week 17-23 Nov': period1(), 'live since 24 Nov': period2()}
    for bot in ('F', 'A'):
        print(f'\nBOT {bot}' + (' (calls above 0.75c, 20 shares, doubling)' if bot == 'F' else ' (as built)'))
        print(f'   {"variant":<32} | ' + ' | '.join(f'{p:<34}' for p in P))
        base = {}
        for name, v in VARIANTS:
            cells = []
            for p, (S, bots, LR, undec) in P.items():
                n, wr, usd = run(S, bots[bot], LR, undec, v)
                if name == 'as now':
                    base[p] = (n, usd)
                b_n, b_usd = base[p]
                cells.append(f'{n:>4} trades {100 * wr:3.0f}% won ${usd:>+8.2f} ({usd - b_usd:>+7.2f})')
            print(f'   {name:<32} | ' + ' | '.join(f'{c:<34}' for c in cells))


if __name__ == '__main__':
    main()
