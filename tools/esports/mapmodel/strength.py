"""Relative strength of CS2 teams on each map, fitted from rounds, sides and pistols (29 Nov 2026).

For a fit at time T only maps played before T count, each weighted by exp(-age / tau) (recency). Per team:
  theta          overall strength (log-odds of winning a round against an average team), pulled towards its VRS:
                 prior mean = b * (Valve points - 300) / 400  (unranked = 0), so the VRS of the team AND of every opponent it
                 met enters the fit (beating a strong team moves you more, because the opponent's theta is high)
  delta[map]     how much better or worse the team is on that map than overall (own form on the map; shrunk to 0)
  c              CT tilt: CT strength = theta + delta + c, T strength = theta + delta - c (round win rates per side)
  pi             pistol skill
Global: mu[map] CT advantage of the map, nu[map] CT pistol advantage, rho = how much winning the pistol lifts the rest
of that half, kappa = how much general strength carries into pistol rounds, b = weight of the VRS rank.

Data used: every half (rounds won on each side, pistol rounds taken out), every pistol round, and the round total of maps
without halves. Map-win probability = exact MR12 race (pistol, 11 rounds per half at the side's rate, 12-12 -> MR3
overtime), from a known starting side, or averaged over both sides when the side is decided by a knife round (deciders,
Bo1s).

    python strength.py tune             grid of hyper-parameters, judged only on maps before 16 Nov
    python strength.py run [tau ...]    walk-forward predictions for every map -> cache/strength_preds.json
"""
import bisect
import calendar
import json
import math
import os
import sys
import time

import numpy as np
from scipy.optimize import minimize
from scipy.special import expit
from scipy.stats import binom

HERE = os.path.dirname(os.path.abspath(__file__))
CACHE = os.path.join(HERE, 'cache')
DAY = 86400
TEST_FROM = '2026-11-16'
UNRANKED = 450.0


def epoch(day):
    return calendar.timegm(time.strptime(day, '%Y-%m-%d'))


class Data:
    def __init__(self):
        self.M = json.load(open(os.path.join(CACHE, 'maps.json')))
        M = self.M
        self.teams = sorted({r['a'] for r in M} | {r['b'] for r in M})
        self.tix = {t: i for i, t in enumerate(self.teams)}
        self.maps = sorted({r['map'] for r in M})
        self.mix = {m: i for i, m in enumerate(self.maps)}
        self.K, self.NM = len(self.teams), len(self.maps)
        H = {k: [] for k in ('ia', 'ib', 'm', 's', 'pk', 'n', 'r', 't')}
        P = {k: [] for k in ('ia', 'ib', 'm', 's', 'y', 't')}
        R = {k: [] for k in ('ia', 'ib', 'm', 'n', 'r', 't')}
        for r in M:
            ia, ib, m, t = self.tix[r['a']], self.tix[r['b']], self.mix[r['map']], r['t']
            if r['halves']:
                pist = {p[0]: p for p in r['pistols']}
                for k, (side, ra_, rb_, ot) in enumerate(r['halves']):
                    s = 1 if side == 'CT' else -1
                    n, won, pk = ra_ + rb_, ra_, 0
                    if not ot and k in (0, 1):
                        p = pist.get(1 if k == 0 else 13)
                        if p is not None and p[1] == side and n >= 1 and 0 <= won - p[2] <= n - 1:
                            pk = 1 if p[2] else -1
                            n, won = n - 1, won - p[2]
                            for key, v in (('ia', ia), ('ib', ib), ('m', m), ('s', s), ('y', p[2]), ('t', t)):
                                P[key].append(v)
                    if n > 0:
                        for key, v in (('ia', ia), ('ib', ib), ('m', m), ('s', s), ('pk', pk), ('n', n), ('r', won), ('t', t)):
                            H[key].append(v)
            elif r['sa'] + r['sb'] > 0:
                for key, v in (('ia', ia), ('ib', ib), ('m', m), ('n', r['sa'] + r['sb']), ('r', r['sa']), ('t', t)):
                    R[key].append(v)
        self.H = {k: np.array(v, dtype=float if k in ('s', 'pk', 'n', 'r', 'y') else np.int64) for k, v in H.items()}
        self.P = {k: np.array(v, dtype=float if k in ('s', 'y') else np.int64) for k, v in P.items()}
        self.R = {k: np.array(v, dtype=float if k in ('n', 'r') else np.int64) for k, v in R.items()}
        # Valve points history per team: (t, points or None = not ranked)
        self.rank_hist = {}
        for r in M:
            for tm, pt in ((r['a'], r['pa']), (r['b'], r['pb'])):
                self.rank_hist.setdefault(self.tix[tm], []).append((r['t'], pt))
        K, NM = self.K, self.NM
        self.o_de, self.o_c = K, K + K * NM
        self.o_pi = self.o_c + K
        self.o_mu = self.o_pi + K
        self.o_nu = self.o_mu + NM
        self.o_rho, self.o_kap, self.o_b = self.o_nu + NM, self.o_nu + NM + 1, self.o_nu + NM + 2
        self.size = self.o_b + 1

    def vrs_score(self, T):
        """(Valve points - 300) / 400 in the newest Valve list published before T (0 = not in it / unranked).
        A team missing from the newest list but tied in the one before keeps that one's points (name ties can miss)."""
        if not hasattr(self, '_vp'):
            f = os.path.join(CACHE, 'vrs_points.json')
            j = json.load(open(f)) if os.path.exists(f) else {'snapshots': [], 'points': {}}
            self._vp = ([epoch(s) for s in j['snapshots']], j['snapshots'], j['points'])
        st, names, pts = self._vp
        k = bisect.bisect_left(st, T) - 1          # lists dated before T's day
        sv = np.zeros(self.K)
        for i, tid in enumerate(self.teams):
            p = pts.get(str(tid), {})
            last = None
            for j in (k, k - 1):
                if j >= 0 and names[j] in p:
                    last = p[names[j]]
                    break
            sv[i] = max(0.0, (last - 300) / 400) if last else 0.0
        return sv


