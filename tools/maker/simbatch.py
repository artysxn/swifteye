"""Many rule variants at once on THE engine (simbot.py), in parallel time chunks, scored against a base (26 Nov 2026 night,
owner: "Find a weakness ... theorize an improvement ... test on backtest and replay and compare to real ... if improved,
implement ... repeat x20").

  python -I tools/maker/simbatch.py --name b1 --signals ~/swifteye/research/all2426 --from "2026-11-24 18:37" --to "2026-11-26 17:26" \
      --base maker_freal --variants variants.json [--chunks 4] [--parallel 3] [--tail-hours 2]

variants.json: {"name": {setting: value, ...}, ...}  (each = the base's config.json + these settings; one bot each, paper)
Each chunk runs simbot.py from its start (every bot flat, wallet fresh) to its end + --tail-hours (so trades can close), and
only trades ENTERED inside the chunk count. All bots of a chunk share the same decisions (the base is the lead), so a
variant's difference from the base is its rules alone. Writes <out>/report.txt: per variant $ / trades / won / fills / c a share
/ held to the result, and against the base game by game (90% range by resampling games, chance it is NOT better)."""
import argparse, collections, datetime as dt, json, os, random, shutil, subprocess, sys, time

HERE = os.path.dirname(os.path.abspath(__file__))
H = os.path.expanduser('~/swifteye')
PY = os.path.join(H, 'venv-lab', 'bin', 'python')
local_ms = lambda s: int(dt.datetime.strptime(s, '%Y-%m-%d %H:%M').timestamp() * 1000)
local_s = lambda s: int(dt.datetime.strptime(s, '%Y-%m-%d %H:%M:%S').timestamp() * 1000)
REAL_WINDOWS = [('run 2', '06:58:26', '07:53:40'), ('run 3', '08:00:54', '09:04:47'), ('run 4', '12:38:40', '14:16:43'), ('run 5', '14:19:20', '17:25:56')]   # 26 Nov, armed -> off
fmt = lambda ms: dt.datetime.fromtimestamp(ms / 1000).strftime('%Y-%m-%d %H:%M')


def make_folders(batch, base, variants, base_set=None):
    root = os.path.join(H, 'simvar', batch)
    if os.path.exists(root):
        shutil.rmtree(root)
    os.makedirs(root)
    cfg0 = json.load(open(os.path.join(H, base, 'config.json')))
    names = ['base'] + list(variants)
    for n in names:
        d = os.path.join(root, n)
        os.makedirs(d)
        c = dict(cfg0)
        c.update(mode='paper', mirror=False)
        c.update(base_set or {})          # --base-set: every bot of the batch, the lead's own settings too (decision timing ...)
        c.update(variants.get(n, {}))
        json.dump(c, open(os.path.join(d, 'config.json'), 'w'), indent=1)
        shutil.copy2(os.path.join(H, base, 'model.npz'), os.path.join(d, 'model.npz'))
    return names


def closes(path, a, b):
    out, fills = [], 0
    if not os.path.exists(path):
        return out, 0
    for l in open(path, encoding='utf-8', errors='replace'):
        try:
            j = json.loads(l)
        except Exception:
            continue
        if j.get('kind') == 'close' and a <= j['t'] - 1000 * (j.get('held_s') or 0) < b:
            out.append(j)
        elif j.get('kind') == 'fill' and j.get('what') == 'entry' and a <= j['t'] < b:
            fills += 1
    return out, fills


