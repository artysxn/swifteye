"""The paper bot's fills, valued by what REALLY happened afterwards (24 Nov 2026). No orders are placed anywhere.

paperbot.py values a fill two ways, and both are weak in an empty book: A = sold at the raw best bid two passes
later (in a quiet market that bid can be 6c under an 80c price: -$15 on paper), B = held at a mid (not a price
when the book is empty). This script takes the same fills and asks Polymarket's own public record:

  C  REAL SALE   the first real trade after our sale could land (two passes after the fill) in which somebody
                 really SOLD what we hold (a taker sold Yes into a bid / sold No into a bid). That price existed
                 and a real seller got it; the taker fee of 5% x p(1-p) is charged. If the market was decided
                 before any such trade, the shares pay 1 or 0. If neither happened yet: the last recorded bid.
  D  HELD        the market's result if it is decided, else the last real trade (either direction), no fee.

usage: python fillvalue.py [--prefix rec1]      (reads the same files as paperbot.py; public data only, paced)
"""
import sys, os, json, time, datetime as dt
import numpy as np
import paperbot as pb

SN, HERE, PRE, FEE = pb.SN, pb.HERE, pb.PRE, pb.FEE


def later_trades(c, yes, t_lo):
    """Every public trade of the market from t_lo until now: (time, Yes price, +1 taker bought Yes / -1 sold, size)."""
    rows, cur = [], None
    for _ in range(15):
        x = SN.get(f'https://data-api.polymarket.com/v2/trades?condition={c}&limit=1000' + (f'&cursor={cur}' if cur else '')); time.sleep(0.1)
        dta = x.get('data') or []
        rows += [(int(z['timestamp']), (float(z['price']) if z['token_id'] == yes else 1 - float(z['price'])), (1 if (z['side'] == 'BUY') == (z['token_id'] == yes) else -1), float(z['size'])) for z in dta]
        cur = (x.get('pagination') or {}).get('next_cursor')
        if not dta or not cur or rows[-1][0] < t_lo: break
    return sorted(r for r in rows if r[0] >= t_lo)


def result(c, yes):
    """What Yes paid if the market is decided (1.0 / 0.0), else None."""
    x = SN.get('https://clob.polymarket.com/markets/' + c); time.sleep(0.1)
    if not isinstance(x, dict) or not x.get('closed'): return None
    for tk in x.get('tokens') or []:
        if tk.get('winner'): return 1.0 if str(tk.get('token_id')) == str(yes) else 0.0
    return None