def unpack(D, x):
    K, NM = D.K, D.NM
    return (x[:K], x[D.o_de:D.o_c].reshape(K, NM), x[D.o_c:D.o_pi], x[D.o_pi:D.o_mu], x[D.o_mu:D.o_nu],
            x[D.o_nu:D.o_rho], x[D.o_rho], x[D.o_kap], x[D.o_b])


def fit(D, T, hp, x0=None):
    """Fit on everything played before T. hp: tau (days), s_th, s_de, s_c, s_pi, lam (weight of a round vs a pistol)."""
    K, NM = D.K, D.NM
    tau, lam = hp['tau'] * DAY, hp['lam']
    sel = []
    for src in (D.H, D.P, D.R):
        k = src['t'] < T
        sel.append(({key: v[k] for key, v in src.items()}, np.exp(-(T - src['t'][k]) / tau)))
    (H, wh), (P, wp), (R, wr) = sel
    sv = D.vrs_score(T)
    i_th, i_de, i_c, i_pi = 1 / hp['s_th'] ** 2, 1 / hp['s_de'] ** 2, 1 / hp['s_c'] ** 2, 1 / hp['s_pi'] ** 2
    hde_a, hde_b = H['ia'] * NM + H['m'], H['ib'] * NM + H['m']
    pde_a, pde_b = P['ia'] * NM + P['m'], P['ib'] * NM + P['m']
    rde_a, rde_b = R['ia'] * NM + R['m'], R['ib'] * NM + R['m']

    def f(x):
        th, de, c, pi, mu, nu, rho, kap, b = unpack(D, x)
        def_ = de.ravel()
        g = np.zeros_like(x)
        # halves (non-pistol rounds)
        base = th[H['ia']] - th[H['ib']] + def_[hde_a] - def_[hde_b]
        side = mu[H['m']] + c[H['ia']] + c[H['ib']]
        eta = base + H['s'] * side + rho * H['pk']
        ll = lam * np.sum(wh * (H['r'] * eta - H['n'] * np.logaddexp(0, eta)))
        ge = lam * wh * (H['r'] - H['n'] * expit(eta))
        g[:K] += np.bincount(H['ia'], ge, K) - np.bincount(H['ib'], ge, K)
        g[D.o_de:D.o_c] += np.bincount(hde_a, ge, K * NM) - np.bincount(hde_b, ge, K * NM)
        gs = ge * H['s']
        g[D.o_c:D.o_pi] += np.bincount(H['ia'], gs, K) + np.bincount(H['ib'], gs, K)
        g[D.o_mu:D.o_nu] += np.bincount(H['m'], gs, NM)
        g[D.o_rho] += np.sum(ge * H['pk'])
        # pistols
        basep = th[P['ia']] - th[P['ib']] + def_[pde_a] - def_[pde_b]
        etap = kap * basep + pi[P['ia']] - pi[P['ib']] + P['s'] * nu[P['m']]
        ll += np.sum(wp * (P['y'] * etap - np.logaddexp(0, etap)))
        gp = wp * (P['y'] - expit(etap))
        g[:K] += kap * (np.bincount(P['ia'], gp, K) - np.bincount(P['ib'], gp, K))
        g[D.o_de:D.o_c] += kap * (np.bincount(pde_a, gp, K * NM) - np.bincount(pde_b, gp, K * NM))
        g[D.o_pi:D.o_mu] += np.bincount(P['ia'], gp, K) - np.bincount(P['ib'], gp, K)
        g[D.o_nu:D.o_rho] += np.bincount(P['m'], gp * P['s'], NM)
        g[D.o_kap] += np.sum(gp * basep)
        # maps without halves: round total
        etar = th[R['ia']] - th[R['ib']] + def_[rde_a] - def_[rde_b]
        ll += lam * np.sum(wr * (R['r'] * etar - R['n'] * np.logaddexp(0, etar)))
        gr = lam * wr * (R['r'] - R['n'] * expit(etar))
        g[:K] += np.bincount(R['ia'], gr, K) - np.bincount(R['ib'], gr, K)
        g[D.o_de:D.o_c] += np.bincount(rde_a, gr, K * NM) - np.bincount(rde_b, gr, K * NM)
        # priors
        dth = th - b * sv
        pen = 0.5 * (i_th * dth @ dth + i_de * def_ @ def_ + i_c * c @ c + i_pi * pi @ pi
                     + mu @ mu + nu @ nu + rho * rho + (kap - 0.5) ** 2 + b * b * 0.01)
        g[:K] -= i_th * dth
        g[D.o_b] += i_th * dth @ sv - 0.01 * b
        g[D.o_de:D.o_c] -= i_de * def_
        g[D.o_c:D.o_pi] -= i_c * c
        g[D.o_pi:D.o_mu] -= i_pi * pi
        g[D.o_mu:D.o_nu] -= mu
        g[D.o_nu:D.o_rho] -= nu
        g[D.o_rho] -= rho
        g[D.o_kap] -= kap - 0.5
        return -(ll - pen), -g

    if x0 is None:
        x0 = np.zeros(D.size)
        x0[D.o_b] = 0.05
        x0[D.o_kap] = 0.5
    if hp.get('return_f'):
        return f
    res = minimize(f, x0, jac=True, method='L-BFGS-B', options={'maxiter': 600, 'gtol': 1e-6})
    return res.x


