"""The REFERENCE REPLAY (owner's system rules, 28 Nov 2026): the CURRENT rules and code of the real bot on EVERY recorded day, as
close to reality as the recordings allow, with known faults fixed backwards. The number to quote; old totals are not.

  python -I tools/maker/reference.py prepare            # slices up to now, their game results (mkresults --gamma)
  python -I tools/maker/reference.py run [--force] [--variants FILE]   # the replays (only while Real is OFF unless --force)
  python -I tools/maker/reference.py report             # by slice, day and sport, fixes applied

Slices (research/reference/slices.json):
  17 Nov 10:00 - 20 Nov 00:00  older recording (as below)
  20 Nov 00:00 - 23 Nov 12:00  older recording (research/lab, stand-in token ids, public prints); the live model was trained on
                               these days: IN SAMPLE, optimistic
  24 Nov 18:37 - 26 Nov 17:26  research/all2426, public prints, the replay's own decision scheduler
  26 Nov 20:00 onward          12-hour slices from 08:00 / 20:00: the LIVE trade stream (--trades) and the LIVE decision moments
                               (--decisions), as reality; a slice is run once it ended 2 h ago (its games closed)
The rules: a fresh copy of maker_freal/config.json + model.npz in ~/swifteye/ref_cfg at every run (mode paper).
Fixes (research/reference/fixes.json): {"exclude_games": {"<match id>": "why"}, "exclude_windows": [[from, to, "why"]]}; the report
drops those trades and says how many. Not in any replay: order pulls on silence, Wi-Fi dropouts, Polymarket halts, keeper refusals."""
import argparse
import collections
import json
import os
import shutil
import sqlite3
import subprocess
import sys
import time
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import bysport as BS  # noqa: E402

H = os.path.expanduser('~/swifteye')
R = os.path.join(H, 'research', 'reference')
T = BS.T
fmt = lambda ms: time.strftime('%Y-%m-%d %H:%M', time.localtime(ms / 1000))
LIVE_FROM = T('2026-11-26 20:00')


def slices():
    out = [dict(name='ref1720', a='2026-11-17 10:00', b='2026-11-20 00:00', signals=os.path.join(H, 'research', 'lab'), any_tokens=True, live=False, note='older recording, model in sample'),
           dict(name='ref2023', a='2026-11-20 00:00', b='2026-11-23 12:00', signals=os.path.join(H, 'research', 'lab'), any_tokens=True, live=False, note='older recording, model in sample'),
           dict(name='ref2426', a='2026-11-24 18:37', b='2026-11-26 17:26', signals=os.path.join(H, 'research', 'all2426'), any_tokens=False, live=False, note='public prints, scheduler')]
    t = LIVE_FROM
    now = time.time() * 1000
    while t + 12 * 3.6e6 + 2 * 3.6e6 <= now:
        e = t + 12 * 3.6e6
        name = 'ref' + time.strftime('%m%d%H', time.localtime(t / 1000))
        out.append(dict(name=name, a=fmt(t), b=fmt(e), signals=os.path.join(R, name), any_tokens=False, live=True, note='live trades + live decisions'))
        t = e
    return out


def prepare(a):
    os.makedirs(R, exist_ok=True)
    S = slices()
    for s in S:
        if s['live'] and not os.path.exists(os.path.join(s['signals'], 'results.json')):
            os.makedirs(s['signals'], exist_ok=True)
            fr = fmt(T(s['a']) - 3600_000)
            to = fmt(T(s['b']) + 2 * 3600_000)
            r = subprocess.run([os.path.join(H, 'venv-lab/bin/python'), '-I', os.path.join(HERE, 'mkresults.py'), '--out', s['signals'], '--from', fr, '--to', to, '--gamma'], capture_output=True, text=True)
            print(s['name'], (r.stdout.strip().splitlines() or ['?'])[-1])
    json.dump(S, open(os.path.join(R, 'slices.json'), 'w'), indent=1)
    if not os.path.exists(os.path.join(R, 'fixes.json')):
        json.dump({'exclude_games': {}, 'exclude_windows': [], 'notes': 'known faults to fix backwards (owner rule 4)'}, open(os.path.join(R, 'fixes.json'), 'w'), indent=1)
    print(f'{len(S)} slices -> {R}/slices.json')


def real_on():
    try:
        return bool(json.load(urllib.request.urlopen('http://127.0.0.1:8787/maker', timeout=5)).get('real'))
    except Exception:
        return False


