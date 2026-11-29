"""THE replay and THE backtest: the live bots' own code run in simulated time over the recording (26 Nov 2026, owner:
"paper, real, backtest, and replay all have to match one another ... They have to be identical").

duo.Lead, duo.Variant and paperbot.Bot run UNCHANGED - the same decisions (paperbot.decide, the same model, the same six
worker processes), the same rules, the same order book-keeping, the same paper fill code (on_trade) - except the six
places where they touch the outside world, which read the recording instead:
  the clock            Bot.now() is the simulated time; the loop advances it by the config's loop_s a pass
  the Polymarket book  poll_quotes() hands out pm_quotes rows up to the simulated time, in time order; discover() starts a
                       game's book from its newest quote up to that time (live: the newest of all, which is the same thing)
  the decisions        asked for at T as live does (one game a worker, games with shares or orders first); applied at
                       T + --latency-ms (default 300: the live decision + hand-off, median)
  the trade stream     the recorded trades: <out>/trades.jsonl of a live run if given (--trades, exact), else Polymarket's
                       public trades (research/<sig>/pm_trades.npz) stamped 1 s earlier (calibrated on real's own orders)
  the token lookup     the bots' tokens.json (never the web)
  the results          the book as live, else the recording's result once the game's book is silent 30 min
No order goes anywhere: every bot is paper here. Each bot writes its journal, orders and state into <out>/<folder>.
  python -I tools/maker/simbot.py --signals ~/swifteye/research/live26 --out ~/swifteye/sim/26nov \
      --from "2026-11-26 05:54" --to "2026-11-26 17:26" --lead maker_freal --also maker_f5 maker_c ...
Config changes during the run (live restarts with new settings) are given as --at "HH:MM:SS folder key=value ...".
"""
import argparse
import collections
import datetime as dt
import json
import os
import shutil
import sqlite3
import sys
import time

import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import duo  # noqa: E402
import paperbot as PB  # noqa: E402

H = os.path.expanduser('~/swifteye')
SIM = {'t': 0, 'log': None}
PUBLIC_TRADE_SHIFT_MS = -1000
local_ms = lambda s: int(dt.datetime.strptime(s, '%Y-%m-%d %H:%M:%S' if s.count(':') == 2 else '%Y-%m-%d %H:%M').timestamp() * 1000)


FEED_DIR = os.path.join(H, 'research', 'simdata')
FINAL_MS = 6 * 3600_000


CLEAN_BOOK = os.environ.get('SIMBOT_CLEAN_BOOK') == '1'


def _pmsel(db, names):
    """28 Nov 2026 (the clean book): SQL for these pm_quotes columns, the book without our own real orders where the collector
    recorded one (own = 1) when SIMBOT_CLEAN_BOOK=1, else raw."""
    have = {r[1] for r in db.execute('PRAGMA table_info(pm_quotes)')} if CLEAN_BOOK else set()
    fb = {'bid': 'bid - 0.01', 'ask': 'ask + 0.01'}      # our order alone on a side: the book without us was a cent behind (as paperbot.pm_cols)
    return ', '.join(f'CASE WHEN own = 1 THEN COALESCE(x_{n}, {fb.get(n, n)}) ELSE {n} END' if ('own' in have and n in ('bid', 'ask', 'bid_size', 'ask_size', 'bid_depth', 'ask_depth')) else n for n in names)


def _feed_rows(db, g, t1):
    """28 Nov 2026 (owner: "Optimize that"): a game's home/away book rows as the Feed wants them, (ts, home?, bid, ask, bid size,
    ask size) in (ts, id) order up to t1. A game whose last recorded row is over 6 h old is final: its rows are read from the
    database once, kept in research/simdata/feed_g<game>.npy and cut at t1 from there (the same rows in the same order).
    SIMBOT_FEEDCACHE=off reads the database every time, as before."""
    nan = lambda v: np.nan if v is None else v
    conv = lambda r: np.array([(x[0], x[1], nan(x[2]), nan(x[3]), nan(x[4]), nan(x[5])) for x in r], float).reshape(-1, 6)
    on = os.environ.get('SIMBOT_FEEDCACHE', 'on') != 'off'
    p = os.path.join(FEED_DIR, f'feed_{"x" if CLEAN_BOOK else ""}g{g}.npz')      # 28 Nov: compressed (7x smaller, exact); the older .npy still read; x = the clean book
    for q in (p, p[:-1] + 'y'):
        if on and os.path.exists(q):
            try:
                A = np.load(q)
                A = A['a'] if q.endswith('.npz') else A
                return A[A[:, 0] <= t1]
            except Exception:
                pass
    if on:
        mx = db.execute('SELECT MAX(ts_ms) FROM pm_quotes WHERE match_id = ?', (g,)).fetchone()[0]
        if mx is not None and mx < time.time() * 1000 - FINAL_MS:
            A = conv(db.execute("SELECT ts_ms, outcome = 'home', " + _pmsel(db, ('bid', 'ask', 'bid_size', 'ask_size')) + " FROM pm_quotes WHERE match_id = ? ORDER BY ts_ms, id", (g,)).fetchall())
            os.makedirs(FEED_DIR, exist_ok=True)
            tmp = p + f'.{os.getpid()}.tmp.npz'
            np.savez_compressed(tmp, a=A)
            os.replace(tmp, p)
            return A[A[:, 0] <= t1]
    return conv(db.execute("SELECT ts_ms, outcome = 'home', " + _pmsel(db, ('bid', 'ask', 'bid_size', 'ask_size')) + " FROM pm_quotes WHERE match_id = ? AND ts_ms <= ? ORDER BY ts_ms, id", (g, t1)).fetchall())


