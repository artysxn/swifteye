"""The fill model as plain arrays: load it and score one row without torch (the live bot runs it in every worker).

export_model.py writes <dir>/model.npz: the cut points of every input (the same 64 bins the training used), and five
boosted-tree models (seeds 0-4; depth 4): per tree and level the input each node looks at and its cut, and the value
of each leaf. A call = the mean over the five models of (base + the sum of the leaves the row lands in): the cents a
share the model expects a fill to keep after 5 minutes."""
import os

import numpy as np


class Model:
    def __init__(self, path):
        Z = np.load(path, allow_pickle=True)
        self.names = Z['names'].tolist()
        self.edges = [np.asarray(e, np.float64) for e in Z['edges']]
        self.feats, self.thrs, self.leaves, self.base = Z['feats'], Z['thrs'], Z['leaves'], Z['base']      # [seed][tree][level][node], ..., [seed][tree][leaf], [seed]
        self.ntrees = Z['ntrees']
        self.c0 = float(Z['c0'])
        self.meta = str(Z['meta'])
        self.nf = len(self.names)
        # 26 Nov 2026 night: the same call with array steps (the tree walks as index arithmetic, the leaves summed in the
        # same order with plain float adds), bit for bit equal to call_slow (tools/maker/model.py check, 40,000 rows)
        w = max(len(e) for e in self.edges)
        self.E = np.full((self.nf, max(w, 1)), np.inf)
        for j, e in enumerate(self.edges):
            self.E[j, :len(e)] = e
        self.sorted_ok = all(bool(np.all(np.diff(e) >= 0)) for e in self.edges) and not any(bool(np.isnan(e).any()) for e in self.edges)
        self.ar = [np.arange(int(self.ntrees[s])) for s in range(len(self.base))]

    def bins_fast(self, row):
        row = np.nan_to_num(np.asarray(row, np.float64))
        return (self.E <= row[:, None]).sum(axis=1)

    def call(self, row):
        if not self.sorted_ok:
            return self.call_slow(row)
        xb = self.bins_fast(row)
        tot = 0.0
        L = self.feats.shape[2]
        for s in range(len(self.base)):
            n = int(self.ntrees[s])
            ar = self.ar[s]
            node = np.zeros(n, np.int64)
            F, T = self.feats[s, :n], self.thrs[s, :n]
            for lv in range(L):
                node = node * 2 + (xb[F[ar, lv, node]] > T[ar, lv, node])
            f = float(self.base[s])
            for v in self.leaves[s, ar, node].tolist():
                f += v
            tot += f
        return tot / len(self.base)

    def bins(self, row):
        row = np.nan_to_num(np.asarray(row, np.float64))
        return np.array([np.searchsorted(self.edges[j], row[j], side='right') for j in range(self.nf)], np.int64)

    def call_slow(self, row):
        xb = self.bins(row)
        tot = 0.0
        for s in range(len(self.base)):
            f = float(self.base[s])
            for t in range(int(self.ntrees[s])):
                node = 0
                for lv in range(self.feats.shape[2]):
                    node = node * 2 + int(xb[self.feats[s, t, lv, node]] > self.thrs[s, t, lv, node])
                f += float(self.leaves[s, t, node])
            tot += f
        return tot / len(self.base)


def default_path(data_dir):
    return os.path.join(data_dir, 'model.npz')


if __name__ == '__main__':          # check: the fast call == the slow call, bit for bit, on rows from a real game grid
    import sys, time
    m = Model(sys.argv[1] if len(sys.argv) > 1 else os.path.expanduser('~/swifteye/maker_freal/model.npz'))
    rng = np.random.default_rng(5)
    bad = n = 0
    rows = []
    for k in range(40000):
        r = rng.normal(0, 3, m.nf) * rng.choice([0.01, 0.1, 1, 10, 100], m.nf)
        r[rng.random(m.nf) < 0.05] = np.nan
        j = rng.integers(m.nf)                 # values ON the cut points too
        if len(m.edges[j]):
            r[j] = m.edges[j][rng.integers(len(m.edges[j]))]
        rows.append(r)
    t0 = time.time(); a = [m.call_slow(r) for r in rows[:4000]]; t1 = time.time(); b = [m.call(r) for r in rows[:4000]]; t2 = time.time()
    a += [m.call_slow(r) for r in rows[4000:]]; b += [m.call(r) for r in rows[4000:]]
    bad = sum(x != y for x, y in zip(a, b))
    print(f'{len(rows)} rows: {bad} differ; slow {1000 * (t1 - t0) / 4000:.2f} ms a call, fast {1000 * (t2 - t1) / 4000:.2f} ms; sorted cut points {m.sorted_ok}')
