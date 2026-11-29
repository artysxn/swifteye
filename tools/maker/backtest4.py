"""The four paper bots (duo.py: A, B, C, D) replayed on the recording, with one picture (25 Nov 2026, Mac).

  python -I tools/signals/prints_fetch.py --db DB --out DIR --games 100000 --sports tennis,basketball,cs2,hockey,valorant,dota2,amfootball,mma,volleyball
  python -I tools/signals/makersteer.py build --causal --name makersteer_causal.npz --db DB --signals DIR --workers 3
  python -I tools/maker/backtest4.py --signals DIR [--name makersteer_causal.npz] [--wallet 175] [--out FOLDER]

It is the wallet replay of tools/signals/makerlib.py (the one behind AGENTS.md 8l / 8m): every simulated fill of the
"one cent inside a 5c+ spread, 1 s late" setting in time order across all games; an entry needs its order to have
been resting and the wallet to pay for it; the exit order always rests while shares are held; buys and sales of a
game net out first in first out; what is left is paid at the result. Never against the bookmakers' last 30 s; the
fill model must expect a gain.

THE MODEL'S CALLS ARE WALK-FORWARD: for every day the five-seed model is trained on EARLIER days only (the deployed
model cannot be used here: it was trained on these very fills). Lines for the order size come from earlier days too.

  C  one size: 10 shares.
  D  10 shares, 20 where the call is at or above the MEDIAN call of earlier days (the top half: the rule the first
     backtest called "two steps").
  A  as bot A behaves live: its fixed line sits low for the deployed model, so it doubles about three orders in four.
     Here: 20 shares where the call is at or above the 27th percentile of earlier days' calls.
  E  as A, but an entry only where the call is above 0.5c (paperbot `min_call_c`; 25 Nov: fills called under 0.5c kept
     +0.13c a share in this replay, those above +2.4-4.5c). F: the same above 0.75c.
  B  one size + the STOP AFTER A SWEEP: an entry fill whose real trade printed 2c or more through the best quote of
     the second before -> the whole holding in that game is closed one second later as a taker (the bid for shares
     held, the ask to buy back), fee 5% x p(1-p) a share. (The live bot also prices a thin book 2c worse; the replay
     has no sizes at the best price, so it does not.)

Read with care: A / D were first tuned on these same days (AGENTS.md 8m). B and C come from the live night of 24-25
Nov, which is NOT in this recording, so for them this is a test on other days.
"""
import argparse
import collections
import datetime as dt
import heapq
import os
import sys
import time

import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.join(HERE, '..', 'signals'))
sys.path.insert(0, os.path.join(HERE, '..', 'waves'))
import makerlib as ML  # noqa: E402
import makersteer as MS  # noqa: E402
import mine as MN  # noqa: E402

DAY = 86_400_000
NAMES = {'A': 'A · as built', 'B': 'B · one size + stop', 'C': 'C · one size', 'D': 'D · double top half', 'E': 'E · enter above 0.5c', 'F': 'F · enter above 0.75c'}
BOTS = 'ABCDEF'