def _live_decisions(path, t0, t1):
    """The recorded live decisions with t0 <= at <= t1, sorted by (at, T), as dicts {g, T, at, ok} (28 Nov 2026: parsed once into
    <path>.npz and from then on only the lines added since; the file grows while the live bot runs). The same list as parsing the
    whole file each time."""
    cp, size = path + '.parsed.npz', os.path.getsize(path)
    G = T = AT = OK = np.zeros(0, np.int64)
    done = 0
    if os.path.exists(cp):
        try:
            z = np.load(cp)
            G, T, AT, OK, done = z['g'], z['T'], z['at'], z['ok'], int(z['bytes'])
            if done > size:
                G = T = AT = OK = np.zeros(0, np.int64)
                done = 0
        except Exception:
            G = T = AT = OK = np.zeros(0, np.int64)
            done = 0
    if done < size:
        rows = []
        with open(path, 'rb') as fh:
            fh.seek(done)
            data = fh.read()
        end = data.rfind(b'\n') + 1                       # only whole lines: the bot may be writing the last one
        for l in data[:end].decode('utf-8').splitlines():
            if l.strip():
                d = json.loads(l)
                rows.append((d['g'], d['T'], d['at'], 1 if d.get('ok') else 0))
        if rows:
            A = np.array(rows, np.int64)
            G, T, AT, OK = np.concatenate([G, A[:, 0]]), np.concatenate([T, A[:, 1]]), np.concatenate([AT, A[:, 2]]), np.concatenate([OK, A[:, 3]])
        done += end
        try:
            tmp = cp + f'.{os.getpid()}.tmp.npz'
            np.savez(tmp, g=G, T=T, at=AT, ok=OK, bytes=np.array(done))
            os.replace(tmp, cp)
        except Exception:
            pass
    m = (AT >= t0) & (AT <= t1)
    idx = np.nonzero(m)[0]
    idx = idx[np.lexsort((T[idx], AT[idx]))]                # sorted by (at, T); ties keep the file order, as sorted() did
    return [{'g': int(G[i]), 'T': int(T[i]), 'at': int(AT[i]), 'ok': bool(OK[i])} for i in idx]


FEED_LAG_MS = float(os.environ.get('SIMBOT_FEED_LAG_MS', 0))     # 29 Nov 2026 (replay accuracy test): book rows reach the bot this much later


class Feed:
    """The Polymarket book rows of the simulated games, in time order, handed out up to the simulated time."""

    def __init__(self, db, games, t1):
        parts = []
        for g in games:
            a = _feed_rows(db, g, t1)
            if a is not None and len(a):
                parts.append(np.column_stack([a, np.full(len(a), g)]))
        A = np.concatenate(parts) if parts else np.zeros((0, 7))
        A = A[np.argsort(A[:, 0], kind='stable')]
        self.ts, self.home, self.bid, self.ask, self.bsz, self.asz, self.g = A[:, 0].astype(np.int64), A[:, 1] > 0.5, A[:, 2], A[:, 3], A[:, 4], A[:, 5], A[:, 6].astype(np.int64)
        self.i, self.n = 0, len(A)
        self.last = {}                                     # game -> [home ts, bid, ask, newest ts of any row]

    def advance(self, bot, now):
        i, n = self.i, self.n
        tob = bot.tob
        lag = FEED_LAG_MS                                  # 29 Nov 2026: the live bot sees a book row only once it is in the database
        while i < n and self.ts[i] + lag <= now:
            g, ts = int(self.g[i]), int(self.ts[i])
            L = self.last.setdefault(g, [0, None, None, 0])
            L[3] = max(L[3], ts)
            t = tob.get(g)
            if t is not None:
                t['any'] = max(t['any'], ts)
            if self.home[i]:
                bid = None if np.isnan(self.bid[i]) else float(self.bid[i])
                ask = None if np.isnan(self.ask[i]) else float(self.ask[i])
                L[0], L[1], L[2] = ts, bid, ask
                if t is not None:
                    t['bid'], t['ask'], t['ts'] = bid, ask, ts
                    t['bsz'] = None if np.isnan(self.bsz[i]) else float(self.bsz[i])
                    t['asz'] = None if np.isnan(self.asz[i]) else float(self.asz[i])
                    t['h'].append((ts, bid, ask))
                    t.setdefault('hz', collections.deque(maxlen=400)).append((ts, bid, t['bsz'], ask, t['asz']))   # 28 Nov 2026: sizes too (queue_behind)
            i += 1
        self.i = i


