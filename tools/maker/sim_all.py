"""All six bots replayed over EVERYTHING the Mac recorded, as if they had never lagged: 1 s reaction throughout, the
four live rules, and the late-game rule from the first day (25 Nov 2026, owner: "Simulate the chart from the beginning
of recorded data but as if it never lagged and with late game rule instantly").

  python -I tools/maker/sim_all.py [--out PNG]

Two recordings, one wallet each ($175 on 17 Nov, carried over):
  17 Nov - 23 Nov 13:52   ~/swifteye/research/lab      calls from models trained on EARLIER days only (walk-forward);
                                                       the doubling / entry lines as backtest4.py sets them
  24 Nov 18:37 - now      ~/swifteye/research/live24   the deployed model (tools/maker/model.npz) and each bot's own
                                                       config.json: what the live bots ran
The Mac's recorder was off in between. Trades in games not decided yet are left out. Paper, no fees on resting orders.
"""
import argparse, datetime as dt, json, os, sys
import numpy as np
HERE = os.path.dirname(os.path.abspath(__file__))
for d in ('.', '../signals', '../waves'): sys.path.insert(0, os.path.join(HERE, d))
import backtest4 as B4, chart as CH, makersteer as MS, model as MD
H = os.path.expanduser('~/swifteye')
BOTS = [('A', 'A · as built', 'maker'), ('B', 'B · one size + stop', 'maker_b'), ('C', 'C · one size', 'maker_c'),
        ('D', 'D · double top half', 'maker_d'), ('E', 'E · enter above 0.5c', 'maker_e'), ('F', 'F · enter above 0.75c', 'maker_f')]


def period1():
    sig = os.path.join(H, 'research/lab')
    S = B4.Sim4(sig, 'makersteer_causal.npz'); P = np.load(os.path.join(sig, 'makersteer_causal_bt4_calls.npy'))
    rowday = S.rowday
    model_days = sorted({d_ for d_ in S.days_all if np.isfinite(P[rowday == d_]).any()})
    days = [d_ for d_ in S.days_all if d_ <= model_days[-1]]; S.set_days(days)
    fam30 = S.col('fam_up30', 'fam_dn30')
    elig = S.cfg(0, 2, 1) & S.live & (S.spr >= 4.5) & (fam30 >= 0) & (P > 0)
    low27, med = np.full(len(S.Fm), 0.5), np.ones(len(S.Fm))
    for d_ in model_days:
        prev = elig & (rowday < d_)
        if prev.sum() >= 100: low27[rowday == d_], med[rowday == d_] = np.quantile(P[prev], 0.27), np.median(P[prev])
    no_model = np.isin(rowday, [d_ for d_ in days if d_ not in model_days]) & S.has
    late = B4.late_ok(S); LR = B4.live_rules(S, os.path.join(H, 'oddsfeed.db'))
    A = np.where(np.nan_to_num(P) >= low27, 20.0, 10.0)
    entry = lambda line: ((np.isfinite(P) & (P > line)) | no_model) & late
    kw = {'A': dict(size_arr=A, entry_mask=entry(0)), 'B': dict(size=10.0, sweep_c=2.0, entry_mask=entry(0)), 'C': dict(size=10.0, entry_mask=entry(0)),
          'D': dict(size_arr=np.where(np.nan_to_num(P) >= med, 20.0, 10.0), entry_mask=entry(0)), 'E': dict(size_arr=A, entry_mask=entry(0.5)), 'F': dict(size_arr=A, entry_mask=entry(0.75))}
    out = {}
    for k in kw:
        r = S.run(w0=175.0, L=1, **kw[k], **LR)
        cl = r['closed']
        out[k] = dict(final=r['final'], steps=sorted(zip((cl[:, 5] * 1000).tolist(), cl[:, 0].tolist())), t0=float(S.tms[np.isin(rowday, days)].min()),
                      trades=[(float(c[5]), int(S.sgame[int(c[4])]), float(c[0]), float(c[5] - c[2])) for c in cl])          # (close second, game, $, entry second) for the odds study
    return out


