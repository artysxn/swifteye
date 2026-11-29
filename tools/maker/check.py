"""One look at the resting-orders bot: is everything running, and what did it do in the last N hours.

  python -I tools/maker/check.py --data ~/swifteye/maker [--hours 1] [--api http://127.0.0.1:8787]

Reads only the bot's own files and two pages of the collector (/clock, /maker). Changes nothing.
"""
import argparse
import collections
import datetime as dt
import json
import os
import re
import statistics as st
import time
import urllib.request


def alive(pid_file):
    try:
        os.kill(int(open(pid_file).read().strip()), 0)
        return True
    except Exception:
        return False


def get(url):
    try:
        with urllib.request.urlopen(url, timeout=8) as r:
            return json.loads(r.read().decode())
    except Exception as e:
        return {'error': type(e).__name__}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--data', required=True)
    ap.add_argument('--hours', type=float, default=1)
    ap.add_argument('--api', default='http://127.0.0.1:8787')
    ap.add_argument('--also', action='append', default=[], help='NAME=FOLDER of another bot on the same feed (duo.py)')
    ap.add_argument('--name', default='A · as built')
    a = ap.parse_args()
    D = os.path.expanduser(a.data)
    now = time.time()
    p = lambda f: os.path.join(D, f)
    size = lambda f: os.path.getsize(p(f)) if os.path.exists(p(f)) else 0
    age = lambda f: (now - os.path.getmtime(p(f))) if os.path.exists(p(f)) else float('inf')
    m = get(a.api + '/maker')
    clock = get(a.api + '/clock')
    print(f'{dt.datetime.now().strftime("%d %b %H:%M:%S")}  bot {"running" if alive(p("bot.pid")) else "NOT RUNNING"} | reporter {"running" if alive(p("notify.pid")) else "NOT RUNNING"} | '
          f'collector {"answers" if "error" not in clock else "DOES NOT ANSWER"} | error file {size("bot.err")} bytes | status written {age("status.txt"):.0f} s ago | reporter log {size("notify.log")} bytes')
    # the machine: disk, the database's write-ahead file, memory of the bot and the collector
    import shutil, subprocess
    db_dir = os.path.dirname(os.path.dirname(D.rstrip('/'))) if os.path.basename(D.rstrip('/')) != 'maker' else os.path.dirname(D.rstrip('/'))
    wal = os.path.join(db_dir, 'oddsfeed.db-wal')
    def rss(pattern):
        try:
            out = subprocess.run(['pgrep', '-f', pattern], capture_output=True, text=True).stdout.split()
            if not out: return 0.0
            ps = subprocess.run(['ps', '-o', 'rss=', '-p', ','.join(out)], capture_output=True, text=True).stdout.split()
            return sum(int(x) for x in ps) / 1024
        except Exception:
            return float('nan')
    def bot_mb():
        try:
            pid = open(p('bot.pid')).read().strip()
            kids = subprocess.run(['pgrep', '-P', pid], capture_output=True, text=True).stdout.split()
            ps = subprocess.run(['ps', '-o', 'rss=', '-p', ','.join([pid] + kids)], capture_output=True, text=True).stdout.split()
            return sum(int(x) for x in ps) / 1024
        except Exception:
            return float('nan')
    print(f'machine: disk free {shutil.disk_usage(D).free / 1e9:.1f} GB | database write-ahead file {(os.path.getsize(wal) / 1e6 if os.path.exists(wal) else 0):.0f} MB (healthy: under 100) | '
          f'memory: bot with its workers {bot_mb():.0f} MB, collector {rss("swifteye/bin/oddsfeed /"):.0f} MB')
    print(f'order keeper: real {m.get("real")} (must be False) | orders in its table {len(m.get("orders") or [])}, real ones among them {sum(1 for o in m.get("orders") or [] if o.get("real"))} | kill switch {m.get("kill")}')
    try:
        S = open(p('status.txt'), encoding='utf-8').read().splitlines()
    except Exception:
        S = []
    for start in ('STEERED', 'wallet:', 'closed trades:', 'by day:', 'now:', 'speed:', 'trade stream:', 'order keeper'):
        line = next((l for l in S if l.startswith(start)), None)
        if line:
            print('  ' + line[:330])
    counts = next((l for l in S if l.startswith('counts since start:')), '')
    sent = {k: int(v) for k, v in re.findall(r'orders a real bot would have sent: (\w+) (\d+)', counts)}
    J = []
    if os.path.exists(p('journal.jsonl')):
        for line in open(p('journal.jsonl'), encoding='utf-8', errors='replace'):
            try:
                J.append(json.loads(line))
            except Exception:
                pass
    if not J:
        print('no journal yet')
        return
    t_first = J[0]['t'] / 1000
    up_h = (now - t_first) / 3600
    if sent:
        print(f'  order messages a real bot would have sent since the start: place {sent.get("place", 0)}, cancel {sent.get("cancel", 0)} = {(sent.get("place", 0) + sent.get("cancel", 0)) / max(up_h * 60, 1):.1f} a minute over {up_h:.1f} h')
    for title, lo in ((f'last {a.hours:g} h', now - a.hours * 3600), ('since the start', 0)):
        W = [j for j in J if j['t'] / 1000 >= lo]
        F = [j for j in W if j.get('kind') == 'fill']
        C = [j for j in W if j.get('kind') == 'close']
        R = [j for j in W if j.get('kind') == 'result']
        line = f'{title}: {len(F)} fills (entries {sum(1 for f in F if f.get("what") == "entry")}, exits {sum(1 for f in F if f.get("what") == "exit")}), {len(C)} trades closed'
        if C:
            line += f', {sum(1 for c in C if c["pnl"] > 1e-9)} won, result ${sum(c["pnl"] for c in C):+.2f} (best ${max(c["pnl"] for c in C):+.2f}, worst ${min(c["pnl"] for c in C):+.2f}; by how: {dict(collections.Counter(c.get("how") for c in C))})'
        line += f', {len(R)} games decided'
        print(line)
        ins = [f['trade_inside_our_recorded_quote_c'] for f in F if f.get('trade_inside_our_recorded_quote_c') is not None]
        if ins:
            print(f'   the real trade against our recorded quote: 0c or less (nobody quoted better) {sum(1 for x in ins if x <= 0)} of {len(ins)}, about 1c or more (someone was already at our price) {sum(1 for x in ins if x >= 0.99)}; median {st.median(ins):+.1f}c')
        if F:
            print(f'   at the fill: model call median {st.median(f.get("call", 0) for f in F):+.2f}c, spread median {st.median(f.get("spread_c", 0) for f in F):.0f}c, rested {st.median(f.get("resting_ms", 0) for f in F) / 1000:.0f} s (median); by sport {dict(collections.Counter(f.get("sport") for f in F))}')
    last = [j for j in J if j.get('kind') == 'fill'][-6:]
    if last:
        print('newest fills:')
        for f in last:
            print(f'   {dt.datetime.fromtimestamp(f["t"] / 1000).strftime("%H:%M:%S")} {f.get("what"):<5} {f.get("side"):<4} {f.get("shares", 0):g} @ {f.get("price", 0) * 100:.0f}c  {(f.get("title") or "?")[:44]}  call {f.get("call", 0):+.2f}c, spread {f.get("spread_c", 0):.0f}c, trade vs our quote {f.get("trade_inside_our_recorded_quote_c")}')
    held = S[S.index('shares held:') + 1:S.index('orders that would be resting now:')] if 'shares held:' in S and 'orders that would be resting now:' in S else []
    held = [l for l in held if l.strip()]
    if held:
        import sys
        sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
        from chart import open_shares
        o = open_shares(p('status.txt'))
        print(f'shares held: cost ${o[0]:.2f}; at the middle of the book ${o[2] - o[0]:+.2f}, if dumped at the bid ${o[1] - o[0]:+.2f} (the wallet counts them at cost)' if o else 'shares held:')
        for l in held[:12]:
            print('  ' + l[:200])
    also(a, D)


