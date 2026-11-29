"""Cumulative closed $ of the reference replay's base (F5's rules), f5x2 (the same, every buy doubled) and fhx (FHX's rules,
doubled), by close time, every 3 h (28 Nov 2026, owner's chart). A trade counts in the part where it was ENTERED."""
import json, os, sys, time
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import bysport as BS
H = os.path.expanduser('~/swifteye')
S = json.load(open(os.path.join(H, 'research', 'reference', 'slices.json')))
names = {'base': 'F5 (current rules, 10.2 sh)', 'f5x2': 'F5 doubled (20.4 sh)', 'fhx': 'FHX (doubled)'}
ev = {k: [] for k in names}
for s in S:
    L = (BS.T(s['b']) - BS.T(s['a'])) / 4
    for k in range(4):
        lo, hi = BS.T(s['a']) + k * L, BS.T(s['a']) + (k + 1) * L
        for v in names:
            p = f'{H}/simbatch/{s["name"]}/chunk{k}/simvar/{s["name"]}/{v}/journal.jsonl'
            if not os.path.exists(p):
                continue
            for l in open(p):
                r = json.loads(l)
                if r.get('kind') == 'close' and lo <= r['t'] - 1000 * r.get('held_s', 0) < hi:
                    ev[v].append((r['t'], r['pnl'], r['t'] - 1000 * r.get('held_s', 0)))
names['mk1'] = 'MK1 (FHX 20-24 h, F6 the rest)'
ev['mk1'] = sorted([x for x in ev['f5x2'] if time.localtime(x[2] / 1000).tm_hour < 20] + [x for x in ev['fhx'] if time.localtime(x[2] / 1000).tm_hour >= 20])
t0, t1 = BS.T('2026-11-17 09:00'), max(max((e[0] for e in x), default=0) for x in ev.values())
rows, t = [], t0
while t <= t1 + 3 * 3.6e6:
    row = {'time': time.strftime('%Y-%m-%dT%H:%M', time.localtime(t / 1000))}
    for v, lab in names.items():
        row[lab] = round(sum(x[1] for x in ev[v] if x[0] <= t), 2)
    rows.append(row)
    t += 3 * 3.6e6
print(json.dumps(rows))
for v, lab in names.items():
    print(lab, round(sum(x[1] for x in ev[v]), 2), len(ev[v]), file=sys.stderr)