CLEAN = None
# 28 Nov 2026 (owner: "Optimize that"): a decision at (game, T) depends only on the recorded data up to T, the model and the clean
# book switch, never on the rules, so it is computed once and kept on disk (research/simcache/<model+switch>/g<game>.npz); every
# later replay of the same hours (another rule, another variant) reads it back bit for bit. SIMBOT_DCACHE=off turns it off.
DC_OK = ('grid_s', 'books', 'bid', 'ask', 'qb', 'qa', 'spread_c', 'mid', 'inplay', 'fam30', 'lead', 'age_s', 'live_min', 'call_buy', 'call_sell')
DC_INT = {'grid_s', 'books'}


class DecisionCache:
    def __init__(self, model_path):
        import hashlib
        self.on = os.environ.get('SIMBOT_DCACHE', 'on') != 'off'
        tag = hashlib.md5(open(model_path, 'rb').read()).hexdigest()[:12] + ('_xbook' if CLEAN_BOOK else '') + ('_clean_' + hashlib.md5(open(os.environ['MAKER_CLEAN_ORDERS'], 'rb').read()).hexdigest()[:8] if os.environ.get('MAKER_CLEAN_ORDERS') else '_raw') + '_v1'
        self.dir = os.path.join(H, 'research', 'simcache', tag)
        self.d, self.new = {}, collections.defaultdict(dict)
        self.hits = self.miss = 0

    def _load(self, g):
        if g not in self.d:
            m = {}
            p = os.path.join(self.dir, f'g{g}.npz')
            if self.on and os.path.exists(p):
                try:
                    z = np.load(p, allow_pickle=False)
                    whys = [str(w) for w in z['whys']]
                    for T, ok, npm, nbk, v, wi in zip(z['T'].tolist(), z['ok'].tolist(), z['npm'].tolist(), z['nbk'].tolist(), z['v'], z['why'].tolist()):
                        m[T] = (ok, npm, nbk, v, whys[wi] if wi >= 0 else None)
                except Exception:
                    m = {}
            self.d[g] = m
        return self.d[g]

    def get(self, g, T, took):
        e = self._load(g).get(int(T)) if self.on else None
        if e is None:
            self.miss += 1
            return None
        self.hits += 1
        ok, npm, nbk, v, why = e
        out = {'g': g, 'T': T, 'ok': bool(ok), 'n_pm': int(npm), 'n_bk': int(nbk)}
        if ok:
            vals = v.tolist()
            for k, x in zip(DC_OK, vals):
                out[k] = int(x) if k in DC_INT else (bool(x) if k == 'inplay' else x)
        else:
            out['why'] = why
        out['took'] = took
        return out

    def put(self, g, T, out):
        if not self.on or out.get('err'):
            return
        v = np.array([float(out[k]) if out.get('ok') else np.nan for k in DC_OK], np.float64)
        self.new[g][int(T)] = (bool(out['ok']), int(out['n_pm']), int(out['n_bk']), v, out.get('why'))
        self._load(g)[int(T)] = self.new[g][int(T)]

    def save(self):
        if not self.on or not self.new:
            return 0
        os.makedirs(self.dir, exist_ok=True)
        n = 0
        for g, add in self.new.items():
            m = dict(self.d.get(g) or {})
            old = os.path.join(self.dir, f'g{g}.npz')
            if os.path.exists(old):                 # another replay may have added to this game meanwhile: keep its entries too
                self.d.pop(g, None)
                m2 = self._load(g)
                m2.update(m)
                m = m2
            m.update(add)
            Ts = sorted(m)
            whys = sorted({m[t][4] for t in Ts if m[t][4] is not None})
            wi = {w: i for i, w in enumerate(whys)}
            tmp = old + f'.{os.getpid()}.tmp.npz'
            np.savez_compressed(tmp, T=np.array(Ts, np.int64), ok=np.array([m[t][0] for t in Ts], bool), npm=np.array([m[t][1] for t in Ts], np.int64),
                     nbk=np.array([m[t][2] for t in Ts], np.int64), v=np.array([m[t][3] for t in Ts], np.float64).reshape(len(Ts), len(DC_OK)),
                     why=np.array([wi[m[t][4]] if m[t][4] is not None else -1 for t in Ts], np.int64), whys=np.array(whys if whys else [''], dtype=str))
            os.replace(tmp, old)
            n += len(add)
        return n


