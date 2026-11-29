"""Lead-setting tests (night 26-27 Nov 2026): settings that change the DECISIONS themselves (how often a game is decided, ...)
apply to every bot of a replay, so each is its own single-bot batch (simq2.sh NAME {} CODE --base-set k=v); this compares
the base bot of each batch with the first one, game by game, over the same 4 chunks.

  python -I tools/maker/simlead.py L0 L1 L2 ...        (batch names under ~/swifteye/simbatch; the first is the reference)
"""
import collections
import os
import random
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import simbatch as SB  # noqa: E402

H = os.path.expanduser('~/swifteye')


def per_game(name, chunks):
    g, L, nf = collections.defaultdict(float), [], 0
    for i, (a, b) in enumerate(chunks):
        c, f = SB.closes(os.path.join(H, 'simbatch', name, f'chunk{i}', 'simvar', name, 'base', 'journal.jsonl'), a, b)
        nf += f
        for x in c:
            g[(i, x['g'])] += x['pnl']
            L.append(x)
    return g, L, nf


def main():
    names = sys.argv[1:]
    t0, t1 = SB.local_ms('2026-11-24 18:37'), SB.local_ms('2026-11-26 17:26')
    st = (t1 - t0) / 4
    chunks = [(int(t0 + i * st), int(t0 + (i + 1) * st)) for i in range(4)]
    ref, L0, _ = per_game(names[0], chunks)
    print(f'{"batch":12s} | {"$":>8s} | trades | won | entry fills | c a share | vs {names[0]} game by game (90% range) | not better')
    for n in names:
        g, L, nf = per_game(n, chunks)
        sh = sum(x['shares'] for x in L)
        tot = sum(x['pnl'] for x in L)
        line = f'{n:12s} | {tot:+8.2f} | {len(L):6d} | {sum(x["pnl"] > 0 for x in L) / max(len(L), 1):3.0%} | {nf:11d} | {100 * tot / max(sh, 1e-9):+9.2f}'
        if n != names[0]:
            ks = sorted(set(g) | set(ref))
            d = [g[k] - ref[k] for k in ks]
            rng = random.Random(11)
            xs = sorted(sum(rng.choice(d) for _ in d) for _ in range(3000))
            line += f' | {sum(d):+8.2f} [{xs[150]:+6.2f} .. {xs[2850]:+6.2f}] | {sum(x <= 0 for x in xs) / len(xs):4.0%}'
        print(line)


if __name__ == '__main__':
    main()
