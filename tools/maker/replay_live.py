"""Replay a live paper bot over the very hours it ran, and set the two side by side (25 Nov 2026, Mac).

  python -I tools/maker/replay_live.py prepare --db ~/swifteye/oddsfeed.db --out ~/swifteye/research/live24 --since "2026-11-24 08:00"
  python -I tools/signals/prints_fetch.py --db DB --out ~/swifteye/research/live24 --games 100000 --sports tennis,basketball,cs2,hockey,valorant,dota2,amfootball,mma,volleyball,lol,baseball
  python -I tools/signals/makersteer.py build --causal --wal-max 60 --name makersteer_causal.npz --db DB --signals ~/swifteye/research/live24
  python -I tools/maker/replay_live.py compare --signals ~/swifteye/research/live24 --data ~/swifteye/maker --from "2026-11-24 18:38:23" [--to "2026-11-25 08:13"]

PREPARE writes the per-second book files (paths.py's format) for the games played since --since only, one game at a
time, waiting while the live database's write-ahead file is over 60 MB; results come from each game's last quotes
(1 / 0, or -1 while it is still being played).

COMPARE replays the bot of --data (its config.json: order size, doubling line from its model.npz, 5c+ spreads, 10-90c,
the bookmaker rule) with makerlib's wallet replay and THE BOT'S OWN MODEL (no walk-forward here: the same model file
the live bot scores with), on fills entered between --from and --to, from the bot's starting wallet. Then the live
journal over the same window, and where the two differ: fills, games, shares, what was left to the result.
Positions in games not decided yet are left open on both sides (at cost), as the live wallet counts them.
"""
import argparse
import collections
import datetime as dt
import json
import os
import sqlite3
import sys
import time

import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.join(HERE, '..', 'signals'))
sys.path.insert(0, os.path.join(HERE, '..', 'waves'))

TWO_WAY = ('amfootball', 'baseball', 'basketball', 'cs2', 'dota2', 'hockey', 'lol', 'mma', 'tennis', 'valorant', 'volleyball')
local_ms = lambda s: int(dt.datetime.strptime(s, '%Y-%m-%d %H:%M:%S' if s.count(':') == 2 else '%Y-%m-%d %H:%M').timestamp() * 1000)


def prepare(a):
    import paths as PT
    import value as VL
    db = os.path.expanduser(a.db)
    out = os.path.expanduser(a.out)
    os.makedirs(out, exist_ok=True)
    wal = db + '-wal'
    c = sqlite3.connect('file:' + db + '?mode=ro', uri=True, timeout=30)
    since = local_ms(a.since)
    now = int(time.time() * 1000)
    gl = c.execute("""SELECT m.id, m.sport, m.start_ms FROM matches m
                      WHERE m.id IN (SELECT match_id FROM book_events WHERE book = 'polymarket')
                        AND m.id IN (SELECT match_id FROM book_events WHERE book NOT IN ('polymarket', 'kalshi'))
                        AND m.start_ms IS NOT NULL AND m.start_ms >= ? AND m.start_ms <= ? ORDER BY m.start_ms""", (since, now)).fetchall()
    gl = [g for g in gl if g[1] in TWO_WAY]
    print(f'{len(gl)} two-way games started since {a.since}', flush=True)
    parts, res, t0 = [], {}, time.time()
    for i, (m, sport, start) in enumerate(gl):
        for _ in range(60):
            if not os.path.exists(wal) or os.path.getsize(wal) < 60e6:
                break
            time.sleep(1.0)
        parts += PT.one((db, m, sport, start))
        q = VL.last_quotes(c, m)
        res[m] = (VL.verdict(q, 'home'), VL.verdict(q, 'away')) if q else (None, None)
        if (i + 1) % 50 == 0:
            print(f'  {i + 1} of {len(gl)} games, {time.time() - t0:.0f} s', flush=True)
    parts.sort(key=lambda p: p[0])
    n = np.array([p[6] for p in parts], np.int64)
    off = np.r_[0, np.cumsum(n)[:-1]]
    won = np.array([(-1 if res.get(p[1], (None, None))[p[2]] is None else res[p[1]][p[2]]) for p in parts], np.int8)
    np.savez(os.path.join(out, 'paths_meta.npz'), key=np.array([p[0] for p in parts], np.int64), match=np.array([p[1] for p in parts], np.int64),
             k=np.array([p[2] for p in parts], np.int8), sport=np.array([p[3] for p in parts]), start=np.array([p[4] for p in parts], np.int64),
             t0=np.array([p[5] for p in parts], np.int64), off=off, n=n, won=won)
    for fi, name in enumerate(PT.FIELDS):
        np.save(os.path.join(out, f'paths_{name}.npy'), np.concatenate([p[7 + fi] for p in parts]))
    json.dump({str(k): list(v) for k, v in res.items()}, open(os.path.join(out, 'results.json'), 'w'))
    print(f'{len(parts)} game outcomes, {n.sum() / 3600:.0f} h of book, result known for {(won >= 0).sum()}; {time.time() - t0:.0f} s')