class FastDecide:
    """paperbot.decide, computed from the game's whole grid built ONCE (feat.grid over the rows up to the end of the run)
    instead of rebuilding it at every moment: the row at the last grid second <= T is IDENTICAL to what feat.at(T) builds
    (all 173 inputs bit for bit and the model's calls, 53 of 53 random moments, scratch fastparity.py 26 Nov; and
    check_fast() below on every field). Rows are read exactly as the live worker reads them (by id, per table)."""

    def __init__(self, db, model_path, t1, keep=40, keep_rows=False):
        global CLEAN
        if os.environ.get('MAKER_CLEAN_ORDERS') and CLEAN is None:
            import paperbot as PB_
            PB_._W['clean'] = {int(k): v for k, v in json.load(open(os.environ['MAKER_CLEAN_ORDERS'])).items()}
            PB_._W['clean_t0'] = {k: [x[0] for x in v] for k, v in PB_._W['clean'].items()}
            CLEAN = PB_._clean_row
            print(f'clean book: our real orders taken out of {len(PB_._W["clean"])} games ({os.environ["MAKER_CLEAN_ORDERS"]})', flush=True)
        import feat as FT
        import model as MD
        self.FT, self.db, self.t1, self.keep, self.keep_rows = FT, db, t1, keep, keep_rows
        self.model = MD.Model(model_path)
        self.dc = DecisionCache(model_path)
        self.research = bool(db.execute("SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'changes_research'").fetchone())
        self.cache = collections.OrderedDict()

    def rows(self, g):
        pm = [r[1:] for r in self.db.execute('SELECT id, ts_ms, server_ts_ms, outcome, ' + _pmsel(self.db, ('bid', 'ask', 'last', 'bid_size', 'ask_size', 'bid_depth', 'ask_depth')) + ' FROM pm_quotes WHERE match_id = ? ORDER BY id', (g,)).fetchall()]
        if CLEAN:                       # 28 Nov 2026 (idea 5 test): our real orders taken out of the recorded book (paperbot._clean_row)
            pm = [CLEAN(g, r) for r in pm]
        if any(pm[i][0] < pm[i - 1][0] for i in range(1, len(pm))):
            pm.sort(key=lambda r: r[0])
        bk = []
        for table in ('changes', 'changes_research') if self.research else ('changes',):
            bk += [r[1:] for r in self.db.execute(f"SELECT id, ts_ms, book, outcome, new_price FROM {table} WHERE match_id = ? AND market = '1x2' AND book NOT IN ('polymarket', 'kalshi') ORDER BY id", (g,)).fetchall()]
        return [r for r in pm if r[0] <= self.t1], [r for r in bk if r[0] <= self.t1]

    def game(self, g, sport, start):
        if g in self.cache:
            self.cache.move_to_end(g)
            return self.cache[g]
        pm, bk = self.rows(g)
        full = self.FT.grid(pm, bk, sport, start) if pm and bk else None
        if full is not None and not self.keep_rows:
            # night 26-27 Nov 2026 (memory): the model reads these as float32 (at() casts the row), so keeping them as float32
            # gives the same rows bit for bit; the raw rows are kept only for check_fast
            full = dict(full)
            for k_ in ('FE', 'FEm'):
                full[k_] = np.asarray(full[k_], np.float32)
        home = [r for r in pm if r[2] == 'home']
        P = dict(full=full, pm_ts=np.array([r[0] for r in pm], np.int64), h_ts=np.array([r[0] for r in home], np.int64),
                 h_bid=[r[3] for r in home], h_ask=[r[4] for r in home], bk_ts=np.sort(np.array([r[0] for r in bk], np.int64)))
        if self.keep_rows:
            P.update(pm=pm, bk=bk)
        del pm, bk
        self.cache[g] = P
        while len(self.cache) > self.keep:
            self.cache.popitem(last=False)
        return P

    def at(self, g, sport, start, T):
        """feat.at(pm, bk, sport, start, T), read from the whole grid."""
        FT, C = self.FT, self.FT.C
        P = self.game(g, sport, start)
        nh = int(np.searchsorted(P['h_ts'], T, side='right'))
        if not nh or not int(np.searchsorted(P['bk_ts'], T, side='right')):
            return None
        bid, ask = P['h_bid'][nh - 1], P['h_ask'][nh - 1]
        if bid is None or ask is None or not (0 < bid < ask < 1):
            return None
        G = P['full']
        if G is None:
            return None
        k = int(np.searchsorted(G['ts'], T, side='right')) - 1
        if k < 0:
            return None
        X = G['X'][k]
        spread_c, lm = (ask - bid) * 100, float(G['lm'][k])
        qb, qa = round(bid + 0.01, 4), round(ask - 0.01, 4)
        row_buy = np.concatenate([G['FE'][k], [spread_c, qb, lm, FT.Q_K, FT.Q_L, FT.Q_CALM]]).astype(np.float32)
        row_sell = np.concatenate([G['FEm'][k], [spread_c, 1 - qa, lm, FT.Q_K, FT.Q_L, FT.Q_CALM]]).astype(np.float32)
        last_any = int(P['pm_ts'][int(np.searchsorted(P['pm_ts'], T, side='right')) - 1])
        return dict(T=int(T), grid_ts=int(G['ts'][k]), bid=bid, ask=ask, spread_c=spread_c, mid=(bid + ask) / 2, inplay=bool(X[C['inplay']] > 0.5), live_min=lm,
                    fam30=float(X[C['fam_up30']] - X[C['fam_dn30']]), lead=float(X[C['lead_up']] - X[C['lead_down']]), age_s=(T - last_any) / 1000.0, grid_s=k + 1, books=int(X[C['fam_n']]),
                    row_buy=row_buy, row_sell=row_sell, qb=qb, qa=qa)

    def decide(self, g, sport, start_ms, T, took):
        """paperbot.decide's answer for (g, T), word for word (read back from the decision cache when it was computed before)."""
        c = self.dc.get(g, T, took)
        if c is not None:
            return c
        out = self._decide(g, sport, start_ms, T, took)
        self.dc.put(g, T, out)
        return out

    def _decide(self, g, sport, start_ms, T, took):
        P = self.game(g, sport, start_ms)
        out = {'g': g, 'T': T, 'ok': False, 'n_pm': int(np.searchsorted(P['pm_ts'], T, side='right')), 'n_bk': int(np.searchsorted(P['bk_ts'], T, side='right'))}
        try:
            d = self.at(g, sport, start_ms, T)
        except Exception as e:
            out['err'] = repr(e)[:200]
            d = None
        if d is None:
            nh = int(np.searchsorted(P['h_ts'], T, side='right'))
            out['why'] = ('error in the inputs' if out.get('err') else 'no Polymarket quotes for the home side' if not nh else 'no bookmaker prices on record' if not out['n_bk']
                          else 'one side of the book is empty' if P['h_bid'][nh - 1] is None or P['h_ask'][nh - 1] is None else 'under 5 minutes on record, or no bookmaker line with two prices yet')
        else:
            m = self.model
            out.update(ok=True, grid_s=d['grid_s'], books=d['books'], bid=d['bid'], ask=d['ask'], qb=d['qb'], qa=d['qa'], spread_c=d['spread_c'], mid=d['mid'], inplay=d['inplay'], fam30=d['fam30'], lead=d['lead'], age_s=d['age_s'],
                       live_min=d['live_min'], call_buy=m.call(d['row_buy']), call_sell=m.call(d['row_sell']))
        out['took'] = took
        return out