def tail_ge(k, n, p):
    """P(Binomial(n, p) >= k), vectorised; k may be <= 0 or > n."""
    return np.where(k <= 0, 1.0, np.where(k > n, 0.0, binom.sf(k - 1, n, p)))


def map_prob(D, x, ia, ib, m, start, rho_on=True):
    """P(team a wins the map). start: +1 a starts CT, -1 a starts T, 0 unknown (average of both)."""
    th, de, c, pi, mu, nu, rho, kap, b = unpack(D, x)
    base = th[ia] - th[ib] + de[ia, m] - de[ib, m]
    return race_prob(base, mu[m] + c[ia] + c[ib], kap * base + pi[ia] - pi[ib], nu[m], rho if rho_on else 0.0, start)


def race_prob(base, sd, pist, nu_m, rho, start):
    """Exact MR12 race. base: a's round logit before sides; sd: CT side term (a CT -> +sd); pist: a's pistol logit
    before sides; nu_m: CT pistol term; rho: pistol winner's lift for the rest of the half."""
    base, sd, pist, nu_m = (np.atleast_1d(np.asarray(v, dtype=float)) for v in (base, sd, pist, nu_m))
    n = len(base)
    out = np.zeros(n)
    starts = np.broadcast_to(np.asarray(start, dtype=float), (n,))
    for s1 in (1.0, -1.0):
        e1, e2 = base + s1 * sd, base - s1 * sd                    # a's round logit in half 1 / half 2
        q1, q2 = expit(pist + s1 * nu_m), expit(pist - s1 * nu_m)
        pr = np.zeros(n)
        # overtime: 3 rounds on the second-half side, then 3 on the first-half side; 3-3 replays
        o2, o1 = expit(e2), expit(e1)
        y = [sum(binom.pmf(j, 3, o2) * binom.pmf(k - j, 3, o1) for j in range(max(0, k - 3), min(3, k) + 1))
             for k in range(7)]
        wot, lot = y[4] + y[5] + y[6], y[0] + y[1] + y[2]
        pot = wot / np.maximum(wot + lot, 1e-12)
        # first half: X1 = pistol + Binomial(11, p+-)
        for x1 in range(13):
            px = q1 * (binom.pmf(x1 - 1, 11, expit(e1 + rho)) if x1 >= 1 else 0.0) \
                + (1 - q1) * (binom.pmf(x1, 11, expit(e1 - rho)) if x1 <= 11 else 0.0)
            for won_p in (1, 0):
                pp = q2 if won_p else 1 - q2
                xa, xb = x1 + won_p, 12 - x1 + (1 - won_p)
                need_a, need_b = 13 - xa, 13 - xb
                p2 = expit(e2 + (rho if won_p else -rho))
                N = need_a + need_b - 2
                if need_a <= 0:
                    win, tie = np.ones(n), np.zeros(n)
                elif need_b <= 0:
                    win, tie = np.zeros(n), np.zeros(n)
                else:
                    win = tail_ge(need_a, N, p2)
                    tie = binom.pmf(need_a - 1, N, p2)
                pr = pr + px * pp * (win + tie * pot)
        w = np.where(starts == 0, 0.5, np.where(starts == s1, 1.0, 0.0))
        out = out + w * pr
    return out


