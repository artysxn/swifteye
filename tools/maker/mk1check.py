"""MK1 check (28 Nov 2026): F6 (f5x2) against FHX by 4-hour block of entry in one replay slice, and MK1 = FHX in 20-24 h, F6 the rest.
  python -I tools/maker/mk1check.py SLICE FROM TO"""
import json, os, sys, time, collections
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import bysport as BS
H = os.path.expanduser('~/swifteye')
s, a, b = sys.argv[1], sys.argv[2], sys.argv[3]
def trades(v):
    L = (BS.T(b) - BS.T(a)) / 4; out = []
    for k in range(4):
        for l in open(f'{H}/simbatch/{s}/chunk{k}/simvar/{s}/{v}/journal.jsonl'):
            r = json.loads(l)
            if r.get('kind') == 'close':
                e = r['t'] - 1000 * r.get('held_s', 0)
                if BS.T(a) + k * L <= e < BS.T(a) + (k + 1) * L: out.append((e, r['pnl']))
    return out
F, X = trades('f5x2'), trades('fhx')
blk = collections.defaultdict(lambda: [0.0, 0.0])
for e, p in F: blk[time.localtime(e / 1000).tm_hour // 4 * 4][0] += p
for e, p in X: blk[time.localtime(e / 1000).tm_hour // 4 * 4][1] += p
print(f'{s}: F6 ${sum(p for _, p in F):+.2f} ({len(F)}) | FHX ${sum(p for _, p in X):+.2f} ({len(X)})')
for k in sorted(blk): print(f'   {k:02d}-{k + 4:02d}h  F6 {blk[k][0]:+8.2f} | FHX {blk[k][1]:+8.2f} | FHX - F6 {blk[k][1] - blk[k][0]:+7.2f}')
ev = lambda e: time.localtime(e / 1000).tm_hour >= 20
mk = sum(p for e, p in F if not ev(e)) + sum(p for e, p in X if ev(e))
print(f'MK1 (FHX 20-24 h, F6 the rest) ${mk:+.2f} vs F6 ${sum(p for _, p in F):+.2f}: {mk - sum(p for _, p in F):+.2f}')