def check_fast(db, model_path, games=6, per=10, seed=11):
    """FastDecide against the live way (feat.at on the rows up to T, as paperbot.decide does) on EVERY field it returns."""
    import feat as FT
    import model as MD
    rng = np.random.default_rng(seed)
    now = int(time.time() * 1000)
    rows = db.execute("SELECT id, sport, start_ms FROM matches WHERE start_ms BETWEEN ? AND ? AND sport IN ('tennis','cs2','dota2','valorant','hockey','basketball')", (now - 14 * 3600_000, now - 3 * 3600_000)).fetchall()
    F = FastDecide(db, model_path, now, keep_rows=True)
    m = MD.Model(model_path)
    n = same = 0
    for g, sport, start in [rows[i] for i in rng.permutation(len(rows))]:
        if games <= 0:
            break
        P = F.game(g, sport, start)
        if P['full'] is None or len(P['pm']) < 2000:
            continue
        live = np.flatnonzero(P['full']['X'][:, FT.C['inplay']] > 0.5)
        if len(live) < 1500:
            continue
        games -= 1
        for r in rng.choice(live[300:], per, replace=False):
            T = int(P['full']['ts'][r]) + int(rng.integers(1, 999))
            d = FT.at(P['pm'], P['bk'], sport, start, T)
            f = F.at(g, sport, start, T)
            n += 1
            ok = (d is None) == (f is None)
            if ok and d is not None:
                for k_ in d:
                    a_, b_ = d[k_], f[k_]
                    ok &= bool(np.array_equal(a_, b_)) if isinstance(a_, np.ndarray) else (a_ == b_)
                ok &= m.call(d['row_buy']) == F.model.call(f['row_buy']) and m.call(d['row_sell']) == F.model.call(f['row_sell'])
            same += ok
            if not ok:
                print(f'   DIFFERENT: game {g} at {T}: ' + str([k_ for k_ in (d or {}) if not (np.array_equal(d[k_], f[k_]) if isinstance(d[k_], np.ndarray) else d[k_] == f[k_])]))
    print(f'fast decisions against the live way: {same} of {n} identical on every field and both model calls')
    return same == n


class Trades:
    """The trade stream: (tau ms, game, taker +1 bought home / -1 sold it, price in home terms, size), in time order."""

    def __init__(self, sig, games, t0, t1, path=None):
        rows = []
        if path:
            for l in open(path, encoding='utf-8', errors='replace'):
                try:
                    j = json.loads(l)
                except Exception:
                    continue
                if t0 - 60_000 <= j['tau'] <= t1 and int(j['g']) in games:
                    rows.append((int(j['tau']), int(j['g']), int(j['taker']), float(j['p']), float(j['size']), int(j.get('recv') or j['tau'])))
        else:
            Z = np.load(os.path.join(sig, 'pm_trades.npz'))
            for m, ts, b, p, s in zip(Z['match'], Z['ts'], Z['buy'], Z['price'], Z['size']):
                tau = int(ts * 1000) + PUBLIC_TRADE_SHIFT_MS
                if int(m) in games and t0 - 60_000 <= tau <= t1:
                    rows.append((tau, int(m), int(b), float(p), float(s)))
        rows.sort(key=lambda r: (r[5] if len(r) > 5 else r[0], r[0]))     # in the order live handled them
        self.rows, self.i = rows, 0
        while self.i < len(rows) and rows[self.i][0] < t0:
            self.i += 1

    def upto(self, now):
        out = []
        while self.i < len(self.rows) and (self.rows[self.i][5] if len(self.rows[self.i]) > 5 else self.rows[self.i][0]) <= now:
            out.append(self.rows[self.i][:5])
            self.i += 1
        return out