def rounds_dist(base, sd, pist, nu_m, rho, start):
    """Distribution of a map's total rounds: columns 0..11 = regulation totals 13..24, column 12 = overtime (28+).
    Same race as race_prob; start +1 / -1 / 0 as there."""
    from math import comb
    base, sd, pist, nu_m = (np.atleast_1d(np.asarray(v, dtype=float)) for v in (base, sd, pist, nu_m))
    n = len(base)
    out = np.zeros((n, 13))
    starts = np.broadcast_to(np.asarray(start, dtype=float), (n,))
    for s1 in (1.0, -1.0):
        e1, e2 = base + s1 * sd, base - s1 * sd
        q1, q2 = expit(pist + s1 * nu_m), expit(pist - s1 * nu_m)
        d = np.zeros((n, 13))
        for x1 in range(13):
            px = q1 * (binom.pmf(x1 - 1, 11, expit(e1 + rho)) if x1 >= 1 else 0.0) \
                + (1 - q1) * (binom.pmf(x1, 11, expit(e1 - rho)) if x1 <= 11 else 0.0)
            for won_p in (1, 0):
                pp = q2 if won_p else 1 - q2
                xa, xb = x1 + won_p, 12 - x1 + (1 - won_p)
                na, nb = 13 - xa, 13 - xb
                p2 = expit(e2 + (rho if won_p else -rho))
                w = px * pp
                if na <= 0 or nb <= 0:
                    d[:, 0] += w                                   # 13 rounds
                    continue
                for j in range(nb - 1):                            # a wins in regulation: b took j more rounds
                    d[:, na + j] += w * comb(na - 1 + j, j) * p2 ** na * (1 - p2) ** j
                for i in range(na - 1):                            # b wins in regulation
                    d[:, nb + i] += w * comb(nb - 1 + i, i) * (1 - p2) ** nb * p2 ** i
                d[:, 12] += w * comb(na + nb - 2, na - 1) * p2 ** (na - 1) * (1 - p2) ** (nb - 1)
        wt = np.where(starts == 0, 0.5, np.where(starts == s1, 1.0, 0.0))
        out += wt[:, None] * d
    return out


