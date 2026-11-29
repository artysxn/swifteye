"""What each factor of the strength score is worth on the test days (29 Nov 2026).

    python ablate.py      -> cache/ablate.json + table

Each variant switches one part off (its prior made ~0), refits the walk-forward score every day from 15 Jun, retrains the
second layer on 1 Jul - 15 Nov and scores 16-29 Nov, exactly like model.py.
"""
import json
import os
import sys
import time

import numpy as np
from scipy.special import expit

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import strength as S  # noqa: E402
import model as MD  # noqa: E402

OFF = 1e-3
VARIANTS = {
    'full score': {},
    'no map form (delta)': {'s_de': OFF},
    'no team side split (CT/T)': {'s_c': OFF},
    'no team pistol skill': {'s_pi': OFF},
    'overall strength only': {'s_de': OFF, 's_c': OFF, 's_pi': OFF},
    'VRS points only': {'s_th': OFF, 's_de': OFF, 's_c': OFF, 's_pi': OFF},
}


def walk(D, hp):
    out = {}
    T, x = S.epoch(MD.WALK_FROM), None
    t1 = S.epoch('2026-11-30')
    while T < t1:
        rows = [r for r in D.M if T <= r['t'] < T + S.DAY]
        x = S.fit(D, T, hp, x)
        if rows:
            p, _ = S.preds_for(D, x, rows)
            for i, r in enumerate(rows):
                out[str(r['gid'])] = {'walk': float(p[i])}
        T += S.DAY
    return out


def main():
    D = S.Data()
    res = {}
    for name, ch in VARIANTS.items():
        a = time.time()
        SP = walk(D, dict(MD.HP, **ch))
        rows = MD.features(D, SP)
        train = [(r, f) for r, f in rows if MD.TRAIN_FROM <= r['day'] < S.TEST_FROM]
        test = [(r, f) for r, f in rows if r['day'] >= S.TEST_FROM]
        out = {}
        for lab, feats in (('score only', ['z_str']), ('full model', MD.FEATS)):
            X, y = MD.design(train, 'walk', feats)
            w = MD.fit_lr(X, y)
            Xt, yt = MD.design(test, 'walk', feats)
            out[lab] = MD.score(expit(Xt @ w), yt)
            Xtr = MD.score(expit(X @ w), y)
            out[lab + ' (train)'] = Xtr
        res[name] = out
        print(f'{name:28s} test: score only ll {out["score only"]["logloss"]:.4f} acc {out["score only"]["acc"]:.3f} | '
              f'full model ll {out["full model"]["logloss"]:.4f} acc {out["full model"]["acc"]:.3f} | '
              f'train full ll {out["full model (train)"]["logloss"]:.4f}  ({time.time() - a:.0f} s)', flush=True)
    json.dump(res, open(os.path.join(S.CACHE, 'ablate.json'), 'w'), indent=1)


if __name__ == '__main__':
    main()