def also(a, D):
    """The other bots on the same feed: their own lines, then all of them side by side from the youngest one's start."""
    if not a.also:
        return
    import sys
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
    import chart as CH
    bots = [(a.name, D)] + [(n, os.path.expanduser(f)) for n, f in (x.split('=', 1) for x in a.also)]
    now = time.time()
    for n, f in bots[1:]:
        print(f'--- {n}  ({f})')
        sp = os.path.join(f, 'status.txt')
        if not os.path.exists(sp):
            print('   NO STATUS FILE')
            continue
        S = open(sp, encoding='utf-8').read().splitlines()
        print(f'   {"same process as the first bot, running" if alive(os.path.join(f, "bot.pid")) else "NOT RUNNING"} | status written {now - os.path.getmtime(sp):.0f} s ago')
        try:
            cfg = json.load(open(os.path.join(f, 'config.json')))
            print(f'   config: order {cfg.get("base_shares", 10)} shares x {cfg.get("strong_mult", 2)} when strong; entries only above a call of {cfg.get("min_call_c", 0.0)}c; '
                  f'stop after a sweep {cfg.get("sweep_stop_c", 0)}c; mode {cfg.get("mode")}')
        except Exception:
            print('   config.json unreadable')
        for start in ('STEERED', 'wallet:', 'closed trades:', 'now:', 'variant rules:'):
            line = next((l for l in S if l.startswith(start)), None)
            if line:
                print('   ' + line[:300])
        stops = []
        jp = os.path.join(f, 'journal.jsonl')
        if os.path.exists(jp):
            for line in open(jp, encoding='utf-8', errors='replace'):
                try:
                    j = json.loads(line)
                except Exception:
                    continue
                if j.get('kind') == 'stop':
                    stops.append(j)
        done = [x for x in stops if x.get('done')]
        print(f'   stops: {len(done)} done, result ${sum(x.get("result") or 0 for x in done):+.2f}; not sent {len(stops) - len(done)} ({dict(collections.Counter(x.get("why") for x in stops if not x.get("done")))})')
        for x in done[-4:]:
            print(f'      {dt.datetime.fromtimestamp(x["t"] / 1000).strftime("%H:%M:%S")} {(x.get("title") or "?")[:36]:<36} {x.get("shares", 0):g} {x.get("held")} shares, printed {x.get("printed_c"):+.0f}c, out at book {x.get("book_price")}, result ${x.get("result", 0):+.2f}{" (thin book)" if x.get("thin") else ""}')
        o = CH.open_shares(sp)
        if o and o[0] > 0.005:
            print(f'   shares held: cost ${o[0]:.2f}; at the middle of the book ${o[2] - o[0]:+.2f}, if dumped at the bid ${o[1] - o[0]:+.2f}')
    # the bots started at different times: every group that has run together, newest first (each from its youngest start)
    starts = []
    for n, f in bots:
        try:
            starts.append(json.loads(open(os.path.join(f, 'journal.jsonl'), encoding='utf-8').readline())['t'])
        except Exception:
            starts.append(None)
    cuts = sorted({round(t / 60000) for t in starts if t is not None}, reverse=True)
    shown = set()
    for c in cuts:
        group = [b for b, t in zip(bots, starts) if t is not None and round(t / 60000) <= c]
        key = tuple(n for n, _ in group)
        if len(group) < 2 or key in shown or len(shown) >= 2:
            continue
        shown.add(key)
        since, R = CH.compare_numbers(group)
        if not R:
            continue
        print(f'SIDE BY SIDE since {dt.datetime.fromtimestamp(since / 1000).strftime("%d %b %H:%M")} (only trades entered from then on; the same decisions and the same trades for every bot):')
        for n, r in R:
            print(f'   {n:<22} ${r["profit"]:+7.2f} | {r["closed"]:>3} closed, {r["won"]:>3} won ({100 * r["won"] / max(r["closed"], 1):.0f}%) | {r["fills"]:>3} fills | {r["stops"]} stops' + (f' | open shares ${r["open"][2] - r["open"][0]:+.2f} at the middle' if r.get('open') and r['open'][0] > 0.005 else ''))


if __name__ == '__main__':
    main()
