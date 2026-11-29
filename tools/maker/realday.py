"""Today's real-money hours against the replay and the paper copy, and how likely today's result was (26 Nov 2026, owner:
"run the replay of this time according to the fixes ... how likely was today's result ... does it match reality?").

The replay is backtest4.Sim4 (makerlib's wallet replay with the four live rules and the late-game rule), run with the REAL
bot's rules: 5.1 shares one size, entries only above a call of 0.75c, two orders deep a game, sales in 2c+ spreads (3c with
--exit 3), $50. Three recordings:
  17-23 Nov   research/lab      walk-forward calls (models trained on earlier days only)
  24-25 Nov   research/live24   the deployed model
  26 Nov      research/live26   the deployed model (today; tools/maker/replay_live.py prepare + prints_fetch + makersteer build)
  python -I tools/maker/realday.py [--exit 2|3] [--variant NAME ...]
Prints the replay of today's real windows next to the paper copy (maker_f5) and real (maker_freal/real_journal.jsonl), then
the same clock windows on every other recorded day (what a day like this usually gives), then variants.
"""
import argparse
import collections
import datetime as dt
import json
import os
import sys

import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.join(HERE, '..', 'signals'))
sys.path.insert(0, os.path.join(HERE, '..', 'waves'))
import backtest4 as B4  # noqa: E402
import makersteer as MS  # noqa: E402
import model as MD  # noqa: E402

H = os.path.expanduser('~/swifteye')
ms = lambda s: dt.datetime.strptime(s, '%Y-%m-%d %H:%M:%S').timestamp() * 1000
# the real-money windows of 26 Nov (armed -> off), local time
WINDOWS = [('run 2', '06:58:26', '07:53:40'), ('run 3', '08:00:54', '09:04:47'), ('run 4', '12:38:40', '14:16:43'), ('run 5', '14:19:20', '17:25:56')]
TODAY = '2026-11-26'


def calls_deployed(S, model, t_from):
    nf = len(model.names)
    qL = MS.FN.index('q_L')
    c1 = MS.CONFIGS.index((0, 2, 1))
    P = np.full(len(S.Fm), np.nan)
    for i in np.flatnonzero(S.has & S.live & (S.tms >= t_from) & (S.ci == c1)):
        row = np.nan_to_num(S.FX[i, :nf]).astype(np.float64)
        row[qL] = 1.0
        P[i] = model.call(row)
    return P


def run(S, P, cfg, t_from, t_to, extra=None, db=None, since=0):
    """Closed trades of the replay, entered in [t_from, t_to): (entry ms, close ms, game id, $, to the result?, sport)."""
    late = B4.late_ok(S, cfg.get('late_cutoff_min', B4.LATE_CUTOFF_MIN))
    entry = np.isfinite(P) & (P > float(cfg.get('min_call_c', 0.0))) & (S.tms >= t_from) & (S.tms < t_to) & late
    if extra is not None:
        entry &= extra
    LR = B4.live_rules(S, db or os.path.join(H, 'oddsfeed.db'), since_ms=since)
    base = float(cfg.get('base_shares', 5.1))
    r = S.run(w0=float(cfg.get('wallet', 50.0)), size=base, size_arr=np.full(len(S.Fm), base), capm=int(cfg.get('cap_orders', 2)), entry_mask=entry,
              minsp=int(cfg.get('min_spread_c', 5)), exit_minsp=int(cfg.get('exit_min_spread_c', 2)), L=1, **LR)
    cl = r['closed']
    undec = {int(S.sgame[g]) for g in range(S.NG) if S.swon[g] < 0}
    out = []
    for c in cl:
        g = int(S.sgame[int(c[4])])
        if c[3] == 1 and g in undec:
            continue
        t_in = (c[5] - c[2]) * 1000
        if t_from <= t_in < t_to:
            out.append((float(t_in), float(c[5] * 1000), g, float(c[0]), bool(c[3] == 1), int(c[7]), float(c[6]), float(c[1])))   # + side (+1 home), entry price (home), shares
    return out


