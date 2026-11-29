"""The replay (simbot.py) against what ran live, bot by bot and fill by fill (26 Nov 2026, owner: paper, real, backtest and
replay "have to be identical").
  python -I tools/maker/simcompare.py --sim ~/swifteye/sim/day26 --from "2026-11-26 06:40" --to "2026-11-26 17:26" [--bots maker_f5 ...]
For each bot: trades ENTERED in the window (closed), and every fill of the live journal against the replay's: the same game,
side, kind and price within 20 s = the same fill. Prints what matched, what only one side has, and the dollars of each.
Real (maker_freal/real_journal.jsonl) is compared with the replay of the real bot over the real-money windows."""
import argparse, collections, datetime as dt, json, os

H = os.path.expanduser('~/swifteye')
local_ms = lambda s: int(dt.datetime.strptime(s, '%Y-%m-%d %H:%M').timestamp() * 1000)
REAL_WINDOWS = [('2026-11-26 06:58', '2026-11-26 07:53'), ('2026-11-26 08:00', '2026-11-26 09:04'), ('2026-11-26 12:38', '2026-11-26 14:16'), ('2026-11-26 14:19', '2026-11-26 17:25')]


def load(path, a, b):
    J = []
    for l in open(path, encoding='utf-8', errors='replace'):
        try:
            j = json.loads(l)
        except Exception:
            continue
        J.append(j)
    fills = [j for j in J if j.get('kind') == 'fill' and a <= j['t'] < b]
    closes = [j for j in J if j.get('kind') == 'close' and a <= j['t'] - 1000 * (j.get('held_s') or 0) < b]
    return fills, closes


def match(A, B, tol_ms=20_000):
    """Pairs of the same fill (game, side, kind; price within 1c; time within tol), greedy in time order."""
    used, pairs = set(), []
    for i, f in enumerate(A):
        best = None
        for j, h in enumerate(B):
            if j in used or h['g'] != f['g'] or h.get('side') != f.get('side') or h.get('what') != f.get('what'):
                continue
            dtm = abs(h['t'] - f['t'])
            if dtm <= tol_ms and abs(float(h['price']) - float(f['price'])) <= 0.0101 and (best is None or dtm < best[0]):
                best = (dtm, j)
        if best:
            used.add(best[1])
            pairs.append((i, best[1], best[0]))
    return pairs


def report(name, live_path, sim_path, windows, out):
    lf, lc, sf, sc = [], [], [], []
    for a, b in windows:
        x = load(live_path, a, b); y = load(sim_path, a, b)
        lf += x[0]; lc += x[1]; sf += y[0]; sc += y[1]
    pairs = match(lf, sf)
    dts = sorted(p[2] for p in pairs)
    med = dts[len(dts) // 2] / 1000 if dts else 0
    out(f'{name}: LIVE {len(lc)} trades ${sum(c["pnl"] for c in lc):+.2f}, {len(lf)} fills | REPLAY {len(sc)} trades ${sum(c["pnl"] for c in sc):+.2f}, {len(sf)} fills | '
        f'same fill in both: {len(pairs)} ({100 * len(pairs) / max(len(lf), 1):.0f}% of live, {100 * len(pairs) / max(len(sf), 1):.0f}% of replay; time apart median {med:.1f} s)')
    return lf, sf, pairs


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--sim', required=True)
    ap.add_argument('--from', dest='t_from', required=True)
    ap.add_argument('--to', dest='t_to', required=True)
    ap.add_argument('--bots', nargs='*')
    ap.add_argument('--detail', help='a bot to list fill by fill')
    a = ap.parse_args()
    sim = os.path.expanduser(a.sim)
    w = [(local_ms(a.t_from), local_ms(a.t_to))]
    bots = a.bots or sorted(d for d in os.listdir(sim) if os.path.isdir(os.path.join(sim, d)))
    lines = []
    out = lambda s: (lines.append(s), print(s, flush=True))
    out(f'REPLAY {sim} against LIVE, {a.t_from} - {a.t_to}')
    res = {}
    for b in bots:
        lp = os.path.join(H, b, 'journal.jsonl')
        if b == 'maker_freal':
            continue                         # its live paper journal mixes paper and real hours: real is compared below
        res[b] = report(b, lp, os.path.join(sim, b, 'journal.jsonl'), w, out)
    if 'maker_freal' in bots:
        rw = [(max(local_ms(x), w[0][0]), min(local_ms(y), w[0][1])) for x, y in REAL_WINDOWS if local_ms(y) > w[0][0] and local_ms(x) < w[0][1]]
        res['REAL'] = report('REAL (real-money windows) vs the replay of the real bot', os.path.join(H, 'maker_freal', 'real_journal.jsonl'), os.path.join(sim, 'maker_freal', 'journal.jsonl'), rw, out)
    if a.detail in res:
        lf, sf, pairs = res[a.detail]
        pl = {p[0]: p for p in pairs}
        ps = {p[1] for p in pairs}
        out(f'\n{a.detail}: every fill (L = live only, R = replay only, = = both)')
        ev = [('L' if i not in pl else '=', f) for i, f in enumerate(lf)] + [('R', f) for j, f in enumerate(sf) if j not in ps]
        for tag, f in sorted(ev, key=lambda e: e[1]['t']):
            out(f'   {tag} {dt.datetime.fromtimestamp(f["t"] / 1000):%H:%M:%S} {(f.get("title") or str(f["g"]))[:30]:30s} {f.get("what"):5s} {f.get("side"):4s} {float(f["price"]):.2f} x {float(f["shares"]):.2f}')
    open(os.path.join(sim, 'compare.txt'), 'w', encoding='utf-8').write('\n'.join(lines) + '\n')


if __name__ == '__main__':
    main()
