"""Bets on Polymarket's 'over 2.5 maps' and '2-0' markets where the model disagrees (29 Nov 2026).

    python totals_bets.py      (after totals.py; fetches the markets' trade lists into cache/tapes)

Decision 15 minutes before map 1 on the minute price; buy at the NEXT REAL TRADE before map 1 + 1c + fee; no trade, no bet.
Also shown: buying at the minute price + 1c (what the quote alone suggests).
"""
import json
import os
import sys
from concurrent.futures import ThreadPoolExecutor

HERE = os.path.dirname(os.path.abspath(__file__))
CACHE = os.path.join(HERE, 'cache')
sys.path.insert(0, HERE)
import pm_fetch  # noqa: E402
import tapes as TP  # noqa: E402
from compare import price_at  # noqa: E402

FEE = 0.05


def main():
    res = json.load(open(os.path.join(CACHE, 'totals_rows.json')))
    os.makedirs(TP.TAPES, exist_ok=True)
    cids = sorted({r[5] for k in ('over 2.5 maps', '2-0 (map handicap -1.5)') for r in res[k] if r[5]})
    pm_fetch.GAP = 0.12
    with ThreadPoolExecutor(4) as ex:
        list(ex.map(TP.tape, cids))
    ev = [json.loads(l) for l in open(os.path.join(CACHE, 'pm_totals.jsonl')) if l.strip()]
    tok = {m['cid']: m['tokens'][0] for e in ev for m in e['markets'] if m.get('cid') and m['tokens']}
    for name in ('over 2.5 maps', '2-0 (map handicap -1.5)'):
        rows = res[name]
        print(f'\n{name}: {len(rows)} markets')
        for per, sel in (('16 Oct - 15 Nov', lambda r: r[4] < '2026-11-16'), ('16-29 Nov (test)', lambda r: r[4] >= '2026-11-16')):
            s = [r for r in rows if sel(r)]
            for edge in (0.03, 0.06, 0.10):
                out = {'quote': [0, 0.0], 'trade': [0, 0.0]}
                for model, pm, y, vol, day, cid, first_is_yes, t1 in s:
                    hist = json.load(open(os.path.join(CACHE, 'pm_prices', f'{tok[cid]}.json')))
                    D = t1 - 900
                    q, _ = price_at(hist, D)
                    if q is None:
                        continue
                    qy = q if first_is_yes else 1 - q                     # quote of the "yes" side (over / 2-0)
                    tp = json.load(open(os.path.join(TP.TAPES, f'{cid}.json'))) if os.path.exists(os.path.join(TP.TAPES, f'{cid}.json')) else []
                    nxt = [x for x in tp if D < x[0] < t1 - 60]
                    fill = None if not nxt else (nxt[0][1] if first_is_yes else 1 - nxt[0][1])
                    for side in (1, 0):
                        mine, quote = (model, qy) if side else (1 - model, 1 - qy)
                        if mine - (quote + 0.01) < edge:
                            continue
                        won = (y == 1) == (side == 1)
                        for how, px in (('quote', quote), ('trade', None if fill is None else (fill if side else 1 - fill))):
                            if px is None:
                                continue
                            cost = px + 0.01 + FEE * px * (1 - px)
                            if 0.05 <= cost <= 0.95:
                                out[how][0] += 1
                                out[how][1] += (1 / cost if won else 0) - 1
                print(f'  {per:17s} edge {edge:.2f}: at the quote {out["quote"][0]:3d} bets {out["quote"][1] / max(out["quote"][0], 1) * 100:+.0f}%'
                      f' | at the next real trade {out["trade"][0]:3d} bets {out["trade"][1] / max(out["trade"][0], 1) * 100:+.0f}%')


if __name__ == '__main__':
    main()