def match_fills(tr3, real_path, paper_path, A, B):
    """Today's real buys against the replay's and the paper copy's: was the same buy (game, side, within 20 s) in each?"""
    def buys(path):
        out = []
        for l in open(path, errors='replace'):
            try:
                j = json.loads(l)
            except Exception:
                continue
            if j.get('kind') == 'fill' and j.get('what') == 'entry' and A <= j['t'] < B:
                out.append((j['t'], int(j['g']), 1 if j.get('side') == 'buy' else -1, j.get('title', '')[:30], float(j['price'])))
        return out
    real, paper = buys(real_path), buys(paper_path)
    rep = [(t[0], t[2], t[5], t[6]) for t in tr3 if A <= t[0] < B]
    near = lambda lst, t, g, s: any(abs(x[0] - t) <= 20_000 and x[1] == g and x[2] == s for x in lst)
    rows = []
    for t, g, s, title, px in real:
        rows.append((t, title, s, px, near([(p[0], p[1], p[2]) for p in paper], t, g, s), near(rep, t, g, s)))
    return rows, len(real), len(paper), len(rep)


def journal(path, a, b):
    J = []
    for l in open(path, errors='replace'):
        try:
            J.append(json.loads(l))
        except Exception:
            pass
    cl = [c for c in J if c.get('kind') == 'close' and a <= c['t'] - 1000 * (c.get('held_s') or 0) < b]
    return cl


