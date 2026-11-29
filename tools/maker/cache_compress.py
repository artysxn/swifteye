"""Compress the replay caches in place (28 Nov 2026, owner: "Clean up or optimize the data we have"). Lossless: every file is
re-read after writing and must equal the original exactly (NaNs included), or the original is kept.

  research/simdata/feed_g<game>.npy   -> feed_g<game>.npz (np.savez_compressed, key 'a'; simbot reads both)
  research/simcache/*/g<game>.npz     -> the same file, compressed (np.load reads both forms)

Refuses to run while a replay (simbatch.py) is running, since those read the caches.
  python -I tools/maker/cache_compress.py"""
import glob
import os
import subprocess
import sys

import numpy as np

H = os.path.expanduser('~/swifteye/research')


def same(a, b):
    if a.dtype != b.dtype or a.shape != b.shape:
        return False
    return np.array_equal(a, b, equal_nan=a.dtype.kind == 'f')


def main():
    if subprocess.run(['pgrep', '-f', '[s]imbatch.py'], capture_output=True).stdout.strip():
        raise SystemExit('a replay is running: it reads these caches; run this after it ends')
    before = after = n = bad = 0
    for p in sorted(glob.glob(os.path.join(H, 'simdata', 'feed_g*.npy'))):
        q = p[:-1] + 'z'
        A = np.load(p)
        tmp = q + '.tmp.npz'
        np.savez_compressed(tmp, a=A)
        if same(A, np.load(tmp)['a']):
            before += os.path.getsize(p)
            os.replace(tmp, q)
            after += os.path.getsize(q)
            os.remove(p)
            n += 1
        else:
            os.remove(tmp)
            bad += 1
    print(f'feed: {n} games, {before / 2**30:.2f} GB -> {after / 2**30:.2f} GB, {bad} kept as they were', flush=True)
    before = after = n = bad = 0
    for p in sorted(glob.glob(os.path.join(H, 'simcache', '*', 'g*.npz'))):
        with np.load(p, allow_pickle=False) as z:
            if z.zip.infolist() and z.zip.infolist()[0].compress_type != 0:
                continue                                     # already compressed
            D = {k: z[k] for k in z.files}
        tmp = p + '.tmp.npz'
        np.savez_compressed(tmp, **D)
        with np.load(tmp, allow_pickle=False) as z2:
            ok = set(z2.files) == set(D) and all(same(D[k], z2[k]) for k in D)
        if ok:
            before += os.path.getsize(p)
            os.replace(tmp, p)
            after += os.path.getsize(p)
            n += 1
        else:
            os.remove(tmp)
            bad += 1
    print(f'decisions: {n} games, {before / 2**30:.2f} GB -> {after / 2**30:.2f} GB, {bad} kept as they were', flush=True)


if __name__ == '__main__':
    sys.exit(main())