def compare(a):
    import backtest4 as B4
    import makersteer as MS
    import model as MD
    sig, data = os.path.expanduser(a.signals), os.path.expanduser(a.data)
    out = []
    say = lambda s='': (out.append(s), print(s, flush=True))
    cfg = json.load(open(os.path.join(data, 'config.json')))
    model = MD.Model(os.path.join(data, 'model.npz'))
    t_from, t_to = local_ms(a.t_from), (local_ms(a.t_to) if a.t_to else int(time.time() * 1000))
    S = B4.Sim4(sig, a.name)
    nf = len(model.names)
    assert MS.FN[:nf] == model.names, 'the bot\'s model reads other inputs than the fills hold'
    P = np.full(len(S.Fm), np.nan)
    qL = MS.FN.index('q_L')
    for i in np.flatnonzero(S.has & S.live & (S.tms >= t_from - 3_600_000) & (S.tms <= t_to) & np.isin(S.ci, [MS.CONFIGS.index((0, 2, L_)) for L_ in (1, 2, 3, 4) if (0, 2, L_) in MS.CONFIGS])):
        row = np.nan_to_num(S.FX[i, :nf]).astype(np.float64)
        row[qL] = 1.0                    # the live bot always scores as if 1 s late (feat.Q_L), whatever its real delay
        P[i] = model.call(row)
    win = (S.tms >= t_from) & (S.tms < t_to)
    S.set_days(sorted(set(S.rowday[win].tolist())))
    entry = np.isfinite(P) & (P > float(cfg.get('min_call_c', 0.0))) & win & B4.late_ok(S, cfg.get('late_cutoff_min', {}))
    base, mult = float(cfg.get('base_shares', 10)), float(cfg.get('strong_mult', 2))
    line = float(cfg.get('strong_call_c') or model.c0)
    size_arr = np.where(np.nan_to_num(P) >= line, base * mult, base)
    undecided = {int(S.sgame[g]) for g in range(S.NG) if S.swon[g] < 0}
    LR = B4.live_rules(S, a.db or '~/swifteye/oddsfeed.db', since_ms=local_ms(a.collector_from) if a.collector_from else 0)
    if not cfg.get('smart_exit', True):
        LR['exit_mask'] = None
    r = S.run(w0=float(cfg.get('wallet', 175.0)), size=base, size_arr=size_arr, capm=int(cfg.get('cap_orders', 2)), entry_mask=entry, minsp=int(cfg.get('min_spread_c', 5)),
              exit_minsp=int(cfg.get('exit_min_spread_c', 2)), sweep_c=float(cfg.get('sweep_stop_c') or 0) or None, L=a.L, **LR)
    cl = r['closed']
    gid = np.array([int(S.sgame[int(g)]) for g in cl[:, 4]]) if len(cl) else np.array([], int)
    t_in = (cl[:, 5] - cl[:, 2]) * 1000 if len(cl) else np.array([])
    keep = np.array([not (h == 1 and g in undecided) for h, g in zip(cl[:, 3], gid)], bool) if len(cl) else np.array([], bool)
    keep &= (t_in >= t_from) & (t_in < t_to)
    rc = cl[keep]
    # ---- live, the same window
    J = [json.loads(l) for l in open(os.path.join(data, 'journal.jsonl')) if l.strip()]
    C = [j for j in J if j['kind'] == 'close' and t_from <= j['t'] - (j.get('held_s') or 0) * 1000 < t_to]
    F = [j for j in J if j['kind'] == 'fill' and t_from <= j['t'] < t_to]
    Fe = [f for f in F if f.get('what') == 'entry']
    lab = lambda t: dt.datetime.fromtimestamp(t / 1000).strftime('%d %b %H:%M')
    say(f'REACTION IN THE REPLAY: {a.L} s.')
    say(f'REPLAY AGAINST LIVE, bot in {data}, trades entered {lab(t_from)} to {lab(t_to)} ({(t_to - t_from) / 3.6e6:.1f} h); its own model (doubling from {line:.3f}c), {base:g} / {base * mult:g} shares, ${float(cfg.get("wallet", 175)):.0f}.')
    say(f'Games in the replay: {S.NG} with fills ({len(undecided)} not decided yet: their open shares are left at cost on both sides).')
    say('')
    say(f'  {"":<10} | trades | won | result     | left to the result      | by exit fill           | entry fills | shares in')
    lr = [c for c in C if c.get('how') == 'result']
    le = [c for c in C if c.get('how') != 'result']
    say(f'  {"LIVE":<10} | {len(C):>6} | {sum(1 for c in C if c["pnl"] > 1e-9) * 100 / max(len(C), 1):>2.0f}% | ${sum(c["pnl"] for c in C):>+8.2f}  | {len(lr):>4} ({len(lr) * 100 / max(len(C), 1):2.0f}%) ${sum(c["pnl"] for c in lr):>+8.2f} | {len(le):>4} ${sum(c["pnl"] for c in le):>+8.2f}    | {len(Fe):>11} | {sum(f["shares"] for f in Fe):>9.0f}')
    rr, re_ = rc[rc[:, 3] == 1], rc[rc[:, 3] != 1]
    say(f'  {"REPLAY":<10} | {len(rc):>6} | {np.mean(rc[:, 0] > 1e-9) * 100 if len(rc) else 0:>2.0f}% | ${rc[:, 0].sum():>+8.2f}  | {len(rr):>4} ({len(rr) * 100 / max(len(rc), 1):2.0f}%) ${rr[:, 0].sum():>+8.2f} | {len(re_):>4} ${re_[:, 0].sum():>+8.2f}    | {r["entries"]:>11} |')
    # ---- where they differ: by game
    say('')
    lg = collections.defaultdict(lambda: [0, 0.0, ''])
    for c in C:
        lg[int(c['g'])][0] += 1
        lg[int(c['g'])][1] += c['pnl']
        lg[int(c['g'])][2] = (c.get('title') or '')[:34]
    rg = collections.defaultdict(lambda: [0, 0.0])
    for row, g in zip(cl[keep], gid[keep]):
        rg[int(g)][0] += 1
        rg[int(g)][1] += row[0]
    both = set(lg) & set(rg)
    only_l, only_r = set(lg) - set(rg), set(rg) - set(lg)
    say(f'GAMES: traded by both {len(both)} (live ${sum(lg[g][1] for g in both):+.2f}, replay ${sum(rg[g][1] for g in both):+.2f}) | live only {len(only_l)} (${sum(lg[g][1] for g in only_l):+.2f}) | replay only {len(only_r)} (${sum(rg[g][1] for g in only_r):+.2f})')
    diff = sorted(set(lg) | set(rg), key=lambda g: -abs(lg[g][1] - rg[g][1]))[:12]
    say('the games where the two differ most:')
    for g in diff:
        say(f'   {lg[g][2] or g!s:<34} live {lg[g][0]:>2} trades ${lg[g][1]:>+7.2f} | replay {rg[g][0]:>2} trades ${rg[g][1]:>+7.2f}')
    open(os.path.join(sig, 'replay_vs_live.txt'), 'w', encoding='utf-8').write('\n'.join(out) + '\n')


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('cmd', choices=['prepare', 'compare'])
    ap.add_argument('--db')
    ap.add_argument('--out')
    ap.add_argument('--since')
    ap.add_argument('--signals')
    ap.add_argument('--data')
    ap.add_argument('--name', default='makersteer_causal.npz')
    ap.add_argument('--from', dest='t_from')
    ap.add_argument('--to', dest='t_to')
    ap.add_argument('--L', type=int, default=1, help='the reaction the replay gives the bot, in seconds (1-4)')
    ap.add_argument('--collector-from', help='when the collector started recording (the warm-up counts from then for games already running)')
    a = ap.parse_args()
    prepare(a) if a.cmd == 'prepare' else compare(a)


if __name__ == '__main__':
    main()