class Sim4(ML.Sim):
    """makerlib's replay with one more switch: the stop after a sweep."""

    def __init__(self, sig, name):
        super().__init__(sig, name)
        if self.Fm.shape[1] < 15:
            raise SystemExit('these fills were built without the sweep column: run makersteer.py build again (25 Nov version).')
        self.sweep = self.Fm[:, 14]

    def run(self, minsp=5, rule='fam30', size=10.0, size_arr=None, capm=2, entry_mask=None, exit_any=True, w0=175.0, L=1, flag_lag=0, haircut=0.0, exit_minsp=2, days=None, sweep_c=None, trace=None, exit_mask=None, min_exit=0, start_ok=None, early_stop=None):
        """early_stop(f, game, side, price, second) -> the second a NEW lot is closed as a taker (or None): an early exit rule."""
        nonlocal_seq = [0]
        ev = self.events(minsp, rule, L, flag_lag)
        dset = set(days or self.days)
        sg, q, raw, tms, spr, send, swon, sweep = self.sg, self.q, self.raw, self.tms, self.spr, self.send, self.swon, self.sweep
        cash, pos, heap, stops = w0, np.zeros(self.NG), [], []
        lots = collections.defaultdict(list)
        closed = []                       # pnl $, shares, seconds held, how (0 exit fill, 1 result, 2 stop), game idx, close second, entry price, side
        n_entry = n_exit = n_stop = n_armed = miss_cash = miss_cap = seq = 0
        inv = 0.0
        low = w0

        def settle(g0):
            nonlocal cash, inv
            for lot in lots[g0]:
                sh_, px_, t_, s_ = lot[:4]
                if sh_ <= 1e-9:
                    continue
                cash += sh_ * swon[g0] if s_ > 0 else sh_ * (1 - swon[g0])
                inv -= sh_ * (px_ if s_ > 0 else 1 - px_)
                closed.append(((swon[g0] - px_) * sh_ if s_ > 0 else (px_ - swon[g0]) * sh_, sh_, int(send[g0]) - t_, 1, g0, int(send[g0]), px_, s_, lot[4], swon[g0]))
                lot[0] = 0.0
            lots[g0] = []
            pos[g0] = 0.0

        def apply(g0, s_, sh, px, t, f_=-1):
            nonlocal cash, inv
            rem = sh
            dq = lots[g0]
            while rem > 1e-9 and dq and dq[0][3] == -s_:
                lot = dq[0]
                c = min(rem, lot[0])
                closed.append(((px - lot[1]) * c if lot[3] > 0 else (lot[1] - px) * c, c, t - lot[2], 0, g0, t, lot[1], lot[3], lot[4], px))
                cash += c * px if s_ < 0 else c * (1 - px)
                inv -= c * (lot[1] if lot[3] > 0 else 1 - lot[1])
                lot[0] -= c
                rem -= c
                if lot[0] <= 1e-9:
                    dq.pop(0)
            if rem > 1e-9:
                cash -= rem * px if s_ > 0 else rem * (1 - px)
                inv += rem * (px if s_ > 0 else 1 - px)
                if not dq and pos[g0] == 0:
                    heapq.heappush(heap, (int(send[g0]), g0))
                dq.append([rem, px, t, s_, f_])
                if early_stop is not None:
                    due = early_stop(f_, g0, s_, px, t)
                    if due is not None:
                        nonlocal_seq[0] += 1
                        heapq.heappush(stops, (int(due), nonlocal_seq[0], g0, dq[-1]))
            pos[g0] += s_ * sh

        def do_stops(u):
            nonlocal cash, inv, n_stop
            while stops and stops[0][0] <= u:
                ts_, _, g0, lot = heapq.heappop(stops)
                if lot[0] <= 1e-9 or ts_ >= send[g0] - 60:
                    continue
                px = self.taker_px(g0, ts_, lot[3])                 # the order is sent at the fill's second and lands one second later
                if px is None:
                    continue
                c, fee = lot[0], 0.05 * px * (1 - px)
                cash += c * (px - fee) if lot[3] > 0 else c * ((1 - px) - fee)
                inv -= c * (lot[1] if lot[3] > 0 else 1 - lot[1])
                closed.append((((px - lot[1]) if lot[3] > 0 else (lot[1] - px)) * c - fee * c, c, ts_ + 1 - lot[2], 2, g0, ts_ + 1, lot[1], lot[3], lot[4], px))
                pos[g0] -= lot[3] * c
                lot[0] = 0.0
                lots[g0] = [l_ for l_ in lots[g0] if l_[0] > 1e-9]
                n_stop += 1

        for f, g_, sd, pc, sc_, me, g_own in ev:
            if self.rowday[f] not in dset:
                continue
            u = int(tms[f] // 1000)
            do_stops(u)
            while heap and heap[0][0] <= u:
                settle(heapq.heappop(heap)[1])
            low = min(low, cash + inv)
            s_ = int(sg[f])
            px = float(q[f]) + haircut * s_
            # exit: the order that reduces the position. Live rules (switches, off by default): no exit while the
            # bookmakers moved our way (exit_mask), and no order under Polymarket's smallest size (min_exit): a holding
            # smaller than that is not offered, and a fill on its side is an ENTRY that nets it.
            if exit_any and pos[g_own] != 0 and np.sign(pos[g_own]) == -s_ and abs(pos[g_own]) >= min_exit - 1e-9:
                if spr[f] >= exit_minsp - 0.5 and (exit_mask is None or exit_mask[f]):
                    sh_ = min(abs(pos[g_own]), float(raw[f]))
                    apply(g_own, s_, sh_, px, u)
                    n_exit += 1
                    if trace is not None:
                        trace.append(('exit', int(f), int(g_own), sh_, px, u))
                continue
            if start_ok is not None and not start_ok[f]:
                continue
            sz = float(size) if size_arr is None else float(size_arr[f])
            if g_ is None or (entry_mask is not None and not entry_mask[f]) or sz < 5:
                continue
            pg, price = pos[g_], pc / 100.0
            within = np.abs(pg + sd * sz) <= max(size * capm, sz) + 1e-9
            if not within[me]:
                miss_cap += 1
                continue
            need = np.where(sd > 0, sz * price, np.maximum(sz - np.maximum(pg, 0), 0) * (1 - price))
            order = np.lexsort((need, -sc_.astype(np.int32)))
            order = order[within[order]]
            if np.cumsum(need[order])[int(np.flatnonzero(order == me)[0])] > cash + 1e-9:
                miss_cash += 1
                continue
            apply(g_own, s_, min(sz, float(raw[f])), px, u, int(f))
            n_entry += 1
            if trace is not None:
                trace.append(('entry', int(f), int(g_own), min(sz, float(raw[f])), px, u))
            if sweep_c and np.isfinite(sweep[f]) and sweep[f] <= -sweep_c + 1e-9 and abs(pos[g_own]) >= 5 - 1e-9:
                n_armed += 1
                for lot in lots[g_own]:                           # the whole holding in that game, as the live bot does
                    seq += 1
                    heapq.heappush(stops, (u, seq, g_own, lot))
        do_stops(10 ** 12)
        while heap:
            settle(heapq.heappop(heap)[1])
        cl = np.array(closed, float).reshape(-1, 10)
        pg = collections.defaultdict(float)
        for p_, g0 in zip(cl[:, 0], cl[:, 4].astype(int)):
            pg[g0] += p_
        return dict(final=cash, entries=n_entry, exits=n_exit, stops=n_stop, armed=n_armed, miss_cash=miss_cash, miss_cap=miss_cap, low=low, closed=cl, per_game=pg)


def live_rules(S, db_path, since_ms=0, books_rule=True):
    """The three rules the live bot (paperbot.py) applies and makerlib's replay did not (found 25 Nov 2026 by replaying
    bot A over the hours it ran live: without them the replay made +$21.75 where live made -$8.33; with them -$0.66):
      smart exit   no exit order while the bookmakers' last 30 s moved OUR way (paperbot `smart_exit`);
      5 shares     no order under Polymarket's smallest size: a smaller holding is not offered (`min_order_shares`);
      warm-up      no decision in a game until 15 minutes of it are on record here (`min_history_s`), counted from the
                   game's first Polymarket row (or from since_ms, when the collector itself started later)."""
    import sqlite3
    c = sqlite3.connect('file:' + os.path.expanduser(db_path) + '?mode=ro', uri=True, timeout=30)
    first = {}
    for g in S.sgame:
        r = c.execute('SELECT ts_ms FROM pm_quotes WHERE match_id = ? ORDER BY ts_ms LIMIT 1', (int(g),)).fetchone()
        first[int(g)] = r[0] if r else 0
    fq = np.array([max(first.get(int(g), 0), since_ms) for g in S.gm], np.float64)
    # FOURTH RULE (25 Nov 2026, 14:00): paperbot decides NOTHING while no bookmaker family has a line for the game now
    # (feat.at `books` = fam_n < 1: "no decision: no bookmaker line now"), and with no decision it pulls every order,
    # the exit order too. `books_rule=False` leaves it out (the replay before this date).
    books = S.col('fam_n') >= 1 if books_rule else np.ones(len(S.Fm), bool)
    return dict(exit_mask=(S.col('fam_up30', 'fam_dn30') >= 0) & books, min_exit=5, start_ok=(S.tms >= fq + 900_000) & books)


LATE_CUTOFF_MIN = {'tennis': 110, 'basketball': 100}       # paperbot `late_cutoff_min` (25 Nov 2026): no new entry later in these games


def late_ok(S, cutoff=None):
    """Entries allowed by the late-game rule: False where the game has been in play longer than its sport's cutoff."""
    cutoff = LATE_CUTOFF_MIN if cutoff is None else cutoff
    if not cutoff:
        return np.ones(len(S.Fm), bool)
    sport = np.array([S.sports[i] for i in S.spi])
    lm = S.col('q_live_min')
    bad = np.zeros(len(S.Fm), bool)
    for sp, m in cutoff.items():
        bad |= (sport == sp) & (lm > m)
    return ~bad


def calls(S, path, say):
    """The five-seed model's call for every fill, trained on earlier days only (makerbetter.py's loop, that one model)."""
    if os.path.exists(path):
        P = np.load(path)
        if len(P) == len(S.Fm):
            say(f'walk-forward calls read from {os.path.basename(path)}')
            return P
    import torch
    import lab as LB
    d_ms = lambda s: int(dt.datetime.fromisoformat(s).replace(tzinfo=dt.timezone.utc).timestamp() * 1000)
    dev = MN.pick_device()
    tg = lambda v: torch.from_numpy(np.asarray(v)).to(dev)
    use = S.has & np.isfinite(S.k300) & S.live
    y = np.clip(np.nan_to_num(S.k300), -15, 15).astype(np.float32)
    Xb = tg(LB.binned(np.nan_to_num(S.FX), np.flatnonzero(use & (S.tms < d_ms(S.days_all[min(2, len(S.days_all) - 1)])))))
    cols = torch.tensor([i for i, k in enumerate(MS.FN) if k not in MS.FLOW], device=dev)
    gb = dict(loss='l2', depth=4, min_leaf=100, lam=50.0, row_frac=0.7, n_trees=200, lr=0.05)
    P = np.full(len(S.Fm), np.nan)
    t0 = time.time()
    for dday in S.days_all[1:]:
        d0 = d_ms(dday)
        tr_all = np.flatnonzero(use & (S.tms + 600_000 < d0))
        today = np.flatnonzero(use & (S.tms >= d0) & (S.tms < d0 + DAY))
        if len(tr_all) < 3000 or not len(today):
            continue
        tr_all = tr_all[np.argsort(S.tms[tr_all], kind='stable')]
        cut = int(0.8 * len(tr_all))
        va, tr = tr_all[cut:], tr_all[:cut]
        tr = tr[S.tms[tr] + 600_000 < S.tms[va].min()]
        pt = np.zeros(len(today))
        for sd_ in range(5):
            m = LB.GB(**{**gb, 'seed': sd_}).fit(Xb[tg(tr)], tg(y)[tg(tr)], Xb[tg(va)], tg(y)[tg(va)], cols=cols)
            pt += m.predict(Xb[tg(today)]) / 5
        P[today] = pt
        say(f'  model for {dday}: trained on {len(tr):,} earlier fills, scored {len(today):,} ({time.time() - t0:.0f} s)')
    np.save(path, P)
    return P


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--signals', required=True)
    ap.add_argument('--name', default='makersteer_causal.npz')
    ap.add_argument('--wallet', type=float, default=175.0)
    ap.add_argument('--out', default='')
    ap.add_argument('--db', default='~/swifteye/oddsfeed.db', help='read for the warm-up rule only (first row of each game)')
    ap.add_argument('--no-late-rule', action='store_true', help='leave out the late-game entry rule (all bots before 25 Nov 16:50)')
    ap.add_argument('--no-live-rules', action='store_true', help='the replay as it was before 25 Nov (no smart exit, no 5-share floor, no warm-up)')
    ap.add_argument('--note', default='', help='added to the picture\'s title, e.g. "first 443 games, not final"')
    a = ap.parse_args()
    sig = os.path.expanduser(a.signals)
    outdir = os.path.expanduser(a.out) if a.out else sig
    out = []
    say = lambda s='': (out.append(s), print(s, flush=True))
    S = Sim4(sig, a.name)
    P = calls(S, os.path.join(sig, a.name.replace('.npz', '_bt4_calls.npy')), say)
    rowday, W0 = S.rowday, a.wallet
    model_days = sorted({d_ for d_ in S.days_all if np.isfinite(P[rowday == d_]).any()})
    # FROM THE FIRST DAY OF THE RECORDING (owner, 25 Nov: "From 17 nov"). No model can exist on the first day (nothing
    # earlier to train on): there the bots trade on the rules alone (5c+ spread, never against the bookmakers), every
    # order 10 shares, so A, C and D are the same bot that day and only B's stop can differ.
    sc_days = [d_ for d_ in S.days_all if d_ <= model_days[-1]]
    # A fill with no call is one whose second had no input row within 3 s (a hole in the recording, mostly a late feed):
    # the live bot makes no decision there, so it is NOT an entry (fixed 25 Nov 05:35: a first version let these in on
    # every day, 10-16% of the candidates, and its numbers were wrong). On a day with no model at all the rules decide,
    # still only where the inputs were fresh.
    ENTRY = (np.isfinite(P) & (P > 0)) | (np.isin(rowday, [d_ for d_ in sc_days if d_ not in model_days]) & S.has)
    S.set_days(sc_days)
    d1, d2 = [x for x in sc_days if x <= '2026-11-20'], [x for x in sc_days if x >= '2026-11-21']
    fam30 = S.col('fam_up30', 'fam_dn30')
    elig = S.cfg(0, 2, 1) & S.live & (S.spr >= 4.5) & (fam30 >= 0) & (P > 0)
    med, low27 = np.ones(len(S.Fm)), np.full(len(S.Fm), 0.5)
    for d_ in sc_days:
        prev = elig & (rowday < d_)
        if prev.sum() >= 100:
            med[rowday == d_], low27[rowday == d_] = np.median(P[prev]), np.quantile(P[prev], 0.27)
    e5 = S.cfg(0, 5, 1) & S.live & np.isin(rowday, sc_days) & S.has & (fam30 >= 0) & (P > 0)
    LR = {} if a.no_live_rules else live_rules(S, a.db)
    bots = {
        'A': dict(size_arr=np.where(np.nan_to_num(P) >= low27, 20.0, 10.0)),
        'B': dict(size=10.0, sweep_c=2.0),
        'C': dict(size=10.0),
        'D': dict(size_arr=np.where(np.nan_to_num(P) >= med, 20.0, 10.0)),
        'E': dict(size_arr=np.where(np.nan_to_num(P) >= low27, 20.0, 10.0)),
        'F': dict(size_arr=np.where(np.nan_to_num(P) >= low27, 20.0, 10.0)),
    }
    entry_of = {k: ENTRY for k in bots}
    no_model_rows = np.isin(rowday, [d_ for d_ in sc_days if d_ not in model_days]) & S.has
    entry_of['E'] = (np.isfinite(P) & (P > 0.5)) | no_model_rows
    entry_of['F'] = (np.isfinite(P) & (P > 0.75)) | no_model_rows
    rc = np.corrcoef(np.argsort(np.argsort(P[e5])), np.argsort(np.argsort(S.k300[e5])))[0, 1]
    say(f'BACKTEST OF THE SIX BOTS. {S.NG} games with fills, in play, {", ".join(x[8:] for x in sc_days)} Nov; wallet ${W0:.0f}; calls from models trained on earlier days only.')
    no_model = [x[8:] for x in sc_days if x not in model_days]
    if no_model:
        say(f'On {", ".join(no_model)} Nov there is no model yet (nothing earlier to train on): the rules alone, 10 shares an order, so A, C and D are one bot that day.')
    say(f'Entry fills the rules allow (5c+ spread, bookmakers not against, call above 0): {int(e5.sum()):,}. Rank correlation of the call with what a fill kept after 5 min: {rc:+.3f}.')
    say(f'Doubled (20 shares): A {np.mean(np.nan_to_num(P)[e5] >= low27[e5]) * 100:.0f}% of them, D {np.mean(np.nan_to_num(P)[e5] >= med[e5]) * 100:.0f}%. '
        f'Swept by 2c or more: {np.mean(S.sweep[e5] <= -2 + 1e-9) * 100:.0f}% of them; those kept {np.nanmean(S.k300[e5 & (S.sweep <= -2 + 1e-9)]):+.2f}c a share after 5 min, the others {np.nanmean(S.k300[e5 & ~(S.sweep <= -2 + 1e-9)]):+.2f}c.')
    sw = S.sweep[e5]
    say(f'How the real trade printed against the best quote of the second before, these fills: at it {np.mean(sw > -0.5) * 100:.0f}%, 1c through {np.mean((sw <= -0.5) & (sw > -1.5)) * 100:.0f}%, 2c or more through {np.mean(sw <= -1.5) * 100:.0f}%. '
        'LIVE, the first night (82 fills): 72% / 13% / 15%, and the 2c+ ones lost 12.6c a share in 5 min. The replay places a public trade on the second where it fits the book '
        '(its stamp runs a few seconds late), so it sees fewer sweeps than the live bot does: read bot B here with that in mind.')
    say('')
    rng = np.random.default_rng(0)
    R = {}
    LATE = np.ones(len(S.Fm), bool) if a.no_late_rule else late_ok(S)
    for k in entry_of:
        entry_of[k] = entry_of[k] & LATE
    for k in bots:
        bots[k].update(LR)
    say('The live bot\'s rules are applied: smart exit, no order under 5 shares, 15 minutes on record before deciding, no decision without a bookmaker line.' if LR else 'WITHOUT the live bot\'s rules (--no-live-rules).')
    say('Late-game rule: ' + ('off' if a.no_late_rule else f'no new entry in {", ".join(f"{k} after {v} min" for k, v in LATE_CUTOFF_MIN.items())} in play') + ' (all bots).')
    for k, kw in bots.items():
        R[k] = S.run(w0=W0, entry_mask=entry_of[k], **kw)
    say(f'  {"bot":<28} | wallet after the {len(sc_days)} days | first half / second half (fresh wallets) | trades, won | left to the result | stops | lowest point | against C, resampled by game')
    for k in BOTS:
        r, kw = R[k], bots[k]
        cl = r['closed']
        h1, h2 = S.run(w0=W0, entry_mask=entry_of[k], days=d1, **kw)['final'], S.run(w0=W0, entry_mask=entry_of[k], days=d2, **kw)['final']
        dsum, lo, hi = ML.paired(R['C'], r, rng)
        res = cl[cl[:, 3] == 1]
        say(f'  {NAMES[k]:<28} | ${W0:.0f} -> ${r["final"]:>7.2f} ({r["final"] - W0:+7.2f}) | ${h1:>7.2f} / ${h2:>7.2f} | {len(cl):>5,}, {np.mean(cl[:, 0] > 1e-9) * 100:2.0f}% | {len(res):>4} ({len(res) / max(len(cl), 1) * 100:2.0f}%) ${res[:, 0].sum():>+8.2f} | '
            f'{r["stops"]:>4} ${cl[cl[:, 3] == 2][:, 0].sum():>+8.2f} | ${r["low"]:>6.2f} | ' + ('the yardstick' if k == 'C' else f'${dsum:>+7.2f} [{lo:+.0f}..{hi:+.0f}]'))
    say('')
    say('SIZE OR CONFIDENCE? A bets more than C on average. The same rules with EVERY order the same bigger size (same cap of 20 shares a game as A):')
    nA = np.where(np.nan_to_num(P) >= low27, 20.0, 10.0)[e5].mean()
    for sz_ in (15.0, 20.0):
        r = S.run(w0=W0, entry_mask=ENTRY, size_arr=np.full(len(S.Fm), sz_), **LR)
        dsum, lo, hi = ML.paired(r, R['A'], rng)
        say(f'  every order {sz_:.0f} shares        | ${W0:.0f} -> ${r["final"]:>7.2f} ({r["final"] - W0:+7.2f}) | {len(r["closed"]):>5,} trades | A against it: ${dsum:>+7.2f} [{lo:+.0f}..{hi:+.0f}]')
    say(f'  (A\'s average order is {nA:.1f} shares, D\'s {np.where(np.nan_to_num(P) >= med, 20.0, 10.0)[e5].mean():.1f}. If A only matches "every order {round(nA):.0f}", its gain is size, not the model picking the right fills to double.)')
    say('')
    say('The same bots when things go worse (wallet after the days): every fill half a cent worse | a 2 s reaction | both')
    for k in BOTS:
        rs = [S.run(w0=W0, entry_mask=entry_of[k], **kw2, **bots[k]) for kw2 in (dict(haircut=0.005), dict(L=2), dict(L=2, haircut=0.005))]
        say(f'  {NAMES[k]:<28} | ' + ' | '.join(f'${r["final"]:>7.2f} ({r["final"] - W0:+7.2f}), {len(r["closed"]):>5,} trades' for r in rs))
    say('')
    say('By day, dollars of the trades closed that day (UTC):')
    for k in BOTS:
        cl = R[k]['closed']
        dd = np.array([dt.datetime.fromtimestamp(s_, dt.timezone.utc).strftime('%d') for s_ in cl[:, 5]])
        say(f'  {NAMES[k]:<28} | ' + ' | '.join(f'{d_[8:]} Nov {cl[dd == d_[8:], 0].sum():>+7.2f}' for d_ in sc_days + sorted({f"2026-11-{x}" for x in set(dd.tolist())} - set(sc_days))))
    # ---- the picture
    import chart as CH
    series = []
    t_min = min(float(R[k]['closed'][:, 5].min() - R[k]['closed'][:, 2].max()) for k in R) * 1000
    t_start = float(min(S.tms[np.isin(rowday, sc_days)])) if len(sc_days) else t_min
    t_end = max(float(R[k]['closed'][:, 5].max()) for k in R) * 1000
    for i, k in enumerate(BOTS):
        cl = R[k]['closed']
        o = np.argsort(cl[:, 5], kind='stable')
        run = np.cumsum(cl[o, 0])
        steps = list(zip((cl[o, 5] * 1000).tolist(), run.tolist()))
        series.append((NAMES[k], CH.COLOURS[i], {'t0': t_start, 't1': t_end, 'steps': steps, 'profit': float(run[-1]) if len(run) else 0.0}))
    bits = [f'{NAMES[k]}: ${W0:.0f} -> ${R[k]["final"]:.2f} · {len(R[k]["closed"]):,} trades, {np.mean(R[k]["closed"][:, 0] > 1e-9) * 100:.0f}% won' + (f' · {R[k]["stops"]} stops' if R[k]['stops'] else '') for k in BOTS]
    if no_model:
        bits.append(f'{", ".join(no_model)} Nov: no model yet, the rules alone; from {model_days[0][8:]} Nov a model trained on earlier days only')
    png = os.path.join(outdir, 'backtest4.png')
    CH._plot(series, f'Backtest · six bots · recording of {sc_days[0][8:]}-{sc_days[-1][8:]} Nov · {S.NG} games' + (f' ({a.note})' if a.note else ''), bits, png,
             note=f'Profit on a ${W0:.0f} wallet: the running sum of closed trades ($)')
    say('')
    say(f'picture: {png}')
    open(os.path.join(outdir, 'backtest4.txt'), 'w', encoding='utf-8').write('\n'.join(out) + '\n')


if __name__ == '__main__':
    main()