def run(a):
    if real_on() and not a.force:
        raise SystemExit('Real is ON: the reference replay waits (replays beside a real run stalled the bot on 27 Nov); --force overrides')
    S = json.load(open(os.path.join(R, 'slices.json')))
    cfg = os.path.join(H, 'ref_cfg')
    os.makedirs(cfg, exist_ok=True)
    c = json.load(open(os.path.join(H, 'maker_freal', 'config.json')))
    c.update(mode='paper', mirror=False)
    json.dump(c, open(os.path.join(cfg, 'config.json'), 'w'), indent=1)
    shutil.copy2(os.path.join(H, 'maker_freal', 'model.npz'), os.path.join(cfg, 'model.npz'))
    json.dump({'at': time.time(), 'config': c}, open(os.path.join(R, 'rules_used.json'), 'w'), indent=1)
    V = os.path.expanduser(a.variants) if a.variants else os.path.join(H, 'simbatch', 'empty.json')
    batches = []
    for s in S:
        args = ['--base', 'ref_cfg']
        if s['any_tokens']:
            args.append('--any-tokens')
        if s['live']:
            args += ['--trades', os.path.join(H, 'maker_freal', 'live_trades.jsonl'), '--decisions', os.path.join(H, 'maker_freal', 'live_decisions.jsonl')]
        batches.append(dict(name=s['name'], variants=V, signals=s['signals'], **{'from': s['a'], 'to': s['b']}, args=args))
    bj = os.path.join(R, 'batches.json')
    json.dump(batches, open(bj, 'w'), indent=1)
    cmd = [os.path.join(H, 'venv-lab/bin/python'), '-I', '-u', os.path.join(HERE, 'simrun.py'), bj, '--workers', str(a.workers)] + (['--force'] if a.force else [])
    print(f'{len(S)} slices with the rules of maker_freal as of now -> simrun ({a.workers} at a time), log {R}/run.log')
    subprocess.Popen(['nohup'] + cmd, stdout=open(os.path.join(R, 'run.log'), 'w'), stderr=subprocess.STDOUT, start_new_session=True)


def report(a):
    S = json.load(open(os.path.join(R, 'slices.json')))
    fx = json.load(open(os.path.join(R, 'fixes.json')))
    ex_g = {int(k) for k in fx.get('exclude_games', {})}
    ex_w = [(T(w[0]), T(w[1])) for w in fx.get('exclude_windows', [])]
    db = sqlite3.connect('file:' + H + '/oddsfeed.db?mode=ro', uri=True, timeout=30)
    grp = {}

    def G(g):
        if g not in grp:
            r = db.execute('SELECT sport, league, home FROM matches WHERE id = ?', (int(g),)).fetchone()
            grp[g] = BS.region(*r) if r else '?'
        return grp[g]
    rules = json.load(open(os.path.join(R, 'rules_used.json'))) if os.path.exists(os.path.join(R, 'rules_used.json')) else {}
    print(f'REFERENCE REPLAY: the rules of maker_freal as of {time.strftime("%d %b %H:%M", time.localtime(rules.get("at", 0)))}; fixes: {len(ex_g)} games, {len(ex_w)} windows excluded')
    day = collections.defaultdict(lambda: [0.0, 0, 0.0])
    sp = collections.defaultdict(lambda: [0.0, 0, 0.0])
    dropped = 0
    for s in S:
        cs = BS.chunked(s['name'], s['a'], s['b'])
        if not cs:
            print(f'   {s["name"]:10s} {s["a"]} - {s["b"]}: not run yet')
            continue
        keep = [c for c in cs if c[1] not in ex_g and not any(x <= c[0] < y for x, y in ex_w)]
        dropped += len(cs) - len(keep)
        p, sh = sum(c[2] for c in keep), sum(c[3] for c in keep)
        print(f'   {s["name"]:10s} {s["a"]} - {s["b"]}: ${p:+8.2f} | {len(keep):4d} trades | {100 * p / max(sh, 1e-9):+6.2f}c a share | {s["note"]}')
        for e, g, pp, ss in keep:
            d = time.strftime('%a %d %b', time.localtime(e / 1000))
            day[d][0] += pp
            day[d][1] += 1
            day[d][2] += ss
            k = G(g)
            sp[k][0] += pp
            sp[k][1] += 1
            sp[k][2] += ss
    print(f'trades dropped by the fixes: {dropped}')
    print('by day: ' + ' | '.join(f'{d} ${v[0]:+.2f} ({v[1]})' for d, v in sorted(day.items(), key=lambda kv: time.strptime(kv[0][4:] + ' 2026', '%d %b %Y'))))
    print('by sport / region (worst first): ' + ' | '.join(f'{k} ${v[0]:+.2f} ({v[1]})' for k, v in sorted(sp.items(), key=lambda kv: kv[1][0])[:12]))
    tot = sum(v[0] for v in day.values())
    print(f'TOTAL ${tot:+.2f} on {sum(v[1] for v in day.values())} trades over {len(day)} days')


if __name__ == '__main__':
    ap = argparse.ArgumentParser()
    ap.add_argument('cmd', choices=['prepare', 'run', 'report'])
    ap.add_argument('--force', action='store_true')
    ap.add_argument('--variants')
    ap.add_argument('--workers', type=int, default=3)
    a = ap.parse_args()
    {'prepare': prepare, 'run': run, 'report': report}[a.cmd](a)