def patch(feed, results, last_ts):
    """Swap the outside world of paperbot.Bot for the recording (the bots' rules are untouched)."""
    PB.Bot.now = lambda self: int(SIM['t'])
    PB.Bot.sync_clock = lambda self: None
    PB.Bot.lookup = lambda self, g, ev, home, away: None            # tokens come from tokens.json only

    def log(self, s):
        if SIM['log']:
            SIM['log'].write(f'{dt.datetime.fromtimestamp(SIM["t"] / 1000).strftime("%d %b %H:%M:%S")} [{os.path.basename(self.a.data)}] {s}\n')
    PB.Bot.log = log

    def official(self, g):
        # live asks Polymarket once the book has been silent 30 min; here the recording's result, once the game's book is over
        if last_ts.get(g, 1e18) <= SIM['t'] and results.get(str(g)) is not None:
            return results[str(g)]
        return None
    PB.Bot.official = official

    def discover(self):
        """paperbot.Bot.discover, with the game's first book read from the recording up to now."""
        now = self.now()
        q = """SELECT m.id, m.sport, m.home, m.away, m.start_ms, e.book_event_id, e.last_seen_ms, m.league FROM matches m JOIN book_events e ON e.match_id = m.id
               WHERE e.book = 'polymarket' AND m.start_ms IS NOT NULL AND m.start_ms <= ? AND m.start_ms >= ? AND e.last_seen_ms >= ?"""
        seen = set()
        for g, sport, home, away, start, ev, last_seen, league in self.db.execute(q, (now, now - 10 * 3600_000, now - 180_000)).fetchall():
            if sport not in self.cfg['sports']:
                continue
            seen.add(g)
            if g not in self.games:
                tk = self.tokens.get(str(g))
                if not tk:
                    continue
                self.games[g] = {'sport': sport, 'home': home, 'away': away, 'start': start, 'title': f'{home} v {away}', 'league': league or '', **tk}
                self.asset[tk['home_token']] = (g, 1)
                self.asset[tk['away_token']] = (g, 0)
                L = feed.last.get(g)
                self.tob[g] = {'bid': L[1] if L else None, 'ask': L[2] if L else None, 'ts': L[0] if L else 0, 'any': L[3] if L else 0, 'h': collections.deque(maxlen=200)}
                self.meta[str(g)] = {'title': f'{home} v {away}', 'sport': sport}
        for g in list(self.games):
            if g not in seen and not self.lots.get(g):
                self.drop_intents(g, self.now())
                for t_ in (self.games[g]['home_token'], self.games[g]['away_token']):
                    self.asset.pop(t_, None)
                del self.games[g]
                self.tob.pop(g, None)
        for g in list(self.lots):
            if self.lots[g] and g not in self.games and str(g) in self.tokens:
                r = self.db.execute('SELECT sport, home, away, start_ms, league FROM matches WHERE id = ?', (g,)).fetchone()
                if r:
                    tk = self.tokens[str(g)]
                    self.games[g] = {'sport': r[0], 'home': r[1], 'away': r[2], 'start': r[3], 'title': f'{r[1]} v {r[2]}', 'league': r[4] or '', **tk}
                    L = feed.last.get(g)
                    self.tob[g] = {'bid': L[1] if L else None, 'ask': L[2] if L else None, 'ts': L[0] if L else 0, 'any': L[3] if L else 0, 'h': collections.deque(maxlen=200)}
    PB.Bot.discover = discover
    PB.Bot.poll_quotes = lambda self: feed.advance(self, self.now())


def setup_folder(src, out, tokens, sets):
    """A bot's folder for the simulation: its config (paper, no keeper, + --set), its model, the tokens; a fresh wallet."""
    os.makedirs(out, exist_ok=True)
    for f in os.listdir(out):
        if f.endswith('.jsonl') or f in ('state.json', 'status.txt', 'real_state.json'):
            os.remove(os.path.join(out, f))
    cfg = json.load(open(os.path.join(src, 'config.json')))
    cfg.update(mode='paper', mirror=False)
    cfg.update(sets)
    json.dump(cfg, open(os.path.join(out, 'config.json'), 'w'), indent=1)
    if os.path.exists(os.path.join(src, 'model.npz')):
        shutil.copy2(os.path.join(src, 'model.npz'), os.path.join(out, 'model.npz'))
    json.dump(tokens, open(os.path.join(out, 'tokens.json'), 'w'))


