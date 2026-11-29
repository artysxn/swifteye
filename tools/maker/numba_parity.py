"""Proof that the compiled loops (tools/waves/lead.py with numba) give the SAME numbers as the reference Python loops
(26 Nov 2026, owner: "Go ahead" on numba to cut the decision time).

For recorded games, at random seconds, the live decision's inputs (feat.at: the 173 model inputs for a buy and for a
sale, and the plain facts) are computed twice, USE_NUMBA False and True, and compared BIT FOR BIT; the model's calls too.
Also the two loops alone on every captured input, and how long a decision takes each way.
  python -I tools/maker/numba_parity.py [--games 20] [--per 3]
Gentle on the live database: one game's rows at a time, by game id."""
import argparse, os, random, sqlite3, sys, time
import numpy as np
HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import feat as FT  # noqa: E402
import model as MD  # noqa: E402
import parity as PT  # noqa: E402
import lead as L  # noqa: E402  (feat put tools/waves on the path)


def same(a, b):
    if isinstance(a, np.ndarray) or isinstance(b, np.ndarray):
        a, b = np.asarray(a), np.asarray(b)
        return a.shape == b.shape and a.dtype == b.dtype and (np.array_equal(a.view(np.uint8), b.view(np.uint8)) if a.dtype.kind == 'f' else np.array_equal(a, b))
    if isinstance(a, dict):
        return a.keys() == b.keys() and all(same(a[k], b[k]) for k in a)
    if isinstance(a, (list, tuple)):
        return len(a) == len(b) and all(same(x, y) for x, y in zip(a, b))
    if isinstance(a, float) and isinstance(b, float) and a != a and b != b:
        return True
    return a == b


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--db', default=os.path.expanduser('~/swifteye/oddsfeed.db'))
    ap.add_argument('--games', type=int, default=20)
    ap.add_argument('--per', type=int, default=3)
    a = ap.parse_args()
    assert L._NJIT is not None, 'numba is not installed'
    rng = random.Random(7)
    db = sqlite3.connect('file:' + a.db + '?mode=ro', uri=True, timeout=10)
    model = MD.Model(os.path.expanduser('~/swifteye/maker_freal/model.npz'))
    # recent in-play games of the sports the bots trade, with enough rows
    now = int(time.time() * 1000)
    rows = db.execute("SELECT id, sport, start_ms FROM matches WHERE start_ms BETWEEN ? AND ? ORDER BY start_ms DESC LIMIT 400", (now - 36 * 3600_000, now)).fetchall()
    rows = [r for r in rows if r[1] in FT.TWO_WAY]
    rng.shuffle(rows)
    # capture every call of the two loops, to compare them alone as well
    cap_ls, cap_tr = [], []
    ls0, tr0 = L.lead_state, L.trends
    def ls_wrap(pm, sl, P=L.LEAD):
        cap_ls.append((np.array(pm), np.array(sl)))
        return ls0(pm, sl, P)
    def tr_wrap(p, P=L.TREND):
        cap_tr.append(np.array(p))
        return tr0(p, P)
    L.lead_state, L.trends = ls_wrap, tr_wrap
    checked = diff = 0
    t_py, t_nb = [], []
    games = 0
    for m, sport, start in rows:
        if games >= a.games:
            break
        pm, bk = PT.load(db, m)
        home = [r for r in pm if r[2] == 'home']
        if len(home) < 300 or not bk:
            continue
        ts = [r[0] for r in home]
        lo, hi = max(ts[0], start) + 15 * 60_000, ts[-1]
        if hi <= lo:
            continue
        games += 1
        for T in sorted(rng.uniform(lo, hi) for _ in range(a.per)):
            T = int(T)
            L.USE_NUMBA = False
            t0 = time.time(); r0 = FT.at(pm, bk, sport, start, T); t_py.append(time.time() - t0)
            L.USE_NUMBA = True
            t0 = time.time(); r1 = FT.at(pm, bk, sport, start, T); t_nb.append(time.time() - t0)
            if r0 is None and r1 is None:
                continue
            checked += 1
            ok = same(r0, r1)
            if ok and r0 is not None:
                for k in ('row_buy', 'row_sell'):
                    ok = ok and model.call(np.nan_to_num(r0[k]).astype(np.float64)) == model.call(np.nan_to_num(r1[k]).astype(np.float64))
            if not ok:
                diff += 1
                bad = [k for k in r0 if not same(r0[k], r1[k])] if r0 and r1 else ['None']
                print(f'   DIFFERENT: game {m} at {T}: {bad}')
    L.lead_state, L.trends = ls0, tr0
    # the loops alone, on every input captured
    loop_diff = 0
    for pm_, sl_ in cap_ls:
        L.USE_NUMBA = True
        if not same(L._lead_state_py(pm_, sl_), L.lead_state(pm_, sl_)):
            loop_diff += 1
    for p_ in cap_tr:
        if not same(L._trends_py(p_), L.trends(p_)):
            loop_diff += 1
    print(f'{games} games, {checked} decisions compared: {checked - diff} identical bit for bit (inputs AND the model calls), {diff} different')
    print(f'the two loops alone: {len(cap_ls)} lead_state + {len(cap_tr)} trends inputs: {len(cap_ls) + len(cap_tr) - loop_diff} identical, {loop_diff} different')
    tp, tn = np.median(t_py[1:] or t_py), np.median(t_nb[1:] or t_nb)
    print(f'one decision (feat.at): reference {tp * 1000:.0f} ms, compiled {tn * 1000:.0f} ms median ({tp / tn:.1f}x faster); slowest {max(t_py) * 1000:.0f} -> {max(t_nb[1:] or t_nb) * 1000:.0f} ms')
    return 0 if diff == 0 and loop_diff == 0 else 1


if __name__ == '__main__':
    sys.exit(main())
