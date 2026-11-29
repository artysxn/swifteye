"""Idea 5 test (28 Nov 2026): the same hours replayed on the book AS RECORDED (our real orders in it) and on the CLEAN book (our real
orders taken out, MAKER_CLEAN_ORDERS). Money game by game, and how often an order is pulled and placed again at the same price
within 5 s (the self-made flapping), inside the real-money windows.
  python -I tools/maker/clean_compare.py"""
import collections
import json
import os
import random
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import bysport as BS  # noqa: E402

H = os.path.expanduser('~/swifteye')
T = BS.T
REAL = [(T('2026-11-27 09:36'), T('2026-11-27 09:53')), (T('2026-11-27 11:17'), T('2026-11-27 13:51')), (T('2026-11-27 14:01'), T('2026-11-27 17:25')),
        (T('2026-11-27 21:19'), T('2026-11-28 06:34'))]
inreal = lambda t: any(a <= t < b for a, b in REAL)


def flaps(b):
    pl = fl = 0
    last = {}
    for k in range(4):
        p = f'{H}/simbatch/{b}/chunk{k}/simvar/{b}/base/orders.jsonl'
        if not os.path.exists(p):
            continue
        for l in open(p):
            r = json.loads(l)
            if not inreal(r['t']):
                continue
            key = (r['game'], r['token'], r['side'], r['price'])
            if r['do'] == 'place':
                pl += 1
                if key in last and last[key][0] == 'cancel' and r['t'] - last[key][1] < 5000:
                    fl += 1
            last[key] = (r['do'], r['t'])
    return pl, fl


for name, raw, clean, a, z in (('27-28 Nov night', 'n28', 'clnb28', '2026-11-27 17:30', '2026-11-28 06:30'), ('27 Nov day', 'd27dep', 'cldb27', '2026-11-27 07:00', '2026-11-27 17:30')):
    A, B = BS.chunked(raw, a, z), BS.chunked(clean, a, z)
    for lab, sel in (('all hours', lambda e: True), ('real-money hours', inreal)):
        ga, gb = collections.defaultdict(float), collections.defaultdict(float)
        for e, g, p, sh in A:
            if sel(e):
                ga[g] += p
        for e, g, p, sh in B:
            if sel(e):
                gb[g] += p
        gs = sorted(set(ga) | set(gb))
        d = [gb[g] - ga[g] for g in gs]
        rng = random.Random(4)
        xs = sorted(sum(rng.choice(d) for _ in d) for _ in range(3000)) if d else [0.0]
        print(f'{name:16s} {lab:17s} | as recorded ${sum(ga.values()):+7.2f} ({sum(1 for e, *_ in A if sel(e))}) | clean ${sum(gb.values()):+7.2f} ({sum(1 for e, *_ in B if sel(e))}) | clean - recorded ${sum(d):+6.2f} [{xs[int(.05 * len(xs))]:+.2f} .. {xs[int(.95 * len(xs)) - 1]:+.2f}]')
    pa, fa = flaps(raw)
    pb, fb = flaps(clean)
    print(f'{"":16s} orders in the real-money hours: as recorded {pa} placements, {fa} re-placed within 5 s ({fa / max(pa, 1):.0%}) | clean {pb}, {fb} ({fb / max(pb, 1):.0%})')