def score(out_dir, names, chunks, say):
    per = {n: [] for n in names}
    nf = collections.Counter()
    for i, (a, b) in enumerate(chunks):
        for n in names:
            c, f = closes(os.path.join(out_dir, f'chunk{i}', 'simvar', os.path.basename(out_dir), n, 'journal.jsonl'), a, b)
            per[n] += [(i, x) for x in c]
            nf[n] += f
    base = collections.defaultdict(float)
    for i, c in per['base']:
        base[(i, c['g'])] += c['pnl']
    W = [(local_s(f'2026-11-26 {a_}'), local_s(f'2026-11-26 {b_}')) for _, a_, b_ in REAL_WINDOWS]
    inw = lambda c: any(a_ <= c['t'] - 1000 * (c.get('held_s') or 0) < b_ for a_, b_ in W)
    try:
        rl = [json.loads(l) for l in open(os.path.join(H, 'maker_freal', 'real_journal.jsonl'), encoding='utf-8', errors='replace') if l.strip()]
        rl = [c for c in rl if c.get('kind') == 'close' and inw(c)]
        say(f'real money in the four real windows of 26 Nov (06:58-17:26, trades entered there): {len(rl)} trades ${sum(c["pnl"] for c in rl):+.2f}')
    except Exception:
        pass
    say(f'{"variant":34s} | {"$":>8s} | trades | won | entry fills | c a share | held to result | real windows | vs base game by game (90% range) | not better')
    rows = []
    for n in names:
        L = [c for _, c in per[n]]
        sh = sum(c['shares'] for c in L)
        res = [c for c in L if c['how'] == 'result']
        v = collections.defaultdict(float)
        for i, c in per[n]:
            v[(i, c['g'])] += c['pnl']
        gs = sorted(set(base) | set(v))
        diff = [v[g] - base[g] for g in gs]
        if n != 'base' and diff:
            rng = random.Random(11)
            xs = sorted(sum(rng.choice(diff) for _ in diff) for _ in range(3000))
            cmp_ = f'{sum(diff):+8.2f} [{xs[150]:+6.2f} .. {xs[2850]:+6.2f}] | {sum(x <= 0 for x in xs) / len(xs):4.0%}'
            nb = sum(x <= 0 for x in xs) / len(xs)
        else:
            cmp_, nb = '', 1.0
        tot = sum(c['pnl'] for c in L)
        rows.append((n, tot, nb, sum(diff) if n != 'base' else 0.0))
        rw = [c for c in L if inw(c)]
        say(f'{n:34s} | {tot:+8.2f} | {len(L):6d} | {sum(c["pnl"] > 0 for c in L) / max(len(L), 1):3.0%} | {nf[n]:11d} | {100 * tot / max(sh, 1e-9):+9.2f} | {len(res):4d} {sum(c["pnl"] for c in res):+8.2f} | {len(rw):3d} {sum(c["pnl"] for c in rw):+7.2f} | {cmp_}')
    return rows


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--name', required=True)
    ap.add_argument('--signals', required=True)
    ap.add_argument('--from', dest='t_from', required=True)
    ap.add_argument('--to', dest='t_to', required=True)
    ap.add_argument('--base', default='maker_freal')
    ap.add_argument('--variants', required=True)
    ap.add_argument('--chunks', type=int, default=4)
    ap.add_argument('--parallel', type=int, default=2)
    ap.add_argument('--tail-hours', type=float, default=2.0)
    ap.add_argument('--nice', type=int, default=10)
    ap.add_argument('--any-tokens', action='store_true', help='games with no token ids get placeholder ones (older recordings; nothing is sent)')
    ap.add_argument('--score-only', action='store_true')
    ap.add_argument('--base-set', action='append', default=[], help='key=value for EVERY bot of the batch (lead settings: decide_every_ms=250 ...)')
    ap.add_argument('--trades', help='simbot --trades: a recorded live_trades.jsonl (the stream the live bots saw) instead of the public trades')
    ap.add_argument('--decisions', help='simbot --decisions: a recorded live_decisions.jsonl (the live decision moments, exact) instead of the scheduler')
    ap.add_argument('--setup-only', action='store_true', help='make the bot folders and stop (simq.sh then runs the chunks)')
    ap.add_argument('--run-chunks', type=int, nargs='*', help='run only these chunks, in the folders already made (after a stop)')
    ap.add_argument('--cache-games', type=int, default=80, help='simbot --cache-games (memory: 8 GB Mac)')
    a = ap.parse_args()
    variants = json.load(open(os.path.expanduser(a.variants)))
    out = os.path.join(H, 'simbatch', a.name)
    t0, t1 = local_ms(a.t_from), local_ms(a.t_to)
    step = (t1 - t0) / a.chunks
    chunks = [(int(t0 + i * step), int(t0 + (i + 1) * step)) for i in range(a.chunks)]
    lines = []
    say = lambda s='': (lines.append(s), print(s, flush=True))
    bset = {k: json.loads(v) for k, v in (x.split('=', 1) for x in a.base_set)}
    if a.setup_only:
        make_folders(a.name, a.base, variants, bset)
        return
    if not a.score_only:
        names = ['base'] + list(variants) if a.run_chunks else make_folders(a.name, a.base, variants, bset)
        os.makedirs(out, exist_ok=True)
        procs, todo = [], [(i, c) for i, c in enumerate(chunks) if not a.run_chunks or i in a.run_chunks]
        w0 = time.time()
        while todo or procs:
            while todo and len(procs) < a.parallel:
                i, (ca, cb) = todo.pop(0)
                end = min(cb + int(a.tail_hours * 3600_000), t1 + int(a.tail_hours * 3600_000))
                cmd = ['nice', '-n', str(a.nice), PY, '-I', '-u', os.path.join(HERE, 'simbot.py'), '--signals', os.path.expanduser(a.signals), '--out', os.path.join(out, f'chunk{i}'),
                       '--from', fmt(ca), '--to', fmt(end), '--lead', f'simvar/{a.name}/base', '--also'] + [f'simvar/{a.name}/{n}' for n in names if n != 'base']
                if a.any_tokens:
                    cmd.append('--any-tokens')
                if a.trades:
                    cmd += ['--trades', os.path.expanduser(a.trades)]
                if a.decisions:
                    cmd += ['--decisions', os.path.expanduser(a.decisions)]
                cmd += ['--cache-games', str(a.cache_games)]
                log = open(os.path.join(out, f'chunk{i}.log'), 'w')
                procs.append((i, subprocess.Popen(cmd, stdout=log, stderr=subprocess.STDOUT), log))
            time.sleep(5)
            for p in list(procs):
                if p[1].poll() is not None:
                    p[2].close()
                    procs.remove(p)
                    print(f'  chunk {p[0]} done ({p[1].returncode}) after {time.time() - w0:.0f} s', flush=True)
    names = ['base'] + list(variants)
    say(f'BATCH {a.name}: {len(variants)} variants against the base ({a.base}), {a.t_from} - {a.t_to}, {a.chunks} chunks (each from a flat start, +{a.tail_hours:g} h to close)')
    rows = score(out, names, chunks, say)
    open(os.path.join(out, 'report.txt'), 'w', encoding='utf-8').write('\n'.join(lines) + '\n')
    json.dump([dict(name=n, total=t, not_better=nb, vs_base=d) for n, t, nb, d in rows], open(os.path.join(out, 'scores.json'), 'w'), indent=1)


if __name__ == '__main__':
    main()