def run(lead, t0, t1, latency_ms, trades, events, fast, decisions=None):
    """duo.Lead.run's pass, in simulated time (its body copied as it is, the waits replaced by the clock)."""
    bots = [lead] + lead.followers
    SIM['t'] = t0
    lead.discover()
    t_disc, t_beat = t0, t0
    pending = {}                                            # game -> (future, T asked, due ms)
    n_dec = 0
    events = sorted(events)
    di = 0                                                  # exact mode: the next recorded decision
    while SIM['t'] < t1:
        now = SIM['t']
        while events and events[0][0] <= now:
            _, folder, kv = events.pop(0)
            for b in bots:
                if os.path.basename(b.a.data) == folder:
                    for k, v in kv.items():
                        if k == 'cash+':
                            b.cash += v
                        else:
                            b.cfg[k] = v
        if now - t_disc >= 30_000:
            t_disc = now
            lead.discover()
        lead.poll_quotes()
        if decisions is not None:                           # EXACT: the live decisions, at the moments live applied them
            while di < len(decisions) and decisions[di]['at'] <= now:
                d_ = decisions[di]
                di += 1
                G = lead.games.get(d_['g'])
                if G is None:                               # live knew the game already: look again now
                    lead.discover()
                    G = lead.games.get(d_['g'])
                if G is None:
                    continue
                r = fast.decide(d_['g'], G['sport'], G['start'], d_['T'], (d_['at'] - d_['T']) / 1000)
                n_dec += 1
                lead.sub[d_['g']] = (d_['T'], lead.tob.get(d_['g'], {}).get('ts', 0))
                for b in bots:
                    try:
                        b.on_decision(r)
                    except Exception as e:
                        b.counts['decision failures'] += 1
        for g, (r, T, due) in list(pending.items()):
            if due <= now:
                del pending[g]
                n_dec += 1
                for b in bots:
                    try:
                        b.on_decision(r)
                    except Exception as e:
                        b.counts['decision failures'] += 1
                        b.log(f'decision failed for game {g}: {repr(e)[:200]}')
        c = lead.cfg
        c_min, c_every = float(c.get('decide_min_ms') or 0), float(c.get('decide_every_ms') or 0)
        nw = max(len(lead.ex), 1)
        cands = []
        for g in lead.games:
            el = [b.eligible(g, now) for b in bots]
            for b, e_ in zip(bots, el):
                if not e_ and ((g, 1) in b.intents or (g, -1) in b.intents):        # nothing resting: dropping is a no-op
                    b.drop_intents(g, now)
            if not any(el) or g in pending:
                continue
            t_, last = lead.tob.get(g), lead.sub.get(g)
            if (c_min or c_every) and last is not None:
                changed = t_ is not None and t_.get('ts', 0) > last[1]
                if not ((changed and now - last[0] >= c_min) or now - last[0] >= c_every):
                    continue
            ours = any(b.lots.get(g) or (g, 1) in b.intents or (g, -1) in b.intents for b in bots)
            cands.append((0 if ours else 1, last[0] if last else 0, g))
        busy = collections.Counter(g % nw for g in pending)
        for prio, _, g in (sorted(cands) if decisions is None else []):
            k = g % nw
            if busy[k] >= 1:
                continue
            G = lead.games[g]
            pending[g] = (fast.decide(g, G['sport'], G['start'], now, latency_ms / 1000), now, now + latency_ms)     # the live decision, word for word
            t2 = lead.tob.get(g)
            lead.sub[g] = (now, t2.get('ts', 0) if t2 else 0)
            busy[k] += 1
        for b in bots:
            b.fund(now)
        for tr in trades.upto(now):
            for b in bots:
                b.on_trade(tr)
        for b in bots:
            b.t_gamma = 0                                  # live asks the web at most every 10 min of WALL time; here the recording answers at once
            b.settle(now)
        if now - t_beat >= 60_000:
            t_beat = now
            for b in bots:
                inv = sum(l[0] * (l[1] if l[3] > 0 else 1 - l[1]) for ls in b.lots.values() for l in ls)
                b.journal('minute', cash=round(b.cash, 2), held=round(inv, 2), games=len(b.games), resting=len(b.intents), closed=b.closed_n, pnl=round(b.closed_pnl, 2))
            if (now - t0) % 1_800_000 < 60_000:
                print(f'  {dt.datetime.fromtimestamp(now / 1000).strftime("%H:%M")} sim | {n_dec} decisions | ' + ' | '.join(f'{os.path.basename(b.a.data)} {b.closed_n} closed ${b.closed_pnl:+.2f}' for b in bots), flush=True)
        nxt = now + int(float(lead.cfg.get('loop_s') or 0.5) * 1000)
        if decisions is not None:                           # a pass also at every recorded decision and trade, as live had one there
            if di < len(decisions):
                nxt = min(nxt, max(now + 1, decisions[di]['at']))
            if trades.i < len(trades.rows):
                nxt = min(nxt, max(now + 1, trades.rows[trades.i][5] if len(trades.rows[trades.i]) > 5 else nxt))
        SIM['t'] = nxt
    for b in bots:
        b.status(SIM['t'])
        b.save()
    return n_dec


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--db', default=os.path.join(H, 'oddsfeed.db'))
    ap.add_argument('--signals', required=True, help='research folder with pm_trades.npz and results.json (replay_live.py prepare + prints_fetch)')
    ap.add_argument('--out', required=True)
    ap.add_argument('--from', dest='t_from', required=True)
    ap.add_argument('--to', dest='t_to', required=True)
    ap.add_argument('--lead', default='maker_freal')
    ap.add_argument('--cache-games', type=int, default=40, help='games whose whole grid is kept in memory (less = less memory, more time; same results)')
    ap.add_argument('--any-tokens', action='store_true', help='games the live bot never looked up get stand-in token ids (older recordings)')
    ap.add_argument('--also', nargs='*', default=[])
    ap.add_argument('--latency-ms', type=int, default=None, help='default: the lead bot\'s decision_latency_ms (as live)')
    ap.add_argument('--trades', help='a live_trades.jsonl (the stream the live bots saw): exact; else the public trades')
    ap.add_argument('--decisions', help='a live_decisions.jsonl: the live decisions at the moments live applied them (exact), instead of the scheduler')
    ap.add_argument('--at', action='append', default=[], help='"HH:MM:SS folder key=value ..." a setting changed at that time (cash+=10 adds to the wallet)')
    ap.add_argument('--set', action='append', default=[], help='"folder key=value ..." a setting from the start ("*" = every bot), e.g. the config as it ran')
    a = ap.parse_args()
    t0, t1 = local_ms(a.t_from), local_ms(a.t_to)
    sig, out = os.path.expanduser(a.signals), os.path.expanduser(a.out)
    os.makedirs(out, exist_ok=True)
    SIM['log'] = open(os.path.join(out, 'sim.log'), 'w', encoding='utf-8')
    db = sqlite3.connect('file:' + a.db + '?mode=ro', uri=True, timeout=30)
    tp = os.path.join(H, a.lead, 'tokens.json')
    tokens = json.load(open(tp if os.path.exists(tp) else os.path.join(H, 'maker_freal', 'tokens.json')))     # the live lead's token file holds every game it looked up
    allg = [g for (g,) in db.execute("""SELECT m.id FROM matches m JOIN book_events e ON e.match_id = m.id WHERE e.book = 'polymarket' AND m.start_ms IS NOT NULL
                                            AND m.start_ms <= ? AND m.start_ms >= ?""", (t1, t0 - 10 * 3600_000)).fetchall()]
    if a.any_tokens:        # older recordings: the live bot never looked these games up; stand-in ids (nothing is ever sent from a replay)
        tokens = dict(tokens)
        for g in allg:
            tokens.setdefault(str(g), {'home_token': f'h{g}', 'away_token': f'a{g}'})
    games = [g for g in allg if str(g) in tokens]
    games = sorted(set(games))
    w0 = time.time()
    feed = Feed(db, games, t1)
    trades = Trades(sig, set(games), t0, t1, a.trades)
    results = {k: (v[0] if isinstance(v, list) else v) for k, v in json.load(open(os.path.join(sig, 'results.json'))).items()}
    results = {k: (None if v is None or v < 0 else float(v)) for k, v in results.items()}
    ug, ri = np.unique(feed.g[::-1], return_index=True)
    last_ts = {int(g): int(feed.ts[feed.n - 1 - i]) for g, i in zip(ug, ri)}
    print(f'{len(games)} games, {feed.n:,} book rows, {len(trades.rows):,} trades loaded in {time.time() - w0:.0f} s', flush=True)
    patch(feed, results, last_ts)
    folders = [a.lead] + a.also
    sets = collections.defaultdict(dict)
    for s in a.set:
        folder, *kv = s.split()
        for x in kv:
            k, v = x.split('=', 1)
            for f in (folders if folder == '*' else [folder]):
                sets[f][k] = json.loads(v)
    for f in folders:
        setup_folder(os.path.join(H, f), os.path.join(out, f), tokens, sets[f])
    events = []
    for s in a.at:
        hms, folder, *kv = s.split()
        d = {}
        for x in kv:
            k, v = x.split('=', 1) if '+=' not in x else (x.split('+=')[0] + '+', x.split('+=')[1])
            d[k] = json.loads(v)
        events.append((local_ms(f'{a.t_from[:10]} {hms}'), folder, d))
    args = argparse.Namespace(db=a.db, data=os.path.join(out, a.lead), also=[os.path.join(out, f) for f in a.also], api='http://127.0.0.1:1')
    lead = duo.Lead(args)
    for e in lead.ex:
        e.shutdown(wait=False)
    fast = FastDecide(db, os.path.join(out, a.lead, 'model.npz'), t1, keep=a.cache_games)      # a cache only: the same decisions at any size
    w1 = time.time()
    decisions = None
    if a.decisions:
        decisions = _live_decisions(a.decisions, t0, t1)
        print(f'EXACT MODE: {len(decisions):,} recorded decisions' + (', the recorded trade stream' if a.trades else ''), flush=True)
    lat = a.latency_ms if a.latency_ms is not None else int(float(lead.cfg.get('decision_latency_ms') or 250))
    print(f'decisions applied {lat} ms after the data they were asked on (as live)', flush=True)
    n = run(lead, t0, t1, lat, trades, events, fast, decisions)
    print(f'simulated {dt.datetime.fromtimestamp(t0 / 1000):%H:%M} - {dt.datetime.fromtimestamp(t1 / 1000):%H:%M}: {n:,} decisions in {time.time() - w1:.0f} s', flush=True)
    for b in [lead] + lead.followers:
        print(f'  {os.path.basename(b.a.data):12s} {b.closed_n:4d} closed, {b.closed_won} won, ${b.closed_pnl:+.2f}; cash ${b.cash:.2f}', flush=True)
    try:
        ns = fast.dc.save()
        print(f'decision cache: {fast.dc.hits:,} read back, {fast.dc.miss:,} computed, {ns:,} saved ({fast.dc.dir})', flush=True)
    except Exception as e:
        print(f'decision cache not saved: {e!r}', flush=True)
    if _PROF:
        _PROF.disable()
        _PROF.dump_stats(os.environ['SIMBOT_PROFILE'])
    os._exit(0)


_PROF = None
if __name__ == '__main__':
    if os.environ.get('SIMBOT_PROFILE'):          # 28 Nov 2026: where a replay spends its time
        import cProfile
        _PROF = cProfile.Profile()
        _PROF.enable()
    main()