def preds_for(D, x, rows):
    ia = np.array([D.tix[r['a']] for r in rows])
    ib = np.array([D.tix[r['b']] for r in rows])
    m = np.array([D.mix[r['map']] for r in rows])
    known = np.array([(1 if r['start'] == 'CT' else -1) if (r['start'] and r['picker']) else 0 for r in rows])
    p_side = map_prob(D, x, ia, ib, m, known)
    th, de, c, pi, mu, nu, rho, kap, b = unpack(D, x)
    return p_side, {'d_th': th[ia] - th[ib], 'd_de': de[ia, m] - de[ib, m], 'side': mu[m] + c[ia] + c[ib],
                    'd_pi': pi[ia] - pi[ib], 'th_a': th[ia], 'th_b': th[ib]}


def walk(D, hp, t_from, t_to, step_days=1, x0=None, log=False):
    """Refit every step_days at day boundaries; predict the maps of the following step. Returns {gid: (p, comps)}."""
    out = {}
    T = t_from
    x = x0
    while T < t_to:
        T2 = min(T + step_days * DAY, t_to)
        rows = [r for r in D.M if T <= r['t'] < T2]
        x = fit(D, T, hp, x)
        if rows:
            p, comps = preds_for(D, x, rows)
            for i, r in enumerate(rows):
                out[r['gid']] = (float(p[i]), {k: float(v[i]) for k, v in comps.items()})
        if log:
            th, de, c, pi, mu, nu, rho, kap, b = unpack(D, x)
            print(f'  fit {time.strftime("%Y-%m-%d", time.gmtime(T))}: b {b:.3f} rho {rho:.3f} kap {kap:.3f} '
                  f'mu {np.round(mu, 2).tolist()} maps {len(rows)}', flush=True)
        T = T2
    return out, x


def logloss(rows, P):
    ys = np.array([r['win'] for r in rows if r['gid'] in P], dtype=float)
    ps = np.clip(np.array([P[r['gid']][0] for r in rows if r['gid'] in P]), 1e-6, 1 - 1e-6)
    return float(-np.mean(ys * np.log(ps) + (1 - ys) * np.log(1 - ps))), float(np.mean((ps > 0.5) == (ys == 1))), \
        float(np.mean((ps - ys) ** 2)), len(ys)


BASE_HP = {'tau': 45, 's_th': 0.25, 's_de': 0.10, 's_c': 0.05, 's_pi': 0.15, 'lam': 0.5}


def calibrated(rows, P):
    """Log loss after the best single scale a on logit(p) (how good the ORDER and spread are, before calibration)."""
    from scipy.optimize import minimize_scalar
    from scipy.special import logit as lg
    ys = np.array([r['win'] for r in rows if r['gid'] in P], dtype=float)
    z = lg(np.clip(np.array([P[r['gid']][0] for r in rows if r['gid'] in P]), 1e-6, 1 - 1e-6))
    f = lambda a: -np.mean(ys * np.log(expit(a * z) + 1e-12) + (1 - ys) * np.log(1 - expit(a * z) + 1e-12))
    r = minimize_scalar(f, bounds=(0.01, 3), method='bounded')
    return float(r.fun), float(r.x)


def tune(grid=None):
    D = Data()
    t0 = epoch('2026-09-26')
    t1 = epoch(TEST_FROM)
    rows = [r for r in D.M if t0 <= r['t'] < t1]
    if grid is None:
        grid = []
        for s_th in (0.03, 0.08, 0.2):
            for s_de in (0.01, 0.04):
                for lam in (0.1, 0.5):
                    for tau in (30, 90):
                        grid.append(dict(BASE_HP, tau=tau, s_th=s_th, s_de=s_de, lam=lam))
    res = []
    for hp in grid:
        a = time.time()
        P, _ = walk(D, hp, t0, t1, step_days=4)
        ll, acc, br, n = logloss(rows, P)
        cl, slope = calibrated(rows, P)
        res.append((cl, hp))
        print(f'{json.dumps(hp)}  acc {acc:.3f} logloss {ll:.4f} calibrated {cl:.4f} (scale {slope:.2f}) n {n}  '
              f'({time.time() - a:.0f} s)', flush=True)
    res.sort(key=lambda z: z[0])
    print('best', res[0])
    return res


if __name__ == '__main__':
    if sys.argv[1:2] == ['tune']:
        tune()