def main():
    M, cond, end, created, T, B, C = pb.load()
    NP = len(T)
    out = []
    say = lambda s='': (out.append(s), print(s, flush=True))
    k0 = 0
    if '--from' in pb.ARGS:                                   # only the passes from this time of the first day on
        hh, mm = pb.ARGS[pb.ARGS.index('--from') + 1].split(':')
        k0 = int(np.searchsorted(T, dt.datetime.fromtimestamp(int(T[0])).replace(hour=int(hh), minute=int(mm), second=0, microsecond=0).timestamp()))
    hours = (T[-1] - T[k0]) / 3600
    say(f'{PRE}: {NP - k0} passes over {hours:.1f} hours ({dt.datetime.fromtimestamp(int(T[k0])).strftime("%d %b %H:%M")} to {dt.datetime.fromtimestamp(int(T[-1])).strftime("%d %b %H:%M")})')
    want = set()
    for k in range(k0, NP - 1):
        for d in (0, 3.0, 2.0):
            rate = pb.expected(k, T, B, C, end, d, 300, 3)[0]
            want |= set(np.flatnonzero(np.nan_to_num(rate, nan=0.0) >= 1.0).tolist())
    TR = pb.trades_for(sorted(want), cond, M, int(T[k0]), int(T[-1]))
    step = float(np.median(np.diff(T[k0:]))) / 60
    waits = [m for m in (2, 10, 30, 60) if m >= step - 0.5]
    grid = [(K, d, tg, max(1, round(m / step)), m) for K in (10, 50) for d in (0, 3.0) for tg in (0.0, 0.10) for m in waits]
    runs = []
    for K, d, tg, L, m in grid:
        r = pb.simulate(T, B, C, end, cond, TR, K, d, 3, 1, L, k0=k0, detail=True, tight=tg)
        runs.append((K, d, tg, m, r))
    filled = sorted({f['i'] for *_, r in runs for f in r['fills']})
    say(f'{sum(len(r["fills"]) for *_, r in runs)} fills in {len(grid)} set-ups, in {len(filled)} different markets; reading their later trades and results (about {len(filled) * 0.5:.0f} s)')
    LT, RES = {}, {}
    for i in filled:
        c = cond[i]
        LT[i] = later_trades(c, M[c]['yes'], int(T[k0]))
        RES[i] = result(c, M[c]['yes'])
    now = int(time.time())
    say(f'decided since: {sum(1 for v in RES.values() if v is not None)} of {len(filled)} markets; trades read up to {dt.datetime.fromtimestamp(now).strftime("%H:%M")}')

    def value(f):
        """-> (C $, how C was priced, minutes until the real sale, D $, how D was priced)"""
        i, side, px, n = f['i'], f['side'], f['px'], f['n']
        k = int(np.searchsorted(T, f['t'])); t_exit = int(T[min(k + 2, NP - 1)])
        sale = next((t for t in LT[i] if t[0] >= t_exit and t[2] == -side), None)
        last = LT[i][-1] if LT[i] and LT[i][-1][0] >= t_exit else None
        res = RES[i]
        if sale is not None:
            p = sale[1]; c_pnl, c_how, c_min = (side * (p - px) - FEE * p * (1 - p)) * n, 'sold', (sale[0] - t_exit) / 60
        elif res is not None:
            c_pnl, c_how, c_min = side * (res - px) * n, 'decided', None
        else:
            col = 5 if side > 0 else 6
            p = next((float(B[j, i, col]) for j in range(NP - 1, k, -1) if np.isfinite(B[j, i, col])), px - 0.10 * side)
            c_pnl, c_how, c_min = (side * (p - px) - FEE * p * (1 - p)) * n, 'unsold', None
        if res is not None: d_pnl, d_how = side * (res - px) * n, 'decided'
        elif last is not None: d_pnl, d_how = side * (last[1] - px) * n, 'last trade'
        else:
            p = next((float(B[j, i, 0]) for j in range(NP - 1, k, -1) if np.isfinite(B[j, i, 0])), px)
            d_pnl, d_how = side * (p - px) * n, 'last mid'
        return c_pnl, c_how, c_min, d_pnl, d_how

    say('all $ are for the whole window unless marked "a day". A = fills sold at the bid two passes later (paperbot.py); C = a real later sale; D = held to the result / the last real trade')
    say('FLOOR = the pot share left if a market that earns us under $1 in a UTC day pays nothing (the worst reading of "amounts below $1 will not be paid")')
    say('BOTS = the pot share less 60% of it: what the real reward bots lose on their fills (50-65% of their rewards, 1-23 Nov)')
    say(f'  {"slots":>5} {"dist":>5} {"book":>6} {"wait":>6} | used | pot share $ | FLOOR $ | fills | A $      | C $      (sold / decided / unsold) | D $      | NET $ a day: A / C / FLOOR+A / FLOOR+C / FLOOR+BOTS | a slot-day FLOOR+A')
    keep = {}
    hd = max(hours, 1e-9) / 24
    for K, d, tg, m, r in runs:
        V = [value(f) for f in r['fills']]
        fc, fd = sum(v[0] for v in V), sum(v[3] for v in V)
        how = [sum(1 for v in V if v[1] == h) for h in ('sold', 'decided', 'unsold')]
        sd = max(r['slots'] * r['hours'] / 24, 1e-9)
        fl = sum(v for v in r['by_md'].values() if v >= 1.0)
        mark = ' <- fixed in advance' if (K, d, tg) == (50, 0, 0.0) and m in (30, 60) else ''
        say(f'  {K:>5} {("edge" if d == 0 else f"{d:g}c"):>5} {("any" if tg == 0 else f"<={tg * 100:.0f}c"):>6} {m:>3}min | {r["slots"]:>4.1f} | {r["rew_hi"]:>8.2f}    | {fl:>7.2f} | {r["nf"]:>5} | {r["fa"]:>+8.2f} | {fc:>+8.2f} ({how[0]:>3} / {how[1]:>3} / {how[2]:>3})          | {fd:>+8.2f} '
            f'| {(r["rew_hi"] + r["fa"]) / hd:>+8.2f} / {(r["rew_hi"] + fc) / hd:>+8.2f} / {(fl + r["fa"]) / hd:>+8.2f} / {(fl + fc) / hd:>+8.2f} / {0.4 * fl / hd:>+8.2f} | {(fl + r["fa"]) / sd:>+7.2f}{mark}')
        keep[(K, d, tg, m)] = (r, V)
    for key in ((50, 0, 0.0, 30), (50, 0, 0.0, 60)):
        if key not in keep: continue
        r, V = keep[key]
        say(f'\n50 slots, edge, any book, wait {key[3]} min, by 6-hour block (Norway time): pot share $ | fills | A $ | C $ | slots in use')
        blk = {}
        for h, v in r['by_hour'].items():
            b = blk.setdefault(h // 6, [0.0, 0, 0.0, 0.0, 0.0]); b[0] += v[0]; b[4] += v[2]
        for f, v in zip(r['fills'], V):
            b = blk.setdefault((f['t'] // 3600) // 6, [0.0, 0, 0.0, 0.0, 0.0]); b[1] += 1; b[2] += f['a']; b[3] += v[0]
        for bk in sorted(blk):
            b = blk[bk]
            say(f'   {dt.datetime.fromtimestamp(bk * 6 * 3600).strftime("%d %b %H:00")}  {b[0]:7.2f} | {b[1]:3d} | {b[2]:+8.2f} | {b[3]:+8.2f} | {b[4] / 3600 / 6:5.1f}')
        rew = sorted((v[0] for v in r['by_mkt'].values()), reverse=True)
        say(f'   {len(rew)} markets paid us; the top 5 carry {100 * sum(rew[:5]) / max(sum(rew), 1e-9):.0f}% of the pot share; the worst fill A {min((f["a"] for f in r["fills"]), default=0):+.2f}, C {min((v[0] for v in V), default=0):+.2f}')
    for key in ((50, 0, 0.0, 30), (50, 3.0, 0.0, 30), (50, 0, 0.0, 60)):
        if key not in keep: continue
        r, V = keep[key]
        say(f'\n{key[0]} slots, {"edge" if key[1] == 0 else "3c"}, any book, wait {key[3]} min: every fill (time, side, our price | A | C how | D how | market)')
        for f, v in zip(r['fills'], V):
            px = f['px'] * 100 if f['side'] > 0 else (1 - f['px']) * 100
            say(f"   {dt.datetime.fromtimestamp(f['t']).strftime('%H:%M')} {'Yes' if f['side'] > 0 else 'No '} at {px:3.0f}c x {f['n']:.0f} | A {f['a']:+7.2f} | C {v[0]:+7.2f} {v[1]:<8}{('after %4.0f min' % v[2]) if v[2] is not None else '':<15} | D {v[3]:+7.2f} {v[4]:<10} | {M[cond[f['i']]]['q'][:60]}")
    open(os.path.join(HERE, f'fillvalue_{PRE}{"_fwd" if k0 else ""}.txt'), 'w').write('\n'.join(out) + '\n')


if __name__ == '__main__':
    main()