def load(sig, name='makersteer_causal.npz'):
    return B4.Sim4(os.path.join(H, 'research', sig), name)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--exit', type=int, default=2)
    ap.add_argument('--no-today', action='store_true')
    a = ap.parse_args()
    cfg = json.load(open(os.path.join(H, 'maker_freal', 'config.json')))
    cfg.update(exit_min_spread_c=a.exit, base_shares=5.1, wallet=50.0)
    model = MD.Model(os.path.join(H, 'maker_freal', 'model.npz'))
    sport_name = lambda S: np.array([S.sports[i] for i in S.spi])
    days = collections.defaultdict(dict)        # day -> window -> (trades, $)
    every = []                                  # every replay trade of every recording: (entry ms, $, to result, sport, game)

    # ---- 17-23 Nov: walk-forward calls
    S = load('lab')
    P = np.load(os.path.join(H, 'research/lab/makersteer_causal_bt4_calls.npy'))
    S.set_days(sorted(set(S.rowday.tolist())))
    sp = sport_name(S)
    t0, t1 = float(S.tms[S.has].min()), float(S.tms.max())
    tr = run(S, P, cfg, t0, t1 + 1)
    print(f'17-23 Nov replay: {len(tr)} trades, ${sum(t[3] for t in tr):+.2f}', flush=True)
    every += [(t[0], t[3], t[4], 'lab', t[2]) for t in tr]

    # ---- 24-25 Nov: the deployed model
    S2 = load('live24')
    t_from = dt.datetime(2026, 11, 24, 18, 37).timestamp() * 1000
    P2 = calls_deployed(S2, model, t_from)
    S2.set_days(sorted(set(S2.rowday[S2.tms >= t_from].tolist())))
    tr2 = run(S2, P2, cfg, t_from, float(S2.tms.max()) + 1, since=t_from)
    print(f'24-25 Nov replay: {len(tr2)} trades, ${sum(t[3] for t in tr2):+.2f}', flush=True)
    every += [(t[0], t[3], t[4], 'live24', t[2]) for t in tr2]

    # ---- today
    if not a.no_today:
        S3 = load('live26')
        t_from3 = ms(f'{TODAY} 00:00:00')
        P3 = calls_deployed(S3, model, t_from3)
        S3.set_days(sorted(set(S3.rowday[S3.tms >= t_from3].tolist())))
        tr3 = run(S3, P3, cfg, t_from3, float(S3.tms.max()) + 1)
        print(f'26 Nov replay: {len(tr3)} trades, ${sum(t[3] for t in tr3):+.2f}', flush=True)
        every += [(t[0], t[3], t[4], 'live26', t[2]) for t in tr3]
        print('\nTODAY\'S REAL WINDOWS: replay / paper copy F5 / real (trades ENTERED in the window, closed)')
        tot = collections.Counter()
        for name, s, e in WINDOWS:
            A, B = ms(f'{TODAY} {s}'), ms(f'{TODAY} {e}')
            rp = [t for t in tr3 if A <= t[0] < B]
            pc = journal(os.path.join(H, 'maker_f5/journal.jsonl'), A, B)
            rl = journal(os.path.join(H, 'maker_freal/real_journal.jsonl'), A, B)
            print(f'  {name} {s[:5]}-{e[:5]}: replay {len(rp):3d} trades ${sum(t[3] for t in rp):+7.2f} | paper copy {len(pc):3d} ${sum(c["pnl"] for c in pc):+7.2f} | real {len(rl):3d} ${sum(c["pnl"] for c in rl):+7.2f}')
            tot['rn'] += len(rp); tot['rp'] += sum(t[3] for t in rp); tot['pn'] += len(pc); tot['pp'] += sum(c['pnl'] for c in pc); tot['ln'] += len(rl); tot['lp'] += sum(c['pnl'] for c in rl)
        print(f'  ALL:              replay {tot["rn"]:3d} trades ${tot["rp"]:+7.2f} | paper copy {tot["pn"]:3d} ${tot["pp"]:+7.2f} | real {tot["ln"]:3d} ${tot["lp"]:+7.2f}')
        print('\nEVERY REAL BUY: did the paper copy / the replay make the same buy (same game and side, within 20 s)?')
        agg = collections.Counter()
        for name, s, e in WINDOWS:
            A, B = ms(f'{TODAY} {s}'), ms(f'{TODAY} {e}')
            rows, nr, npap, nrep = match_fills(tr3, os.path.join(H, 'maker_freal/real_journal.jsonl'), os.path.join(H, 'maker_f5/journal.jsonl'), A, B)
            agg['real'] += nr; agg['paper'] += npap; agg['replay'] += nrep
            for t, title, side, px, inp, inr in rows:
                agg[(inp, inr)] += 1
                print(f'   {dt.datetime.fromtimestamp(t / 1000).strftime("%H:%M:%S")} {title:30s} {"home" if side > 0 else "away"} @ {100 * (px if side > 0 else 1 - px):3.0f}c | paper {"YES" if inp else "no "} | replay {"YES" if inr else "no "}')
        print(f'  real buys {agg["real"]}, paper copy buys {agg["paper"]}, replay buys (trades) {agg["replay"]} | real buys also in: both {agg[(True, True)]}, paper only {agg[(True, False)]}, replay only {agg[(False, True)]}, neither {agg[(False, False)]}')

    # ---- the same clock windows on every recorded day
    print('\nTHE SAME CLOCK WINDOWS ON EVERY RECORDED DAY (replay, real bot\'s rules)')
    by_day = collections.defaultdict(float)
    n_day = collections.Counter()
    for t_in, pnl, _, rec, _ in every:
        d = dt.datetime.fromtimestamp(t_in / 1000)
        hm = d.strftime('%H:%M:%S')
        if any(s <= hm < e for _, s, e in WINDOWS):
            by_day[d.strftime('%Y-%m-%d')] += pnl
            n_day[d.strftime('%Y-%m-%d')] += 1
    for d in sorted(by_day):
        print(f'  {d}: {n_day[d]:3d} trades ${by_day[d]:+7.2f}')
    json.dump({'every': every}, open(os.path.join(H, 'research', f'realday_exit{a.exit}.json'), 'w'))


if __name__ == '__main__':
    main()