def period2(w0):
    sig = os.path.join(H, 'research/live24')
    model = MD.Model(os.path.join(H, 'maker/model.npz')); nf = len(model.names); qL = MS.FN.index('q_L')
    S = B4.Sim4(sig, 'makersteer_causal.npz')
    t_from = dt.datetime(2026, 11, 24, 18, 37).timestamp() * 1000
    c1 = MS.CONFIGS.index((0, 2, 1))
    P = np.full(len(S.Fm), np.nan)
    for i in np.flatnonzero(S.has & S.live & (S.tms >= t_from) & (S.ci == c1)):
        row = np.nan_to_num(S.FX[i, :nf]).astype(np.float64); row[qL] = 1.0; P[i] = model.call(row)
    S.set_days(sorted(set(S.rowday[S.tms >= t_from].tolist())))
    LR = B4.live_rules(S, os.path.join(H, 'oddsfeed.db'), since_ms=t_from)
    undec = {int(S.sgame[g]) for g in range(S.NG) if S.swon[g] < 0}
    out = {}
    for k, _, folder in BOTS:
        cfg = json.load(open(os.path.join(H, folder, 'config.json')))
        base, mult = float(cfg.get('base_shares', 10)), float(cfg.get('strong_mult', 2)); line = float(cfg.get('strong_call_c') or model.c0)
        entry = np.isfinite(P) & (P > float(cfg.get('min_call_c', 0.0))) & (S.tms >= t_from) & B4.late_ok(S, B4.LATE_CUTOFF_MIN)
        r = S.run(w0=w0[k], size=base, size_arr=np.where(np.nan_to_num(P) >= line, base * mult, base), capm=2, entry_mask=entry, sweep_c=float(cfg.get('sweep_stop_c') or 0) or None, L=1, **LR)
        cl = r['closed']
        keep = np.array([not (h == 1 and int(S.sgame[int(g)]) in undec) for h, g in zip(cl[:, 3], cl[:, 4])], bool) if len(cl) else np.array([], bool)
        cl = cl[keep]
        out[k] = dict(steps=sorted(zip((cl[:, 5] * 1000).tolist(), cl[:, 0].tolist())), t1=float(S.tms.max()), n=len(cl), pnl=float(cl[:, 0].sum()),
                      trades=[(float(c[5]), int(S.sgame[int(c[4])]), float(c[0]), float(c[5] - c[2])) for c in cl])
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--out', default=os.path.expanduser('~/Documents/dev/swifteye-charts/sim_all.png'))
    a = ap.parse_args()
    p1 = period1()
    p2 = period2({k: v['final'] for k, v in p1.items()})
    series, bits = [], []
    t_end = max(v['t1'] for v in p2.values())
    for i, (k, name, _) in enumerate(BOTS):
        run, steps = 0.0, []
        for t, v in p1[k]['steps'] + p2[k]['steps']:
            run += v; steps.append((t, run))
        p1_pnl = p1[k]['final'] - 175.0
        series.append((name, CH.COLOURS[i], {'t0': p1[k]['t0'], 't1': t_end, 'steps': steps, 'profit': run}))
        bits.append(f'{name}: {CH.money(run)} on $175 · 17-23 Nov {CH.money(p1_pnl)} · since 24 Nov {CH.money(p2[k]["pnl"])} ({p2[k]["n"]} trades)')
        print(bits[-1])
    marks = [(dt.datetime(2026, 11, 23, 13, 52).timestamp() * 1000, 'recorder off'), (dt.datetime(2026, 11, 24, 18, 37).timestamp() * 1000, 'recorder back, live bots start')]
    CH._plot(series, 'Six bots on everything recorded · 1 s · late-game rule throughout', bits, a.out,
             note='Profit on $175 each: the running sum of closed trades ($)', marks=marks)
    print(a.out)


if __name__ == '__main__':
    main()
