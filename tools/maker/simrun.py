"""Run replay batches fast (owner, 28 Nov 2026: "Why do the replays take so long? ... Optimize that"). Replaces the simq*.sh queues:
no fixed 90 s gaps between parts, the next part starts the moment one ends, and N parts at once: 3 while Real is OFF, none while it
is ON (replays beside a real run stalled the bot on 27 Nov; --force runs 1 at low priority). Each batch runs from a frozen copy
of the code (as simq3.sh did), so edits meanwhile never mix in. Results are the same as before: the same simbatch / simbot code.

  python -I tools/maker/simrun.py BATCHES.json [--workers 3] [--force]
  BATCHES.json: [{"name": "x", "variants": "~/swifteye/simbatch/empty.json", "signals": "~/swifteye/research/night28",
                  "from": "2026-11-27 17:30", "to": "2026-11-28 06:30", "args": ["--trades", "...", "--base", "ref_cfg"]}, ...]"""
import argparse
import json
import os
import shutil
import subprocess
import sys
import time
import urllib.request

H = os.path.expanduser('~/swifteye')
PY = os.path.join(H, 'venv-lab', 'bin', 'python')
SRC = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def real_on():
    try:
        return bool(json.load(urllib.request.urlopen('http://127.0.0.1:8787/maker', timeout=5)).get('real'))
    except Exception:
        return False


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('batches')
    ap.add_argument('--workers', type=int, default=3)
    ap.add_argument('--chunks', type=int, default=4)
    ap.add_argument('--force', action='store_true')
    a = ap.parse_args()
    B = json.load(open(os.path.expanduser(a.batches)))
    workers = a.workers
    if real_on():
        if not a.force:
            raise SystemExit('Real is ON: no replays now (--force runs one part at a time at low priority)')
        workers = 1
    jobs, t0 = [], time.time()
    for b in B:
        D = os.path.join(H, 'simbatch', b['name'])
        os.makedirs(D, exist_ok=True)
        shutil.rmtree(os.path.join(D, 'tools'), ignore_errors=True)
        shutil.copytree(SRC, os.path.join(D, 'tools'), ignore=shutil.ignore_patterns('__pycache__'))     # SRC = swifteye-src/tools
        base = [PY, '-I', '-u', os.path.join(D, 'tools', 'maker', 'simbatch.py'), '--name', b['name'], '--signals', os.path.expanduser(b['signals']),
                '--from', b['from'], '--to', b['to'], '--variants', os.path.expanduser(b['variants']), '--chunks', str(a.chunks), '--nice', '15'] + b.get('args', [])
        r = subprocess.run(base + ['--setup-only'], cwd=D, capture_output=True, text=True)
        if r.returncode:
            print(f'{b["name"]}: setup failed: {r.stderr[-400:]}', flush=True)
            continue
        b['_cmd'] = base
        for c in range(a.chunks):
            jobs.append((b, c))
    print(f'{time.strftime("%H:%M:%S")} {len(jobs)} parts of {len(B)} batches, {workers} at a time', flush=True)
    running, done = [], set()
    while jobs or running:
        while jobs and len(running) < workers:
            if real_on() and not a.force:
                print(f'{time.strftime("%H:%M:%S")} Real went ON: no new parts (the running ones finish)', flush=True)
                jobs = []
                break
            b, c = jobs.pop(0)
            D = os.path.join(H, 'simbatch', b['name'])
            log = open(os.path.join(D, '..', f'{b["name"]}_c{c}.out'), 'w')
            p = subprocess.Popen(b['_cmd'] + ['--parallel', '1', '--run-chunks', str(c)], cwd=D, stdout=log, stderr=subprocess.STDOUT)
            running.append((b, c, p, log, time.time()))
            print(f'{time.strftime("%H:%M:%S")} {b["name"]} part {c} starts', flush=True)
        time.sleep(2)
        for x in list(running):
            b, c, p, log, ts = x
            if p.poll() is not None:
                log.close()
                running.remove(x)
                print(f'{time.strftime("%H:%M:%S")} {b["name"]} part {c} done in {time.time() - ts:.0f} s (exit {p.returncode})', flush=True)
                if not any(bb is b for bb, _ in jobs) and not any(r[0] is b for r in running):
                    D = os.path.join(H, 'simbatch', b['name'])
                    r = subprocess.run(b['_cmd'] + ['--score-only'], cwd=D, capture_output=True, text=True)
                    print(f'{time.strftime("%H:%M:%S")} {b["name"]} scored', flush=True)
    print(f'{time.strftime("%H:%M:%S")} all done in {(time.time() - t0) / 60:.1f} min', flush=True)


if __name__ == '__main__':
    main()
