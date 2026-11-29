"""The steered resting orders, live, ON PAPER (24 Nov 2026). No order leaves this machine.

  python -I tools/maker/paperbot.py --db run/oddsfeed.db --data run/maker [--api http://127.0.0.1:8787]

What it does, about once a second, for every two-way game Polymarket lists that is being played:
  1. reads the newest Polymarket quotes the collector wrote to its database;
  2. where the game qualifies (book alive, price 10-90c, spread 5c+, or we hold shares in it) asks a worker for a
     DECISION: the worker keeps that game's rows, computes the model's 173 inputs with the research code itself
     (feat.py; parity.py shows they equal the backtest's) and scores them with the exported model;
  3. turns the decision into INTENTS, the orders a real bot would have resting from that moment:
       entry  one cent inside the spread, on a side the bookmakers' last 30 s are not against and where the model
              expects a gain; 10 shares, 20 where the call is above its usual level; at most 2 orders deep a game;
       exit   while we hold shares: the order that sells them, one cent inside any spread of 2c+, except while the
              bookmakers moved OUR way in the last 30 s;
     an intent exists only from the moment its decision is READY (so our own slowness is in the result) plus 0.3 s
     for the trip to the exchange, only while the wallet can pay for it (widest spreads first), and dies when a
     newer decision replaces it or none comes for 5 s (a pulled order stays live 0.3 s more, as a real cancel would);
     every order a real bot would have sent or pulled is written to orders.jsonl (token, side, price, size);
  4. listens to Polymarket's public trade stream (price, size, side, to the millisecond). A real trade that reaches
     the price of an intent resting at that moment FILLS it on paper (min of our size and the trade's; one fill a
     side a game a minute, as in the backtest);
  5. nets buys and sales of a game first in first out; what is left is paid at the result.
Files in --data: config.json (settings), model.npz (export_model.py), state.json (wallet and positions, read again
on a restart), journal.jsonl (every fill, close, result and a line a minute), status.txt (the summary to read),
orders.jsonl (the orders a real bot would have sent), tokens.json (Polymarket token ids per game), bot.log.

THE COLLECTOR'S ORDER KEEPER (src/maker.rs). This program never talks to Polymarket about orders. With `mirror`
on it hands the collector, every pass, the whole set of orders it wants resting; on paper the collector only keeps
a pretend table (a rehearsal of the real path). REAL MONEY = `mode: "real"` here AND Real switched on in the
collector by the owner (typed confirmation; this program never does it and stops at once if Real is off there).
Then the collector keeps exactly that set on Polymarket, its limits guard the money, and the fills it reads from
the venue come back here instead of the paper fills. The real ledger is kept apart from the paper one (files
real_state.json, real_journal.jsonl, real_status.txt, real_orders.jsonl). tools/maker/README.md has the steps."""
import argparse
import bisect
import asyncio
import collections
import concurrent.futures as cf
import datetime as dt
import difflib
import json
import math
import os
import queue
import re
import shutil
import sqlite3
import sys
import threading
import time
import urllib.request

import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import feat as FT  # noqa: E402
import model as MD  # noqa: E402

GAMMA = 'https://gamma-api.polymarket.com'
GAMMA_TIMEOUT_S = 1.5       # 26 Nov 2026: these lookups run in the main loop; at 20 s a slow answer froze it for 15.6 s and the keeper
                            # pulled every real order (no hand-off for 3 s). It answers in 0.05-0.2 s; after a failure, none for 30 s
WS_URL = 'wss://ws-subscriptions-clob.polymarket.com/ws/market'
DEFAULTS = {
    'mode': 'paper',            # 'paper', or 'real' (needs Real switched on in the collector by the owner)
    'mirror': False,            # paper only: rehearse the hand-off to the collector's order keeper (it sends nothing)
    'executor': '',             # the collector that keeps the orders ('' = the one given with --api)
    'wallet': 175.0,            # paper dollars at the first start
    'base_shares': 10,          # an entry order
    'strong_mult': 2,           # x this where the model's call is at or above its usual level
    'min_spread_c': 5,          # entries only in spreads this wide
    'exit_min_spread_c': 2,     # the exit order rests in spreads this wide
    'cap_orders': 2,            # most entry orders deep in one game
    'wind_down_before_end_min': 60,   # 28 Nov 2026 (owner): a real run winds down by itself this long before its end time (None = only on the WIND_DOWN file)
    'evening_rules': None,     # 28 Nov 2026 (MK1): {"from_h": 20, "to_h": 24, "set": {strategy settings}} laid over the config in those hours
    'no_entry_leagues': {},    # 28 Nov 2026 (owner: "Veto those"): {sport: [league name parts]}: no NEW entry there (sales still run); case-sensitive
    'late_cutoff_min': {'tennis': 110, 'basketball': 100},   # no NEW entry once the game has been in play this long (minutes);
                                # exits go on. 25 Nov 2026 (owner: "add the rule to not enter late games ... to all bots"):
                                # replay 17-23 Nov $538 -> $600, better in both halves and on the live hours. {} = off.
    'early_cutoff_min': {},      # no NEW entry until the game has been in play this long (minutes), per sport. 26 Nov 2026:
                                # hockey's first hour lost in the replay of every recording at the real bot's rules
                                # (17-23 Nov -$11.93, 24-26 Nov -$5.53; all paper bots live -8c a share); {'hockey': 60}
                                # adds +$17 over 17-26 Nov (90% range -1 .. +35)
    'real_max_entries': 0,      # REAL mode only: once this many entry orders have filled (any part of one counts), no new
                                # entry is made and the ones resting are pulled; exits and results go on. 0 = no cap. Counted from
                                # real_journal.jsonl, so it holds across restarts (move that file away to start a new count).
                                # 26 Nov 2026 (owner: a first real run of 5 trades to measure fills and delays)
    'hold_entries': False,      # 26 Nov 2026 (first real run: every order was pulled and re-placed about once a second, and in
                                # real mode the bot chased its own order). True = a RESTING entry stays while only a soft reason
                                # says no (spread down to hold_spread_c, a quiet book up to hold_max_age_s, the call within
                                # hold_call_margin_c of the line) and it is NOT re-priced just because the best price reached
                                # ours (that is our own order, or someone queued behind us). Hard reasons still pull at once:
                                # no decision, no bookmaker line, not in play, late, cap, bookmakers against, holding.
    'hold_spread_c': 4,
    'hold_max_age_s': 120,
    'hold_call_margin_c': 0.25,
    'loop_s': 0.5,              # duo.py: one pass of the loop every this many seconds (26 Nov 2026: replay, 2 s reaction instead of
                                # 1 s cost about 45% of the week's profit, so the pass that picks up data and decisions matters)
    'decide_min_ms': 0,         # duo.py: a game whose Polymarket book changed is decided again at most this often (0 = every pass)
    'decide_every_ms': 0,       # duo.py: an unchanged game is decided again this often (0 = every pass, as before)
    'min_call_c': 0.0,          # an entry only where the model's call is ABOVE this (cents a share). 0 = as built. 25 Nov 2026:
                                # in the replay of 17-23 Nov the fills called under 0.5c kept +0.13c a share, those above +2.4-4.5c
    'price_lo': 0.10, 'price_hi': 0.90,
    'max_age_s': 15,            # the game's newest Polymarket row must be this fresh
    'intent_ttl_s': 5,          # an intent not confirmed by a newer decision for this long is pulled
    'throttle_s': 60,           # one fill a side a game in this many seconds (the backtest's rule)
    'min_order_shares': 5,      # Polymarket's smallest order
    'exit_keep_shares': 0.0,    # a sale offers this much LESS than the shares booked; the rest waits for the result (26 Nov 2026: a resting
                                # buy of 5 settled as 4.9963 shares and its sale of 5 was refused for good). With it, base_shares sits just
                                # above Polymarket's smallest order (5.1), so what is left after a short settlement can still be offered
    'order_delay_ms': 300,    # a new order counts from this long after we decide it, and a pulled one stays live this long (the trip to the exchange)
    'place_delay_ms': None,   # 27 Nov 2026 (real run 7): a NEW order is live this long after we decide it (real: ~0.1-0.2 s); None = order_delay_ms
    'cancel_delay_ms': None,  # ... and a PULLED one stays live this long (real: a median 0.94 s before the keeper's lock fix); None = order_delay_ms
    'fill_tol_c': 0.25,       # a trade within this many cents of our price fills us (26 Nov 2026, calibrated on every order the
                              # keeper placed for real: Polymarket reports a trade that took several orders at its average price,
                              # so ours can be filled by a trade printed a fraction of a cent worse; 0 = exactly at or through)
    'paper_like_real': True,  # paper does what the real keeper and Polymarket do (26 Nov 2026, measured on every real order):
                              #   an order that would trade at once is refused (post-only), and a sale rests only
                              #   `exit_after_fill_ms` after the buy it sells (the shares must reach the wallet first)
    'exit_after_fill_ms': 2000,   # real: the first sale tried 1.2 s after the fill, accepted a median 4.1 s after it;
                              #   9 of 37 first tries refused for 'not enough balance'
    'exit_settle_ms': None,   # 27 Nov 2026 (every real sale of 26 Nov): bought shares can be sold from about this long after the fill
                              #   (650: 5 of 24 early tries mispredicted); a sale tried sooner is refused ('not enough balance') and
                              #   the keeper tries again exit_retry_ms later (or at once for a new price). None = exit_after_fill_ms instead
    'exit_retry_ms': 5000,
    'keeper_max_position_shares': None,   # 27 Nov 2026: paper refuses an entry the keeper refuses (shares of ONE token held, both sides
                              #   of a game counted apart as the keeper does, + the order > this); None = no such check
    'keeper_cap_net': True,    # 27 Nov 2026: the keeper's per-token cap counts the game's two tokens NET (a pair is riskless), as installed
    'pair_cash_lock': False,  # 27 Nov 2026: an entry that nets the other side's lot leaves BOTH tokens in a real account (a pair, $1 a
                              #   share at the result): paper keeps that dollar locked until the game's result, as real does
    'queue_ahead': True,      # paper: shares already resting at our price when our order joins are AHEAD of us (the book's size at
                              #   the best); a trade AT our price (or within fill_tol_c) fills them first, a trade THROUGH our price
                              #   clears the level (26 Nov 2026, owner: build the queue in as an estimated cost)
    'exit_join_tight': False,  # with exit_min_spread_c 1: in a 1c spread the sale JOINS the best price (behind those there) instead of a cent inside
    'exit_deep_after_s': 0,    # night 26-27 Nov 2026 test: a lot older than this (s) is offered 2c inside instead of 1c, in spreads of 3c+ (0 = off)
    'exit_join_after_s': 0,    # night 26-27 Nov 2026 test: a lot older than this (s) is also offered in 1c spreads, joining the best there (0 = off)
    'narrow_spread_c': 0,      # night 26-27 Nov 2026 test: entries also in spreads this wide (under min_spread_c), but only where the call is above narrow_min_call_c (0 = off)
    'narrow_min_call_c': 1.5,
    'exit_min_call_c': None,   # night 26-27 Nov 2026 test: the sale rests only where the model's call for being filled on the selling side is above this (None = off)
    'size_tiers': None,        # 28 Nov 2026 test: [[from_call_c, shares], ...] sizes an entry by the model's call (None = base_shares x strong_mult)
    'fam_shares': 0,           # night 26-27 Nov 2026 test: an entry with the bookmakers' last 30 s moving our way takes this many shares (0 = base_shares)
    'deep_shares': 0,          # 27 Nov 2026 test: an entry takes this many shares where the shares at the best bid + best ask are at least
    'deep_min_shares': 100,    #   deep_min_shares and the call is above deep_min_call_c (0 = off)
    'deep_min_call_c': 0.0,
    'exit_deep_min_call_c': None,   # night 26-27 Nov 2026 test: where the selling side's call is above this, the sale goes 2c inside (spreads of 3c+) to fill sooner (None = off)
    'workers': 6,
    'decision_latency_ms': 250,  # duo.py AND simbot.py: a decision asked at T is applied at T + this, never earlier (26 Nov 2026: live
                              # applied each one whenever its worker finished, so live and replay decided at different moments;
                              # numba decisions take a median 0.13-0.2 s, so 250 ms leaves room; a late one is applied when done)
    'smart_exit': True,         # no exit order while the bookmakers moved our way in the last 30 s
    'min_history_s': 900,       # no decision on a game until this much of it is on record here (after a restart the inputs are cold)
    'sports': sorted(FT.TWO_WAY),
}
_W = {}


# ------------------------------------------------------------------ workers: one game's rows, features, model
def _watch_parent(parent):
    """A worker ends itself when the bot that started it is gone. Found 25 Nov 2026 on the Mac: each stop of the bot
    left its six workers running (29 after a few restarts), one of them held a read of the live database open, and the
    database's write-ahead file grew 1 MB a second (258 MB) until they were stopped."""
    while True:
        time.sleep(5)
        if os.getppid() != parent:
            os._exit(0)


def _clean_row(g, r):
    """28 Nov 2026 (a replay test of idea 5, only when MAKER_CLEAN_ORDERS names an own_orders.py file): a recorded home row with
    OUR live real order taken out. Alone at the best price -> the best as it was just before our order; others at our price ->
    only our size off. r = (ts, server_ts, outcome, bid, ask, last, bid_size, ask_size, bid_depth, ask_depth)."""
    iv = _W['clean'].get(g)
    if not iv or r[2] != 'home':
        return r
    ts = r[0]
    k = bisect.bisect_right(_W['clean_t0'][g], ts)
    r = list(r)
    for t0, t1, side, px, size, pp, ps in iv[max(0, k - 400):k][::-1]:
        if ts - t0 > 130_000:
            break
        if ts >= t1:
            continue
        i, j = (3, 6) if side == 'bid' else (4, 7)
        if r[i] is None or abs(r[i] - px) > 0.005:
            continue
        if r[j] is None or r[j] <= size + 0.5:
            better = (pp is not None and ((side == 'bid' and pp < px - 1e-9) or (side == 'ask' and pp > px + 1e-9)))
            r[i] = pp if better else round(px - 0.01 if side == 'bid' else px + 0.01, 2)
            r[j] = ps if better else r[j]
        else:
            r[j] = r[j] - size
    return tuple(r)


def pm_cols(db, clean):
    """28 Nov 2026 (the clean book): what to read for bid, ask, bid_size, ask_size, bid_depth, ask_depth. With `clean` and the
    collector's x_* columns present: the book WITHOUT our own real orders wherever we had some (own = 1), else the raw book."""
    names = ('bid', 'ask', 'bid_size', 'ask_size', 'bid_depth', 'ask_depth')
    have = {r[1] for r in db.execute('PRAGMA table_info(pm_quotes)')} if clean else set()
    if 'own' not in have:
        return {n: n for n in names}
    # 28 Nov 2026: where OUR order is the only one on a side, the clean book has no price there (x_bid / x_ask NULL). We always
    # quote a cent better than the best we saw, so the book without us had its best a cent behind ours: use that, not "no book"
    # (a missing bid would pull our own order and put it back again and again).
    fb = {'bid': 'bid - 0.01', 'ask': 'ask + 0.01'}
    return {n: f'CASE WHEN own = 1 THEN COALESCE(x_{n}, {fb.get(n, n)}) ELSE {n} END' for n in names}


def _init(db_path, model_path):
    threading.Thread(target=_watch_parent, args=(os.getppid(),), daemon=True).start()
    _W['db'] = sqlite3.connect('file:' + db_path + '?mode=ro', uri=True, timeout=10)
    _W['pmc'] = pm_cols(_W['db'], os.environ.get('MAKER_CLEAN_BOOK') == '1')      # set by a bot with "clean_book": true
    _W['model'] = MD.Model(model_path)
    _W['games'] = {}
    _W['clean'] = {}
    if os.environ.get('MAKER_CLEAN_ORDERS'):
        _W['clean'] = {int(g): v for g, v in json.load(open(os.environ['MAKER_CLEAN_ORDERS'])).items()}
        _W['clean_t0'] = {g: [x[0] for x in v] for g, v in _W['clean'].items()}
    _W['research'] = bool(_W['db'].execute("SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'changes_research'").fetchone())


FORGET_S = 900      # a worker forgets a game it was not asked about for this long (its rows are read again if it comes back)


def _forget(now_):
    """Each worker kept every row of every game it had ever decided, all day: on the 8 GB Mac six workers reached
    0.4-0.5 GB each by midday (25 Nov 2026) and the machine swapped. A game not asked about for 15 min is dropped;
    asked again, it is rebuilt from the database exactly as at the first decision (same inputs)."""
    if now_ - _W.get('swept', 0) < 60:
        return
    _W['swept'] = now_
    for k in [k for k, t_ in _W['seen'].items() if now_ - t_ > FORGET_S]:
        _W['games'].pop(k, None)
        _W['seen'].pop(k, None)


def decide(g, sport, start_ms, T):
    t0 = time.time()
    _W.setdefault('seen', {})[g] = t0
    _forget(t0)
    db, st = _W['db'], _W['games'].setdefault(g, {'pm': [], 'bk': [], 'pm_id': 0, 'changes': 0, 'changes_research': 0, 'pm_ts': 0, 'changes_ts': 0, 'changes_research_ts': 0})
    c = _W.get('pmc') or {}
    q = lambda n: c.get(n, n)
    rows = db.execute(f'SELECT id, ts_ms, server_ts_ms, outcome, {q("bid")}, {q("ask")}, last, {q("bid_size")}, {q("ask_size")}, {q("bid_depth")}, {q("ask_depth")} '
                      'FROM pm_quotes WHERE match_id = ? AND ts_ms >= ? AND id > ? ORDER BY id', (g, st['pm_ts'], st['pm_id'])).fetchall()
    if rows:
        st['pm'] += [_clean_row(g, r[1:]) for r in rows] if _W.get('clean') else [r[1:] for r in rows]
        st['pm_id'], st['pm_ts'] = rows[-1][0], max(r[1] for r in rows)
        if len(st['pm']) > len(rows) and rows[0][1] < st['pm'][-len(rows) - 1][0]:
            st['pm'].sort(key=lambda r: r[0])
    for table in ('changes', 'changes_research') if _W['research'] else ('changes',):
        rows = db.execute(f"SELECT id, ts_ms, book, outcome, new_price FROM {table} WHERE match_id = ? AND ts_ms >= ? AND id > ? AND market = '1x2' AND book NOT IN ('polymarket', 'kalshi') ORDER BY id", (g, st[table + '_ts'], st[table])).fetchall()
        if rows:
            st['bk'] += [r[1:] for r in rows]
            st[table], st[table + '_ts'] = rows[-1][0], max(r[1] for r in rows)
    out = {'g': g, 'T': T, 'ok': False, 'n_pm': len(st['pm']), 'n_bk': len(st['bk'])}
    try:
        d = FT.at(st['pm'], st['bk'], sport, start_ms, T)
    except Exception as e:                       # one odd game must not stop the bot
        out['err'] = repr(e)[:200]
        d = None
    if d is None:
        home = [r for r in st['pm'] if r[2] == 'home']
        out['why'] = ('error in the inputs' if out.get('err') else 'no Polymarket quotes for the home side' if not home else 'no bookmaker prices on record' if not st['bk']
                      else 'one side of the book is empty' if home[-1][3] is None or home[-1][4] is None else 'under 5 minutes on record, or no bookmaker line with two prices yet')
    if d is not None:
        m = _W['model']
        out.update(ok=True, grid_s=d['grid_s'], books=d['books'], bid=d['bid'], ask=d['ask'], qb=d['qb'], qa=d['qa'], spread_c=d['spread_c'], mid=d['mid'], inplay=d['inplay'], fam30=d['fam30'], lead=d['lead'], age_s=d['age_s'],
                   live_min=d['live_min'], call_buy=m.call(d['row_buy']), call_sell=m.call(d['row_sell']))
    out['took'] = time.time() - t0
    return out


# ------------------------------------------------------------------ the bot
def books_diff(mine, theirs, tokens):
    """How many holdings differ between this bot's lots and the keeper's books ({token: shares} each). A game's two tokens are ONE
    holding, home minus away: one share of each side is a pair that pays $1 whoever wins; this bot books it as closed, the keeper
    keeps both sides until the result (26 Nov 2026: such a pair set off the watchdog's DISAGREE twice)."""
    side = {}
    for tk in tokens.values():
        if tk.get('home_token') and tk.get('away_token'):
            side[tk['home_token']], side[tk['away_token']] = (tk['home_token'], 1.0), (tk['home_token'], -1.0)
    net = collections.defaultdict(float)
    for book, sign in ((mine, 1.0), (theirs, -1.0)):
        for k, v in book.items():
            key, sg = side.get(k, (k, 1.0))
            net[key] += sign * sg * float(v or 0)
    return sum(1 for v in net.values() if abs(v) > 0.1 + 1e-9)    # 28 Nov 2026: 0.05 -> 0.1 share (sales filling a few hundredths short set off the watchdog 4 times in a night for 2-5 cents)


def http_json(url, timeout=20):
    req = urllib.request.Request(url, headers={'User-Agent': 'research-script/1.0', 'Accept': 'application/json'})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read().decode())


def real_check(v):
    """The keeper's /maker reply -> (may this bot run real, why not). Real money needs the collector to answer and its Real
    switch on (only the owner's /realon turns it on)."""
    if not isinstance(v, dict) or v.get('_err'):
        return False, f'THE COLLECTOR DOES NOT ANSWER ({(v or {}).get("_err", "?")})'
    if not v.get('real'):
        return False, 'REAL IS OFF IN THE COLLECTOR'
    return True, ''


def http_post(url, body, timeout=4):
    req = urllib.request.Request(url, data=json.dumps(body).encode(), method='POST', headers={'User-Agent': 'research-script/1.0', 'Content-Type': 'application/json', 'Accept': 'application/json'})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read().decode())


norm = lambda s: ' '.join(re.findall(r'[a-z0-9]+', (s or '').lower()))
sim = lambda a, b: difflib.SequenceMatcher(None, norm(a), norm(b)).ratio()


class Bot:
    def __init__(self, a):
        self.a = a
        os.makedirs(a.data, exist_ok=True)
        cp = os.path.join(a.data, 'config.json')
        self.cfg = dict(DEFAULTS)
        if os.path.exists(cp):
            self.cfg.update(json.load(open(cp)))
        json.dump(self.cfg, open(cp, 'w'), indent=1)
        if self.cfg['mode'] not in ('paper', 'real'):
            raise SystemExit('config.json: mode must be "paper" or "real" (tools/maker/README.md).')
        self.real = self.cfg['mode'] == 'real'
        self.xurl = (self.cfg.get('executor') or a.api).rstrip('/')
        self.x, self.x_ms, self.x_wait, self.x_seq, self.settled_tokens = {}, collections.deque(maxlen=400), 0.0, 0, []
        self.fell_back, keeper_pos = '', None
        self.winding, self.wind_done, self.t_wind = False, False, 0.0
        if self.real:
            try:
                v = http_json(self.xurl + '/maker', 5)
            except Exception as e:
                v = {'_err': repr(e)[:120]}
            ok, why = real_check(v)
            if not ok:
                # 26 Nov 2026: exiting here took ALL the bots of duo.py down (launchd restarted them into the same exit) after
                # every collector restart, which always switches Real off. Real money cannot start without the owner's
                # /realon anyway, so the safe move is paper: the config is set back to paper and the status says why.
                self.real, self.fell_back = False, why
                self.cfg['mode'] = 'paper'
                json.dump(self.cfg, open(cp, 'w'), indent=1)
            else:
                self.x_seq = int(v.get('seq') or 0)        # fills before this start are not ours to book again (state below overrides)
                keeper_pos = v.get('positions') or {}
        self.tag = 'real_' if self.real else ''          # the real ledger never mixes with the paper one
        self.real_entries = set()                          # entry orders that filled for REAL (the real_max_entries count)
        jp = os.path.join(a.data, 'real_journal.jsonl')
        armed = int((v.get('armed_ms') if self.real else 0) or 0)   # 26 Nov 2026: only THIS arming's entries count (all earlier
        if self.real and os.path.exists(jp):                          # runs' entries had capped every later one-trade test at once)
            for line in open(jp, encoding='utf-8', errors='replace'):
                try:
                    j = json.loads(line)
                except Exception:
                    continue
                if j.get('kind') == 'fill' and j.get('real') and j.get('what') == 'entry' and int(j.get('venue_ts') or j.get('t') or 0) >= armed - 5000:
                    self.real_entries.add(j.get('order_id') or f'{j.get("g")}@{j.get("t")}')
        if not os.path.exists(MD.default_path(a.data)) and os.path.exists(os.path.join(HERE, 'model.npz')):
            shutil.copyfile(os.path.join(HERE, 'model.npz'), MD.default_path(a.data))     # the model that ships with the code (export_model.py makes a new one)
        self.model = MD.Model(MD.default_path(a.data))
        self.offset = 0.0
        self.sync_clock()
        self.db = sqlite3.connect('file:' + a.db + '?mode=ro', uri=True, timeout=10)
        if self.cfg.get('clean_book'):
            os.environ['MAKER_CLEAN_BOOK'] = '1'          # the decision workers read the book without our own orders too
        self.pmc = pm_cols(self.db, bool(self.cfg.get('clean_book')))
        self.ex = [cf.ProcessPoolExecutor(max_workers=1, initializer=_init, initargs=(a.db, MD.default_path(a.data))) for _ in range(int(self.cfg['workers']))]
        self.games, self.tob, self.pending = {}, {}, {}
        self.intents, self.hist = {}, collections.defaultdict(lambda: collections.deque(maxlen=40))
        self.trades = queue.Queue()
        self.tokens = json.load(open(os.path.join(a.data, 'tokens.json'))) if os.path.exists(os.path.join(a.data, 'tokens.json')) else {}
        self.tok_miss = {}
        self.gamma_fail = 0.0
        self.asset = {}
        self.stop = False
        self.ws_state = {'up': 0, 'err': '', 'msgs': 0, 'trades': 0, 'buy_above': 0, 'buy_n': 0, 'last': 0}
        self.lat = collections.deque(maxlen=400)
        self.cyc = collections.deque(maxlen=400)
        self.last_err = ''
        self.took = collections.deque(maxlen=400)
        self.counts = collections.Counter()
        sp = os.path.join(a.data, self.tag + 'state.json')
        if os.path.exists(sp):
            st = json.load(open(sp))
            self.x_seq = int(st.get('x_seq', self.x_seq))
            self.cash, self.lots = st['cash'], {int(k): v for k, v in st['lots'].items()}
            self.last_fill = {tuple(json.loads(k)): v for k, v in st.get('last_fill', {}).items()}
            self.started, self.closed_n, self.closed_won, self.closed_pnl = st['started'], st['closed_n'], st['closed_won'], st['closed_pnl']
            self.decided_since = {}
            self.meta = st.get('meta', {})
            self.locked = {int(k): v for k, v in st.get('locked', {}).items()}
            self.pairs = {int(k): v for k, v in st.get('pairs', {}).items()}
        else:
            self.cash, self.lots, self.last_fill = float(self.cfg['wallet']), {}, {}
            self.locked, self.pairs = {}, {}
            self.started, self.closed_n, self.closed_won, self.closed_pnl = self.now(), 0, 0, 0.0
            self.decided_since, self.meta = {}, {}
        self.day_pnl = collections.defaultdict(lambda: [0, 0, 0.0])
        if self.real and keeper_pos is not None:
            self.reconcile_lots(keeper_pos)
        self.pm_id = self.db.execute('SELECT COALESCE(MAX(id), 0) FROM pm_quotes').fetchone()[0]
        self.t_disc = self.t_status = self.t_beat = self.t_clock = self.t_gamma = 0
        self.log(f'{"REAL MONEY" if self.real else "paper"} maker bot: wallet ${self.cash:.2f}, {len(self.lots)} games with open positions; model: {self.model.meta}')
        self.journal('start', cfg=self.cfg, real=self.real, cash=round(self.cash, 4))     # the settings as they ran from here on (simbot.py reads them)
        if self.fell_back:
            self.log(f'REAL WAS ASKED FOR BUT {self.fell_back}: RUNNING ON PAPER (config set back to paper; /realon arms it again)')
            self.journal('fell_back_to_paper', why=self.fell_back)

    # ---- time, files
    def now(self):
        return int(time.time() * 1000 + self.offset)

    def sync_clock(self):
        try:
            self.offset = float(http_json(self.a.api + '/clock', 5).get('offset_ms', 0))
        except Exception:
            pass

    def log(self, s):
        print(f'{dt.datetime.now().strftime("%d %b %H:%M:%S")} {s}', flush=True)

    def journal(self, kind, **kw):
        with open(os.path.join(self.a.data, self.tag + 'journal.jsonl'), 'a', encoding='utf-8') as fh:
            fh.write(json.dumps({'t': self.now(), 'kind': kind, **kw}) + '\n')

    def save(self):
        st = {'cash': self.cash, 'lots': {str(k): v for k, v in self.lots.items() if v}, 'last_fill': {json.dumps(list(k)): v for k, v in self.last_fill.items()}, 'started': self.started,
              'closed_n': self.closed_n, 'closed_won': self.closed_won, 'closed_pnl': self.closed_pnl, 'meta': self.meta, 'x_seq': self.x_seq,
              'locked': {str(k): v for k, v in self.locked.items() if v}, 'pairs': {str(k): v for k, v in self.pairs.items() if v}}
        p = os.path.join(self.a.data, self.tag + 'state.json')
        json.dump(st, open(p + '.tmp', 'w'))
        os.replace(p + '.tmp', p)

    # ---- games
    def discover(self):
        now = self.now()
        q = """SELECT m.id, m.sport, m.home, m.away, m.start_ms, e.book_event_id, e.last_seen_ms, m.league FROM matches m JOIN book_events e ON e.match_id = m.id
               WHERE e.book = 'polymarket' AND m.start_ms IS NOT NULL AND m.start_ms <= ? AND m.start_ms >= ? AND e.last_seen_ms >= ?"""
        seen, looked = set(), 0
        for g, sport, home, away, start, ev, last_seen, league in self.db.execute(q, (now, now - 10 * 3600_000, now - 180_000)).fetchall():
            if sport not in self.cfg['sports']:
                continue
            seen.add(g)
            if g not in self.games:
                tk = self.tokens.get(str(g))
                if not tk:
                    if looked >= 3:                      # a lookup is a web request: a few a pass, the rest in 3 s, so decisions are never held up
                        self.t_disc = time.time() - 27
                        continue
                    looked += 1
                    tk = self.lookup(g, ev, home, away)
                if not tk:
                    continue
                self.games[g] = {'sport': sport, 'home': home, 'away': away, 'start': start, 'title': f'{home} v {away}', 'league': league or '', **tk}
                self.asset[tk['home_token']] = (g, 1)
                self.asset[tk['away_token']] = (g, 0)
                r = self.db.execute("SELECT ts_ms, bid, ask FROM pm_quotes WHERE match_id = ? AND outcome = 'home' ORDER BY ts_ms DESC LIMIT 1", (g,)).fetchone()
                a_ = self.db.execute('SELECT MAX(ts_ms) FROM pm_quotes WHERE match_id = ?', (g,)).fetchone()[0]
                self.tob[g] = {'bid': r[1] if r else None, 'ask': r[2] if r else None, 'ts': r[0] if r else 0, 'any': a_ or 0, 'h': collections.deque(maxlen=200)}
                self.meta[str(g)] = {'title': f'{home} v {away}', 'sport': sport}
        for g in list(self.games):
            if g not in seen and not self.lots.get(g):
                self.drop_intents(g, self.now())
                for t_ in (self.games[g]['home_token'], self.games[g]['away_token']):
                    self.asset.pop(t_, None)
                del self.games[g]
                self.tob.pop(g, None)
        # a game we still hold shares in after a restart: keep it known
        for g in list(self.lots):
            if self.lots[g] and g not in self.games and str(g) in self.tokens:
                r = self.db.execute('SELECT sport, home, away, start_ms, league FROM matches WHERE id = ?', (g,)).fetchone()
                if r:
                    tk = self.tokens[str(g)]
                    self.games[g] = {'sport': r[0], 'home': r[1], 'away': r[2], 'start': r[3], 'title': f'{r[1]} v {r[2]}', 'league': r[4] or '', **tk}
                    q_ = self.db.execute("SELECT ts_ms, bid, ask FROM pm_quotes WHERE match_id = ? AND outcome = 'home' ORDER BY ts_ms DESC LIMIT 1", (g,)).fetchone()
                    self.tob[g] = {'bid': q_[1] if q_ else None, 'ask': q_[2] if q_ else None, 'ts': q_[0] if q_ else 0, 'any': q_[0] if q_ else 0, 'h': collections.deque(maxlen=200)}

    def exit_size(self, p):
        """Shares a sale of the holding p offers: exit_keep_shares less than booked, cut to the hundredth, never under Polymarket's
        smallest order (a holding of exactly 5 is still offered whole, as before)."""
        n, keep = abs(p), float(self.cfg.get('exit_keep_shares') or 0.0)
        if keep <= 0:
            return n
        return max(float(self.cfg['min_order_shares']), int((n - keep) * 100 + 1e-6) / 100)

    def lookup(self, g, ev, home, away):
        if time.time() - self.tok_miss.get(g, 0) < 300 or time.time() - getattr(self, 'gamma_fail', 0.0) < 30:
            return None
        try:
            e = http_json(f'{GAMMA}/events/{ev}', GAMMA_TIMEOUT_S)
            mk = [x for x in e.get('markets', []) if x.get('sportsMarketType') == 'moneyline'] or e.get('markets', [])[:1]
            outs, toks = json.loads(mk[0].get('outcomes') or '[]'), json.loads(mk[0].get('clobTokenIds') or '[]')
            if len(outs) != 2 or len(toks) != 2:
                raise ValueError('not a two-outcome market')
            hi = 0 if sim(outs[0], home) + sim(outs[1], away) >= sim(outs[1], home) + sim(outs[0], away) else 1
            tk = {'home_token': toks[hi], 'away_token': toks[1 - hi], 'condition': mk[0].get('conditionId'), 'event': str(ev)}
            self.tokens[str(g)] = tk
            json.dump(self.tokens, open(os.path.join(self.a.data, 'tokens.json'), 'w'))
            time.sleep(0.15)
            return tk
        except Exception as ex:
            self.tok_miss[g] = time.time()
            if not isinstance(ex, (ValueError, KeyError, IndexError)):
                self.gamma_fail = time.time()            # the service itself is slow or down: no more lookups for 30 s
            self.counts['token lookups failed'] += 1
            self.log(f'no tokens for game {g} ({home} v {away}): {repr(ex)[:120]}')
            return None

    def own_orders_in_book(self):
        """Are real orders of ours in the venue's book now? The real bot in real mode; its paper copy (a follower) while the bot it
        follows is real, so the copy reads the same book the same way (owner's rule 1: paper = real)."""
        return bool(getattr(getattr(self, 'lead', None) or self, 'real', False))

    def mine_at(self, g, s, px, now):
        """29 Nov 2026 (owner: "Get it fucking fixed"): is the best on home side s (1 = bid, -1 = ask) at `px` OUR OWN real order?
        Ours when an order of ours rests there now (funded intent) or rested there within own_ghost_ms (the venue's book shows an
        order a moment after we pull it and the collector stops marking it at once)."""
        it = self.intents.get((g, s))
        if it and it.get('funded') and abs(it['price'] - px) < 1e-9:
            return True
        ghost = float(self.cfg.get('own_ghost_ms', 2000))
        return any(now - t_ <= ghost and abs(p_ - px) < 1e-9 for t_, p_ in getattr(self, 'own_px', {}).get((g, s), ()))

    def poll_quotes(self):
        c = getattr(self, 'pmc', None) or {}
        q = lambda n: c.get(n, n)
        own_col = 'own' if c.get('bid', 'bid') != 'bid' else 'NULL'
        rows = self.db.execute(f'SELECT id, ts_ms, match_id, outcome, {q("bid")}, {q("ask")}, {q("bid_size")}, {q("ask_size")}, {own_col} FROM pm_quotes WHERE id > ? ORDER BY id LIMIT 50000', (self.pm_id,)).fetchall()
        # 29 Nov 2026: with the clean book, a row the collector marked (own = 1) already reads without our orders. A row it did not
        # mark while the venue's book still showed one of ours (the ~0.1 s before a placement is confirmed, the moment after a
        # cancel) would make our own order look like the market again and pull it: the bot corrects those rows from what it knows
        # it has resting (a cent behind ours, as the collector's fallback). Real mode only: paper orders are never in the book.
        guard = bool(self.cfg.get('clean_book')) and bool(getattr(self, 'real', False))
        now_g = self.now() if guard and rows else 0
        if rows:
            self.feed_ts = max(getattr(self, 'feed_ts', 0), rows[-1][1])
        for i, ts, g, o, bid, ask, bsz, asz, own in rows:
            t = self.tob.get(g)
            if t is None:
                continue
            t['any'] = max(t['any'], ts)
            if o == 'home' and guard:          # a level the collector already took out reads below our price, so it is left alone
                if bid is not None and self.mine_at(g, 1, bid, now_g):
                    bid = round(bid - 0.01, 2)
                    self.counts['book: our own bid read out (not yet marked by the collector)'] += 1
                if ask is not None and self.mine_at(g, -1, ask, now_g):
                    ask = round(ask + 0.01, 2)
                    self.counts['book: our own ask read out (not yet marked by the collector)'] += 1
            if o == 'home':
                t['bid'], t['ask'], t['ts'] = bid, ask, ts
                t['bsz'], t['asz'] = bsz, asz
                t['h'].append((ts, bid, ask))
                t.setdefault('hz', collections.deque(maxlen=400)).append((ts, bid, bsz, ask, asz))   # 28 Nov 2026: sizes too (queue_behind)
        if rows:
            self.pm_id = rows[-1][0]

    # ---- intents
    def pos(self, g):
        return sum(l[0] * l[3] for l in self.lots.get(g, []))

    def close_intent(self, key, now):
        it = self.intents.pop(key, None)
        if it:
            it['end'] = now
            self.hist[key].append(it)
            if it['funded'] and not it.get('filled'):
                self.order_action('cancel', it, now)

    def order_action(self, what, it, now):
        """What a real bot would send to Polymarket for this intent, written to orders.jsonl (nothing is sent).
        Selling the home side without holding it = buying the away token at 1 - price; an exit sells the token held."""
        G = self.games.get(it['g'])
        if what in ('place', 'cancel'):        # 28 Nov 2026: our own recent prices (no_self_outbid)
            if not hasattr(self, 'own_px'):
                self.own_px = collections.defaultdict(lambda: collections.deque(maxlen=12))
            self.own_px[(it['g'], it['side'])].append((now, it['price']))
        if what == 'place':
            if not G:
                return
            home = (self.pos(it['g']) > 0) if it['kind'] == 'exit' else (it['side'] > 0)
            it['order'] = {'game': it['g'], 'title': G['title'], 'token': G['home_token' if home else 'away_token'], 'side': 'SELL' if it['kind'] == 'exit' else 'BUY',
                           'price': round(it['price'] if home else 1 - it['price'], 2), 'size': it['size'], 'post_only': True, 'kind': it['kind'],
                           'other': G['away_token' if home else 'home_token']}     # 27 Nov 2026: the keeper counts a pair net in its per-token cap
        if not it.get('order'):
            return
        self.counts[f'orders a real bot would have sent: {what}'] += 1
        with open(os.path.join(self.a.data, self.tag + 'orders.jsonl'), 'a', encoding='utf-8') as fh:
            fh.write(json.dumps({'t': now, 'do': what, 'as_of': it.get('as_of'), **it['order']}) + '\n')     # as_of = the data the decision was made on (real_report.py times it)

    def drop_intents(self, g, now):
        for s in (1, -1):
            it = self.intents.get((g, s))
            if it:
                why = self.why_not_eligible(g, now)
                if self.soft_wait((g, s), it, why, now):
                    self.counts[f'{it["kind"]} kept: not eligible for under soft_pull_ms ({why.split(",")[0]})'] += 1
                    continue
                if it['kind'] == 'entry':
                    self.counts['entry pulled: game not eligible (' + why + ')'] += 1
            self.close_intent((g, s), now)

    def soft_wait(self, key, it, reason, now):
        """29 Nov 2026 (owner: "Get it fucking fixed"; real run: orders pulled for a call a hair under the line or a spread a cent
        narrow, and put back at the same price the next second): a RESTING order goes for a soft reason (the model's call, the
        spread, a quiet book) only once that reason has lasted soft_pull_ms in a row (as reprice_down_ms does for a lower price).
        Hard reasons go at once. True = keep it for now. Off when soft_pull_ms is 0 (as before)."""
        c = self.rules(now)
        ms = float(c.get('soft_pull_ms') or 0)
        if not ms or not it or not it.get('funded') or self.hard_reason(reason or ''):
            return False
        if not hasattr(self, 'soft_since'):
            self.soft_since = {}
        st = self.soft_since.get(key)
        if st is None or now - st[1] > 2000:          # a wish last seen over 2 s ago is stale: the wait starts again
            self.soft_since[key] = [now, now]
            return True
        st[1] = now
        return now - st[0] < ms

    def rules(self, now):
        """28 Nov 2026 (owner: "Update the paper / real bot to be MK1"): the rules in force at `now` (ms, local clock): the config,
        with 'evening_rules' {"from_h": 20, "to_h": 24, "set": {...}} laid over it inside those hours (a window may wrap midnight).
        MK1 = F5's rules at double size, FHX's rules from 20:00 to midnight. Only strategy settings belong in "set"."""
        ev = self.cfg.get('evening_rules')
        if not ev:
            return self.cfg
        # 29 Nov 2026 (owner: replays must take minutes): the local hour, looked up once a minute (a replay asked the clock 26 M
        # times in 3 hours of data); an hour always starts on a whole minute, so the answer is the same
        m = int(now // 60000)
        if getattr(self, '_h_min', None) != m:
            self._h_min, self._h_val = m, time.localtime(now / 1000).tm_hour
        h = self._h_val
        a, b = int(ev.get('from_h', 20)), int(ev.get('to_h', 24))
        if not ((a <= h < b) if a < b else (h >= a or h < b)):
            return self.cfg
        if getattr(self, '_ev_src', None) is not self.cfg:
            self._ev_cfg, self._ev_src = dict(self.cfg, **(ev.get('set') or {})), self.cfg
        return self._ev_cfg

    def why_not_eligible(self, g, now):
        t, G, c = self.tob.get(g), self.games.get(g, {}), self.rules(now)
        if not t or t['bid'] is None or t['ask'] is None:
            return 'no book'
        if now - t['any'] > c['max_age_s'] * 1000 and not self.quiet_ok(g, now, c):
            return 'book older than max_age_s'
        if now < G.get('start', 0):
            return 'not started'
        mid = (t['bid'] + t['ask']) / 2
        if not (c['price_lo'] <= mid <= c['price_hi']):
            return 'price outside 10-90c'
        return f'spread {(t["ask"] - t["bid"]) * 100:.0f}c, under {c["min_spread_c"]}c'

    def on_decision(self, r):
        g, now = r['g'], self.now()
        c = self.rules(now)
        self.took.append(r['took'])
        if g not in self.games:
            return
        want, why, why_all = {}, {}, ''                      # why: the reason an entry is NOT wanted (counted when a resting one is pulled)
        self.counts['decisions'] += 1
        self.wind_tick(now)
        if r.get('err'):
            self.counts['decision errors'] += 1
            self.last_err = r['err']
        if not r['ok']:
            self.counts['no decision: ' + r.get('why', '?')] += 1
            why_all = 'no decision: ' + r.get('why', '?')
        elif r['grid_s'] < c['min_history_s']:
            self.counts[f'no decision: under {c["min_history_s"] // 60} min of this game on record'] += 1
            why_all = 'no decision: short history'
        elif r['books'] < 1:
            self.counts['no decision: no bookmaker line now'] += 1
            why_all = 'no bookmaker line now'
        elif not (r['inplay'] and r['age_s'] <= c['max_age_s'] and c['price_lo'] <= r['mid'] <= c['price_hi']):
            why_all = 'not in play' if not r['inplay'] else 'book older than max_age_s' if r['age_s'] > c['max_age_s'] else 'price outside 10-90c'
        if r['ok'] and not why_all and r['grid_s'] >= c['min_history_s'] and r['books'] >= 1:
            p, sp, fam = self.pos(g), r['spread_c'], r['fam30']
            dust = abs(p) < c['min_order_shares'] - 1e-9       # Polymarket takes no order under 5 shares: a smaller holding cannot be offered; it waits for the result or is netted by a later entry
            if not dust:
                s = -1 if p > 0 else 1
                sp_x, oldx = sp, self.intents.get((g, s))
                if c.get('hold_entries') and oldx and oldx['kind'] == 'exit' and abs((r['bid'] if s > 0 else r['ask']) - oldx['price']) < 1e-9:
                    sp_x = sp + 1.0        # 26 Nov 2026 (second real run): the best on our side IS our own exit: the market's spread is a cent wider
                age_x = (now - self.lots[g][0][2]) / 1000 if self.lots.get(g) else 0.0       # the oldest lot's age (s)
                old_join = bool(c.get('exit_join_after_s')) and age_x >= c['exit_join_after_s']
                x_call = r['call_buy'] if s > 0 else r['call_sell']
                cash = None
                if getattr(self, 'winding', False) and self.lots.get(g) and r.get('bid') is not None and r.get('ask') is not None:
                    ls = [l for l in self.lots[g] if l[3] == (1 if p > 0 else -1)]
                    n_ = sum(l[0] for l in ls)
                    if n_ > 1e-9:
                        avg = sum(l[0] * l[1] for l in ls) / n_
                        if s < 0:      # holding home: the quickest resting sale is a cent above the best bid (in a 1c spread: join the ask)
                            cash = round(r['bid'] + 0.01, 2) if sp >= 2 - 1e-6 else r['ask']
                            cash = cash if cash >= avg + 0.01 - 1e-9 else None
                        else:          # holding away: buy home back a cent under the best ask (in a 1c spread: join the bid)
                            cash = round(r['ask'] - 0.01, 2) if sp >= 2 - 1e-6 else r['bid']
                            cash = cash if cash <= avg - 0.01 + 1e-9 else None
                if cash is not None:   # winding down and ahead: cash out now, whatever the model says
                    want[s] = dict(kind='exit', price=cash, size=self.exit_size(p), call=x_call)
                    self.counts['winding down: a lot ahead offered at once'] += 1
                elif (sp_x >= c['exit_min_spread_c'] - 1e-6 or (old_join and sp_x >= 1.0 - 1e-6)) and (not c['smart_exit'] or s * fam >= 0) \
                        and (c.get('exit_min_call_c') is None or x_call > float(c['exit_min_call_c'])):
                    px_x = self.quote_price(g, s, r, now)
                    if (c.get('exit_join_tight') or old_join) and sp < 2.0 - 1e-6:          # a cent inside a 1c spread would trade at once: join the best instead
                        px_x = r['bid'] if s > 0 else r['ask']
                    elif c.get('exit_deep_after_s') and age_x >= c['exit_deep_after_s'] and sp >= 3.0 - 1e-6:
                        px_x = round(px_x + s * 0.01, 2)          # a lot that has not sold: 2c inside (still a cent off the other side)
                    elif c.get('exit_deep_min_call_c') is not None and x_call > float(c['exit_deep_min_call_c']) and sp >= 3.0 - 1e-6:
                        px_x = round(px_x + s * 0.01, 2)          # the model likes this sale: 2c inside, to be filled sooner
                    want[s] = dict(kind='exit', price=px_x, size=self.exit_size(p), call=r['call_buy'] if s > 0 else r['call_sell'])
            late = (c.get('late_cutoff_min') or {}).get(self.games[g]['sport'])
            blk = (c.get('no_entry_leagues') or {}).get(self.games[g]['sport']) or []
            if getattr(self, 'winding', False):
                self.counts['no entry: winding down'] += 1
                why_all = 'winding down'
            elif blk and any(b in (self.games[g].get('league') or '') for b in blk):
                self.counts['no entry: league blocked'] += 1
                why_all = 'league blocked'
            elif self.real_cap_hit():
                self.counts['no entry: the real entry cap is reached'] += 1
                why_all = 'real entry cap'
            elif late is not None and r.get('live_min', 0) > late:
                self.counts['no entry: late in the game'] += 1
                why_all = 'late in the game'
            elif (early := (c.get('early_cutoff_min') or {}).get(self.games[g]['sport'])) is not None and r.get('live_min', 0) < early:
                self.counts['no entry: early in the game'] += 1
                why_all = 'early in the game'
            elif sp < c['min_spread_c'] - 1e-6 and not (c.get('narrow_spread_c') and sp >= float(c['narrow_spread_c']) - 1e-6):
                why_all = f'spread under {c["min_spread_c"]}c ({sp:.0f}c)'
            else:
                for s, call in ((1, r['call_buy']), (-1, r['call_sell'])):
                    if s in want or (not dust and np.sign(p) == -s):
                        why[s] = 'holding: exit or other side'
                        continue
                    if s * fam < 0:
                        why[s] = 'bookmakers moved against'
                        continue
                    line = c.get('min_call_c', 0.0)
                    if sp < c['min_spread_c'] - 1e-6:          # a narrow spread (narrow_spread_c): a higher line
                        line = max(line, float(c.get('narrow_min_call_c', 1.5)))
                    if not (call > line):
                        why[s] = 'call at or under the line'
                        continue
                    jr = c.get('jump_risk')
                    if jr:                                    # 29 Nov 2026 (owner: "implement it in any way that doesn't lose me money")
                        px = r['qb'] if s > 0 else 1 - r['qa']          # the price of the token we would buy
                        G = self.games.get(g) or {}
                        live = (now - G['start']) / 60000 if G.get('start') else 60.0     # as in the fit: no start on record = 60 min
                        risk = self.jump_risk(jr, G.get('sport'), live, float(r['spread_c']), float(r.get('fam30') or 0.0), px)
                        if risk >= float(jr.get('skip_above', 1.0)):
                            why[s] = 'jump risk'
                            self.counts['no entry: jump risk'] += 1
                            continue
                    size = c['base_shares'] * (c['strong_mult'] if call >= self.model.c0 else 1)
                    if c.get('size_tiers'):              # 28 Nov 2026 test (owner: "a dynamic stake based on confidence"): [[from_call_c, shares], ...]
                        size = next((float(sh) for fr, sh in sorted(c['size_tiers'], reverse=True) if call >= float(fr)), size)
                    if c.get('fam_shares') and s * fam > 0:
                        size = float(c['fam_shares'])
                    if c.get('deep_shares'):              # 27 Nov 2026 test: the bigger size only where the book is deep (and the call strong)
                        tb = self.tob.get(g) or {}
                        depth = float(tb.get('bsz') or 0.0) + float(tb.get('asz') or 0.0)
                        if depth >= float(c.get('deep_min_shares', 100)) and call > float(c.get('deep_min_call_c', 0.0)):
                            size = float(c['deep_shares'])
                    if abs(p + s * size) > max(c['base_shares'] * c['cap_orders'], size) + 2 * float(c.get('exit_keep_shares') or 0.0) + 1e-9:   # the hundredths a sale left never block the next entry
                        why[s] = 'position cap'
                        continue
                    want[s] = dict(kind='entry', price=self.quote_price(g, s, r, now), size=float(size), call=call)
        for s in (1, -1):
            key, w = (g, s), want.get(s)
            old = self.intents.get(key)
            if w is not None and (self.real or c.get('paper_throttle_as_real')) and now - self.last_fill.get(key, -1e18) < c['throttle_s'] * 1000:
                w = None
            # 29 Nov 2026 (owner: "Get it fucking fixed"; real run: 141 of 149 orders pulled and put back at the same price had
            # been the best on their side, i.e. the decision read OUR OWN order as the market): with the clean book in real mode, a
            # decision whose book still shows our resting order at the best on its side (a row the collector had not marked yet)
            # never pulls or re-prices it for a soft reason; hard reasons (game over, wind-down, bookmakers against, ...) still do.
            best_s = r.get('bid') if s > 0 else r.get('ask')
            if c.get('clean_book') and self.own_orders_in_book() and old and old.get('funded') and best_s is not None and self.mine_at(g, s, best_s, now):
                if old['kind'] == 'exit':
                    p_ = self.pos(g)            # an exit stays only while its lot is still held (5+ shares, the side it sells)
                    soft = (not why_all and not (c['smart_exit'] and s * (r.get('fam30') or 0) < 0)
                            and abs(p_) >= c['min_order_shares'] - 1e-9 and s == (-1 if p_ > 0 else 1))
                else:
                    soft = not self.hard_reason(why.get(s) or why_all or 'real throttle')
                if (w is None and soft) or (w is not None and w['kind'] == old['kind']):
                    old['seen'], old['as_of'] = now, r['T']
                    self.counts[f'{old["kind"]} kept: the decision read our own order in the book'] += 1
                    continue
            if w is not None:
                getattr(self, 'soft_since', {}).pop(key, None)
            if w is None:
                if old and old['kind'] == 'entry':
                    reason = why.get(s) or why_all or 'real throttle'
                    if self.hold_decision_ok(r, s, old, reason, now):
                        old['seen'], old['as_of'] = now, r['T']
                        self.counts['entry kept (hold): ' + reason] += 1
                        getattr(self, 'soft_since', {}).pop(key, None)
                        continue
                    if self.soft_wait(key, old, reason, now):
                        old['seen'], old['as_of'] = now, r['T']
                        self.counts['entry kept: under soft_pull_ms (' + reason.split(' (')[0] + ')'] += 1
                        continue
                    self.counts['entry pulled: ' + reason] += 1
                elif old and old['kind'] == 'exit':
                    p_ = self.pos(g)
                    held = abs(p_) >= c['min_order_shares'] - 1e-9 and s == (-1 if p_ > 0 else 1)
                    reason = why_all or ('bookmakers moved against' if c['smart_exit'] and s * (r.get('fam30') or 0) < 0 else 'exit not offered')
                    if held and self.soft_wait(key, old, reason, now):
                        old['seen'], old['as_of'] = now, r['T']
                        self.counts['exit kept: under soft_pull_ms (' + reason.split(' (')[0] + ')'] += 1
                        continue
                self.close_intent(key, now)
                continue
            if (c.get('hold_entries') and old and old['kind'] == w['kind'] and abs(old['size'] - w['size']) < 1e-9
                    and s * (w['price'] - old['price']) > 1e-9 and abs((r['bid'] if s > 0 else r['ask']) - old['price']) < 1e-9):
                old['seen'], old['as_of'], old['call'] = now, r['T'], w['call']       # the best IS our price: no chasing (entries, and exits since the second real run)
                self.counts[f'{old["kind"]} kept (hold): the best is at our price'] += 1
                continue
            if old and old['kind'] == w['kind'] and abs(old['price'] - w['price']) < 1e-9 and abs(old['size'] - w['size']) < 1e-9:
                old['seen'], old['as_of'], old['call'] = now, r['T'], w['call']
                getattr(self, 'reprice_wait', {}).pop(key, None)
                continue
            # 28 Nov 2026 (the clean book, part 2): a flickering book (Hokori: another trader's 5 shares on and off many times a
            # second) moved our price back and forth. A resting order is re-priced only once the new price has been wanted for
            # reprice_up_ms (to beat a better price) / reprice_down_ms (to come back down) in a row; meanwhile it stays.
            if not self.reprice_now(key, s, old, w, now, c):
                old['seen'], old['as_of'] = now, r['T']
                continue
            if old and old['kind'] == 'entry':
                self.counts['entry pulled: ' + ('re-priced 1c' if w['kind'] == 'entry' and abs(abs(old['price'] - w['price']) - 0.01) < 1e-6 else 're-priced 2c+' if w['kind'] == 'entry' else 'became an exit')] += 1
            self.close_intent(key, now)
            self.intents[key] = dict(g=g, side=s, ready=now, seen=now, as_of=r['T'], end=None, funded=False, rest=None, spread_c=r['spread_c'], fam30=r['fam30'], bid=r['bid'], ask=r['ask'], **w)
            self.lat.append(now - r['T'])
            self.counts['intents made'] += 1

    def fund(self, now):
        ttl = self.cfg['intent_ttl_s'] * 1000
        for key in [k for k, it in self.intents.items() if now - it['seen'] > ttl]:
            self.close_intent(key, now)
            self.counts['intents timed out'] += 1
        order = sorted(self.intents.values(), key=lambda it: (0 if it['kind'] == 'exit' else 1, -it['spread_c'], it['size'] * (it['price'] if it['side'] > 0 else 1 - it['price'])))
        free = self.cash
        for it in order:
            need = 0.0 if it['kind'] == 'exit' else it['size'] * (it['price'] if it['side'] > 0 else 1 - it['price'])
            ok = need <= free + 1e-9
            if ok:
                free -= need
                if not it['funded']:
                    if not self.real and it['kind'] == 'entry' and self.cfg.get('keeper_max_position_shares'):
                        p_, pr_ = self.pos(it['g']), self.pairs.get(it['g'], 0.0)
                        held_tok = (0.0 if self.cfg.get('keeper_cap_net', True) else pr_) + (max(p_, 0.0) if it['side'] > 0 else max(-p_, 0.0))   # the keeper counts a pair net since 27 Nov
                        if held_tok + it['size'] > float(self.cfg['keeper_max_position_shares']) + 1e-9:
                            self.counts['placements refused: over the per-token cap (as the keeper does)'] += 1
                            continue
                    if not self.real and self.cfg.get('paper_like_real'):
                        t = self.tob.get(it['g'])
                        if t and t['bid'] is not None and t['ask'] is not None and ((it['side'] > 0 and it['price'] >= t['ask'] - 1e-9) or (it['side'] < 0 and it['price'] <= t['bid'] + 1e-9)):
                            self.counts['placements refused: would have traded at once (as the keeper does)'] += 1
                            continue
                    it['funded'], it['rest'] = True, now
                    it['ahead'] = 0.0
                    if not self.real and self.cfg.get('queue_ahead'):
                        t = self.tob.get(it['g'])
                        if t and it['side'] > 0 and t['bid'] is not None and abs(t['bid'] - it['price']) < 1e-9:
                            it['ahead'] = float(t.get('bsz') or 0.0)          # we bid where others already bid: they are first
                        elif t and it['side'] < 0 and t['ask'] is not None and abs(t['ask'] - it['price']) < 1e-9:
                            it['ahead'] = float(t.get('asz') or 0.0)
                        elif t and self.cfg.get('queue_behind') and ((it['side'] > 0 and t['bid'] is not None and t['bid'] > it['price'] + 1e-9)
                                                                     or (it['side'] < 0 and t['ask'] is not None and t['ask'] < it['price'] - 1e-9)):
                            # 28 Nov 2026 (real vs paper, 12 paper-only fills +$10.75): we join BEHIND the best, at a level the top-of-book
                            # recording cannot see; others are often already there (ZOTIX 80c: 255 shares; Grand Rapids 8c: 17-20).
                            # Unknown until that level shows as the best: then its displayed size counts as ahead of us.
                            it['ahead'] = None
                    if not self.real and self.cfg.get('paper_like_real') and it['kind'] == 'exit':
                        lf = self.last_fill.get((it['g'], -it['side']), -1e18)
                        if self.cfg.get('exit_settle_ms') is not None:          # as real: too soon = refused, the keeper retries later
                            if now < lf + float(self.cfg['exit_settle_ms']):
                                rt = float(self.cfg.get('exit_retry_ms', 5000))          # the keeper tries again every rt until the shares are there
                                it['rest'] = now + rt * max(1, math.ceil((lf + float(self.cfg['exit_settle_ms']) - now) / rt))
                                self.counts['sales refused: the shares not in the wallet yet (as real; retried)'] += 1
                        else:
                            it['rest'] = max(now, lf + float(self.cfg.get('exit_after_fill_ms', 0)))   # the shares reach the wallet first
                    self.order_action('place', it, now)
            elif it['funded']:
                self.order_action('cancel', it, now)
                it['funded'], it['rest'] = False, None
                self.counts['intents unfunded'] += 1

    # ---- fills
    def apply(self, g, s, sh, px, t, how, kind=None):
        dq, rem = self.lots.setdefault(g, []), sh
        while rem > 1e-9 and dq and dq[0][3] == -s:
            lot = dq[0]
            c_ = min(rem, lot[0])
            pnl = (px - lot[1]) * c_ if lot[3] > 0 else (lot[1] - px) * c_
            self.cash += c_ * px if s < 0 else c_ * (1 - px)
            if kind == 'entry' and not self.real and self.cfg.get('pair_cash_lock'):
                # real BUYS the other token here (an entry never sells): both tokens stay in the account until the result,
                # so the pair's dollar a share is not cash before then (the trade's result is the same)
                self.cash -= c_
                self.locked[g] = self.locked.get(g, 0.0) + c_
                self.pairs[g] = self.pairs.get(g, 0.0) + c_
            self.close_trade(g, pnl, c_, t - lot[2], how, lot[1], px, lot[3])
            lot[0] -= c_
            rem -= c_
            if lot[0] <= 1e-9:
                dq.pop(0)
        if rem > 1e-9:
            self.cash -= rem * px if s > 0 else rem * (1 - px)
            dq.append([rem, px, t, s])

    def close_trade(self, g, pnl, sh, held_ms, how, p_in, p_out, side):
        self.closed_n += 1
        self.closed_won += pnl > 1e-9
        self.closed_pnl += pnl
        d = self.day_pnl[dt.datetime.now().strftime('%d %b')]
        d[0] += 1
        d[1] += pnl > 1e-9
        d[2] += pnl
        self.journal('close', g=g, title=self.meta.get(str(g), {}).get('title'), pnl=round(pnl, 4), shares=sh, held_s=round(held_ms / 1000), how=how, side=side, p_in=p_in, p_out=p_out)

    def on_trade(self, tr):
        tau, g, taker, p, size = tr
        self.ws_state['trades'] += 1
        t = self.tob.get(g)
        if t and t['bid'] is not None and t['ask'] is not None and taker > 0:
            self.ws_state['buy_n'] += 1
            self.ws_state['buy_above'] += p >= (t['bid'] + t['ask']) / 2 - 1e-9
        if self.real:
            return                                       # real fills come from the collector, never from a guess
        s = -taker
        key = (g, s)
        d = self.cfg['order_delay_ms']
        dp = float(self.cfg.get('place_delay_ms') if self.cfg.get('place_delay_ms') is not None else d)    # 27 Nov 2026: a new order reaches
        dc = float(self.cfg.get('cancel_delay_ms') if self.cfg.get('cancel_delay_ms') is not None else d)  # Polymarket faster than a pull does (real run 7)
        it = self.intents.get(key)
        if not (it and it['funded'] and it['rest'] is not None and it['rest'] + dp <= tau):
            it = next((h for h in reversed(self.hist[key]) if h['funded'] and h['rest'] is not None and h['rest'] + dp <= tau < h['end'] + dc and not h.get('filled')), None)
        if it is None:
            return
        tol = float(self.cfg.get('fill_tol_c', 0.0)) / 100
        if not ((p <= it['price'] + tol + 1e-9) if s > 0 else (p >= it['price'] - tol - 1e-9)):
            return
        if not self.cfg.get('paper_throttle_as_real') and tau - self.last_fill.get(key, -1e18) < self.cfg['throttle_s'] * 1000:
            self.counts['fills skipped (one a minute)'] += 1      # (as real: no new order within the minute instead; a resting one fills)
            return
        through = (p < it['price'] - 1e-9) if s > 0 else (p > it['price'] + 1e-9)
        if not through and 'ahead' in it and it['ahead'] is None:
            # queue_behind: the first book row after we joined where our level is the best -> its size is ahead of us
            lvl = next((bs if s > 0 else as_ for ts, b, bs, a_, as_ in (t.get('hz') or ()) if it['rest'] <= ts < tau
                        and ((b is not None and abs(b - it['price']) < 1e-9) if s > 0 else (a_ is not None and abs(a_ - it['price']) < 1e-9))), None) if t else None
            it['ahead'] = float(lvl) if lvl is not None else float('inf')
            self.counts['queue behind the best: ' + ('resolved from the book' if lvl is not None else 'never seen as the best: no fill')] += 1
        if not through and (it.get('ahead') or 0.0) > 1e-9:       # the queue ahead of us takes this trade first
            eat = min(it['ahead'], size)
            it['ahead'] -= eat
            size -= eat
            if size <= 1e-9:
                self.counts['trades at our price taken by the queue ahead'] += 1
                return
        left = it['size'] - it.get('got', 0.0)
        sh = min(left, size)
        touch = next(((b, a_) for ts, b, a_ in reversed(t['h']) if ts <= tau - 1000), (it['bid'], it['ask'])) if t else (it['bid'], it['ask'])
        inside = None if touch[0] is None or touch[1] is None else round(((p - touch[0]) if s > 0 else (touch[1] - p)) * 100, 2)
        self.apply(g, s, sh, it['price'], tau, 'exit fill', kind=it['kind'])
        self.last_fill[key] = tau
        it['got'] = it.get('got', 0.0) + sh
        if self.cfg.get('paper_partial_rest') and it['size'] - it['got'] > 1e-6:
            # 28 Nov 2026: as real, a part-filled order keeps resting for the rest of its shares until the bot's own next decision
            # pulls it (the keeper keeps it while the bot asks for it); it is not ended at its first fill
            self.counts[f'{it["kind"]} part fills (order rests on)'] += 1
        else:
            it['filled'] = True
            if self.intents.get(key) is it:
                self.close_intent(key, tau)
        self.counts[f'{it["kind"]} fills'] += 1
        self.journal('fill', g=g, title=self.games[g]['title'] if g in self.games else None, sport=self.games[g]['sport'] if g in self.games else None, what=it['kind'], side='buy' if s > 0 else 'sell',
                     price=it['price'], shares=sh, call=round(it['call'], 3), spread_c=round(it['spread_c'], 2), fam30=it['fam30'], decided_ms_before=tau - it['as_of'], resting_ms=tau - it['rest'],
                     trade={'price': p, 'size': size, 'ts': tau}, trade_inside_our_recorded_quote_c=inside, cash=round(self.cash, 2))
        self.log(f'FILL {it["kind"]} {"buy" if s > 0 else "sell"} {sh:g} @ {it["price"] * 100:.0f}c  {self.games[g]["title"] if g in self.games else g}  (call {it["call"]:+.2f}c, spread {it["spread_c"]:.0f}c)  cash ${self.cash:.2f}')

    # ---- results
    def settle(self, now):
        for g in [g for g, l in self.lots.items() if l] + [g for g in self.locked if self.locked[g] > 1e-9 and not self.lots.get(g)]:
            t = self.tob.get(g)
            res = None
            if t:
                if (t['bid'] is not None and t['bid'] >= 0.97) or (t['ask'] is None and t['bid'] is not None and t['bid'] >= 0.9):
                    res = 1.0
                elif (t['ask'] is not None and t['ask'] <= 0.03) or (t['bid'] is None and t['ask'] is not None and t['ask'] <= 0.1):
                    res = 0.0
            if res is None:
                self.decided_since.pop(g, None)
                if (not t or now - t['any'] > 1800_000) and time.time() - self.t_gamma > 600 and str(g) in self.tokens:
                    self.t_gamma = time.time()
                    res = self.official(g)
                    if res is None:
                        continue
                else:
                    continue
            else:
                first = self.decided_since.setdefault(g, (now, res))
                if first[1] != res:
                    self.decided_since[g] = (now, res)
                    continue
                if now - first[0] < 300_000 and now - t['any'] < 900_000:
                    continue
            for sh, px, t0, s in self.lots.get(g, []):
                self.cash += sh * res if s > 0 else sh * (1 - res)
                self.close_trade(g, (res - px) * sh if s > 0 else (px - res) * sh, sh, now - t0, 'result', px, res, s)
            self.lots[g] = []
            if self.locked.get(g):                          # the pairs pay a dollar a share at the result
                self.cash += self.locked.pop(g)
                self.pairs.pop(g, None)
            if self.real and str(g) in self.tokens:        # the collector's books drop these shares too
                self.settled_tokens += [self.tokens[str(g)]['home_token'], self.tokens[str(g)]['away_token']]
            self.log(f'RESULT {self.meta.get(str(g), {}).get("title", g)}: home {"won" if res else "lost"}; cash ${self.cash:.2f}')
            self.journal('result', g=g, home_won=res, cash=round(self.cash, 2))

    # ---- the collector's order keeper
    def sync_executor(self, now):
        """Hand the collector the whole set of orders we want resting (src/maker.rs). On paper with `mirror` this is a
        rehearsal: it keeps a pretend table and sends nothing. In real mode it keeps exactly this set on Polymarket
        and the fills it read from the venue come back here. (duo.py sends the same message from a thread instead, so
        a slow keeper never holds up the loop: sync_body / sync_apply.)"""
        body = self.sync_body()
        if body is None:
            return
        t0 = time.time()
        try:
            r = http_post(self.xurl + '/maker/sync', body, 4)
        except Exception as e:
            return self.sync_apply(None, 0.0, e)
        self.sync_apply(r, (time.time() - t0) * 1000)

    def sync_body(self):
        """The message for the keeper now, or None when nothing is handed over. throttle_ms: the keeper places nothing on a
        side of a game within this long of its last fill there: paper's "one fill a side a game a minute" (26 Nov 2026)."""
        if not (self.real or self.cfg['mirror']) or (not self.real and time.time() < self.x_wait):
            return None
        orders = [{'key': f'{g}:{s}', **{k: it['order'][k] for k in ('token', 'side', 'price', 'size', 'game', 'kind', 'title')}, 'other': it['order'].get('other', '')}
                  for (g, s), it in self.intents.items() if it['funded'] and it.get('order')]
        return {'mode': 'real' if self.real else 'paper', 'orders': orders, 'since': self.x_seq, 'settled': self.settled_tokens[:50],
                'throttle_ms': int(float(self.cfg.get('throttle_s', 60)) * 1000)}

    def sync_apply(self, r, took_ms, err=None):
        """The keeper's reply (or the error of the call): counts, refusals, and in real mode the fills it read."""
        if err is not None:
            self.counts['order keeper: calls failed'] += 1
            self.x = {'err': repr(err)[:160], 't': time.time()}
            if not self.real:
                self.x_wait = time.time() + 30                # a rehearsal must never slow the bot: try again in 30 s
            return
        self.x_ms.append(took_ms)
        self.x = {'r': r, 't': time.time(), 'err': '' if r.get('ok') else str(r.get('error'))[:200]}
        if not r.get('ok'):
            self.counts['order keeper: syncs refused'] += 1
            return
        self.settled_tokens = self.settled_tokens[50:]
        for x in r.get('refused', []):
            why = x.get('why', '')
            self.counts['order keeper refused: ' + ('the price moved through ours first' if 'crosses' in why else re.sub(r'[0-9][0-9.,]*', 'N', why)[:70])] += 1
        if self.real:
            for f in r.get('fills', []):
                if int(f['seq']) > self.x_seq:
                    self.x_seq = int(f['seq'])
                    try:
                        self.on_real_fill(f)
                    except Exception as e:
                        self.counts['real fills not booked'] += 1
                        self.log(f'A REAL FILL COULD NOT BE BOOKED ({e!r}): {f}')
                    self.save()

    def reconcile_lots(self, keeper_pos):
        """The bot's real holdings cut to what the keeper holds (the keeper follows the account: shares sold by hand on
        polymarket.com, or settled, leave its books). Only ever lowers, oldest lots first. The proceeds of shares sold
        outside the bot never reach its cash count: it only forgets them."""
        for g in list(self.lots):
            tk = self.tokens.get(str(g))
            if not tk:
                continue
            for s in (1, -1):
                token = tk['home_token'] if s > 0 else tk['away_token']
                mine = sum(l[0] for l in self.lots[g] if l[3] == s)
                have = float((keeper_pos.get(token) or {}).get('shares', 0.0))
                if mine <= have + 0.01:
                    continue
                cut = mine - have
                for l in [l for l in self.lots[g] if l[3] == s]:
                    take = min(l[0], cut)
                    l[0] -= take
                    cut -= take
                    if cut <= 1e-9:
                        break
                self.lots[g] = [l for l in self.lots[g] if l[0] > 1e-9]
                self.counts['real lots cut to the account'] += 1
                self.journal('reconcile', g=g, side=s, before=round(mine, 4), after=round(have, 4))
                self.log(f'RECONCILE {self.meta.get(str(g), {}).get("title", g)}: the account holds {have:g} where the bot counted {mine:g} ({"home" if s > 0 else "away"} token): cut')
            if not self.lots[g]:
                del self.lots[g]

    def real_cap_hit(self):
        cap = int(self.cfg.get('real_max_entries') or 0)
        return bool(self.real and cap > 0 and len(getattr(self, 'real_entries', ())) >= cap)

    def on_real_fill(self, f):
        g = int(f['key'].split('#')[0].split(':')[0])
        tk = self.tokens.get(str(g))
        if not tk or f['token'] not in (tk['home_token'], tk['away_token']):
            raise ValueError('a fill for a game or token this bot does not know')
        home = f['token'] == tk['home_token']
        s = (1 if f['buy'] else -1) * (1 if home else -1)           # in home terms: buying the away token = selling home
        px, sh, t = (f['price'] if home else 1 - f['price']), float(f['shares']), int(f['ts_ms'])
        self.apply(g, s, sh, px, t, 'exit fill')
        self.last_fill[(g, s)] = t
        self.counts[f'{f.get("kind") or "?"} fills'] += 1
        title = self.meta.get(str(g), {}).get('title', g)
        self.journal('fill', real=True, g=g, title=title, what=f.get('kind'), side='buy' if s > 0 else 'sell', price=px, shares=sh, order_id=f.get('order_id'), venue_ts=t,
                     venue={'token': f['token'], 'side': 'BUY' if f['buy'] else 'SELL', 'price': f['price']}, cash=round(self.cash, 2))
        self.log(f'REAL FILL {f.get("kind")} {"buy" if s > 0 else "sell"} {sh:g} @ {px * 100:.0f}c  {title}  cash ${self.cash:.2f}')
        if f.get('kind') == 'entry':
            was = self.real_cap_hit()
            self.__dict__.setdefault('real_entries', set()).add(f.get('order_id') or f'{g}@{t}')
            if self.real_cap_hit() and not was:              # the cap is reached now: pull every entry order at once
                now = self.now()
                for key in [k for k, it in self.intents.items() if it['kind'] == 'entry']:
                    self.close_intent(key, now)
                self.log(f'REAL ENTRY CAP REACHED: {len(self.real_entries)} entries filled (cap {self.cfg["real_max_entries"]}); no new entries, exits go on')
                self.journal('real_cap', entries=len(self.real_entries), cap=int(self.cfg['real_max_entries']))

    def keeper_lines(self):
        if not (self.real or self.cfg['mirror']):
            return []
        r, age = self.x.get('r') or {}, time.time() - self.x.get('t', 0)
        if not self.x:
            return ['order keeper (collector): no answer yet']
        held = {}
        for g, ls in self.lots.items():
            for l in ls:
                tk = self.tokens.get(str(g))
                if tk:
                    k = tk['home_token' if l[3] > 0 else 'away_token']
                    held[k] = held.get(k, 0) + l[0]
        theirs = {k: v.get('shares', 0) for k, v in (r.get('positions') or {}).items()}
        diff = books_diff(held, theirs, self.tokens)
        L = [f'order keeper (collector): {"REAL: these orders are on Polymarket" if r.get("real") else "rehearsal, nothing is sent"}; {len(r.get("orders", []))} orders in its table, '
             f'${r.get("open_usd", 0):.2f} at risk by its count; a hand-off takes {np.median(self.x_ms) if self.x_ms else 0:.0f} ms (slowest {max(self.x_ms) if self.x_ms else 0:.0f}); last answer {age:.1f} s ago'
             + (f'; ERROR: {self.x["err"]}' if self.x.get('err') else '')]
        if self.real:
            cap = int(self.cfg.get('real_max_entries') or 0)
            L.append(f'real entries filled: {len(getattr(self, "real_entries", ()))}' + (f' of {cap} (then no new entries; exits go on)' if cap else ' (no cap)')
                     + (' - CAP REACHED' if self.real_cap_hit() else ''))
            L.append('books: ' + ('this bot and the collector hold the same shares' if not diff else f'THIS BOT AND THE COLLECTOR DISAGREE ON {diff} HOLDINGS (a game\'s two sides are compared as one: a pair is no difference)'))
        return L

    def official(self, g):
        try:
            e = http_json(f'{GAMMA}/events/{self.tokens[str(g)]["event"]}', GAMMA_TIMEOUT_S)
            for mk in e.get('markets', []):
                toks, pr = json.loads(mk.get('clobTokenIds') or '[]'), json.loads(mk.get('outcomePrices') or '[]')
                if self.tokens[str(g)]['home_token'] in toks and mk.get('closed') and len(pr) == 2:
                    v = float(pr[toks.index(self.tokens[str(g)]['home_token'])])
                    return 1.0 if v > 0.99 else 0.0 if v < 0.01 else None
        except Exception:
            pass
        return None

    # ---- status
    def status(self, now):
        inv = sum(l[0] * (l[1] if l[3] > 0 else 1 - l[1]) for ls in self.lots.values() for l in ls)
        elig = sum(1 for g in self.games if self.eligible(g, now))
        med = lambda v: (f'{np.median(v):.2f}' if len(v) else '-')
        L = ([f'REAL WAS ASKED FOR BUT {self.fell_back}: running on paper since the start (/realon arms it again)'] if getattr(self, 'fell_back', '') else []) + [f'STEERED RESTING ORDERS, {"REAL MONEY" if self.real else "PAPER"}  ({dt.datetime.now().strftime("%d %b %Y %H:%M:%S")})   '
             + ('orders are kept on Polymarket by the collector' if self.real else 'no order leaves this machine'),
             f'wallet: cash ${self.cash:.2f} + shares held at cost ${inv:.2f} = ${self.cash + inv:.2f}   (started with ${self.cfg["wallet"]:.2f} on {dt.datetime.fromtimestamp(self.started / 1000).strftime("%d %b %H:%M")})',
             f'closed trades: {self.closed_n}, won {self.closed_won} ({self.closed_won / max(self.closed_n, 1) * 100:.0f}%), result ${self.closed_pnl:+.2f}',
             'by day: ' + ('; '.join(f'{d}: {v[0]} trades, won {v[1]}, ${v[2]:+.2f}' for d, v in self.day_pnl.items()) or 'none yet (since this start)'),
             f'now: {len(self.games)} games being played and watched, {elig} qualify for a decision, {len(self.intents)} orders would be resting ({sum(1 for i in self.intents.values() if i["funded"])} paid for)',
             f'speed: a decision takes {med(self.took)} s to compute; an order is in place {med([x / 1000 for x in self.lat])} s after the data it was decided on (median); newest Polymarket row in the database is {(now - max([t["any"] for t in self.tob.values()] or [now])) / 1000:.1f} s old',
             f'trade stream: {"connected" if time.time() - self.ws_state["last"] < 30 else "NOT connected"}, {self.ws_state["trades"]} trades seen since start'
             + (f'; taker buys printed at or above the middle of the book {self.ws_state["buy_above"] / self.ws_state["buy_n"] * 100:.0f}% of the time (a check that buy / sell is read the right way round: should be well above 50%)' if self.ws_state['buy_n'] >= 20 else '')
             + (f'; last error: {self.ws_state["err"]}' if self.ws_state['err'] else ''),
             f'loop: one pass takes {med(self.cyc)} s (median), slowest of the last 400 {max(self.cyc) if self.cyc else 0:.2f} s' + (f'; last input error: {self.last_err}' if self.last_err else ''),
             'counts since start: ' + ('; '.join(f'{k} {v}' for k, v in sorted(self.counts.items())) or 'nothing yet'),
             *self.keeper_lines(),
             '', 'shares held:']
        for g, ls in self.lots.items():
            if ls:
                p = sum(l[0] * l[3] for l in ls)
                t = self.tob.get(g, {})
                L.append(f'   {self.meta.get(str(g), {}).get("title", g)}: {"home" if p > 0 else "away"} token x{abs(p):g}, paid {np.mean([l[1] if l[3] > 0 else 1 - l[1] for l in ls]) * 100:.0f}c; book now {t.get("bid")} / {t.get("ask")}')
        L += ['', 'orders that would be resting now:']
        for (g, s), it in sorted(self.intents.items(), key=lambda kv: -kv[1]['spread_c'])[:25]:
            L.append(f'   {"BUY " if s > 0 else "SELL"} {it["size"]:g} @ {it["price"] * 100:.0f}c  {it["kind"]:<5} {"" if it["funded"] else "(no money) "}{self.games[g]["title"] if g in self.games else g}  book {it["bid"] * 100:.0f}/{it["ask"] * 100:.0f}, call {it["call"]:+.2f}c')
        with open(os.path.join(self.a.data, self.tag + 'status.txt'), 'w', encoding='utf-8') as fh:
            fh.write('\n'.join(L) + '\n')

    def quiet_ok(self, g, now, c):
        """29 Nov 2026 (real run: a tennis book that changed every ~15 s = max_age_s: the bot pulled our order as "book too old",
        its own cancel refreshed the book, and it placed the order again, every 15 s): a game with an order of ours RESTING whose
        book is older than max_age_s keeps it while the feed itself is live (some game's book changed within max_age_s) and the
        game's book is under hold_max_age_s old. A quiet market is not a dead feed. Off unless "quiet_book_ok": true."""
        if not c.get('quiet_book_ok'):
            return False
        t = self.tob.get(g)
        feed = getattr(getattr(self, 'lead', None) or self, 'feed_ts', 0)       # a follower reads the feed of the bot it follows
        if not t or now - t['any'] > float(c.get('hold_max_age_s', 120)) * 1000 or now - feed > c['max_age_s'] * 1000:
            return False
        return any((it := self.intents.get((g, s_))) and it.get('funded') for s_ in (1, -1))

    def eligible(self, g, now):
        t, G, c = self.tob.get(g), self.games[g], self.rules(now)
        if not t or t['bid'] is None or t['ask'] is None or now < G['start']:
            return False
        if now - t['any'] > c['max_age_s'] * 1000 and not self.quiet_ok(g, now, c):
            return False
        sp, mid = (t['ask'] - t['bid']) * 100, (t['bid'] + t['ask']) / 2
        if not (c['price_lo'] <= mid <= c['price_hi']):
            return False
        entry_sp = min(c['min_spread_c'], float(c.get('narrow_spread_c') or 99))
        exit_sp = c['exit_min_spread_c']
        if c.get('exit_join_after_s') and self.lots.get(g) and (now - self.lots[g][0][2]) / 1000 >= c['exit_join_after_s']:
            exit_sp = 1.0
        if sp >= entry_sp - 1e-6 or (abs(self.pos(g)) >= c['min_order_shares'] - 1e-9 and sp >= exit_sp - 1e-6):
            return True
        i1, i2 = self.intents.get((g, 1)), self.intents.get((g, -1))      # (29 Nov 2026, replay speed: the same answer, no generator)
        return bool((i1 and self.hold_book_ok(g, 1, i1, now)) or (i2 and self.hold_book_ok(g, -1, i2, now)))

    def hold_book_ok(self, g, s, it, now):
        """`hold_entries`: does the book still allow this RESTING entry to stay (a fresh one would need min_spread_c)?"""
        if not it or it['kind'] != 'entry':              # (checked first: most games have nothing resting; 29 Nov 2026, replay speed)
            return False
        c = self.rules(now)
        if not c.get('hold_entries'):
            return False
        t, G = self.tob.get(g), self.games.get(g)
        if not t or not G or t['bid'] is None or t['ask'] is None or now < G['start']:
            return False
        if now - t['any'] > float(c.get('hold_max_age_s', 120)) * 1000:
            return False
        if not (c['price_lo'] <= (t['bid'] + t['ask']) / 2 <= c['price_hi']):
            return False
        sp = (t['ask'] - t['bid']) * 100
        if abs((t['bid'] if s > 0 else t['ask']) - it['price']) < 1e-9:
            sp += 1.0              # the best on our side IS our price: in real mode that is our own order, so the market's spread is a cent wider
        if sp < float(c.get('hold_spread_c', c['min_spread_c'] - 1)) - 1e-6:
            return False
        # still at or better than the best on our side: nobody outbid us (on paper), or the best IS our order (real)
        return (t['bid'] <= it['price'] + 1e-9) if s > 0 else (t['ask'] >= it['price'] - 1e-9)

    def wind_tick(self, now):
        """28 Nov 2026 (owner: "a command to smoothly end run ... No more entering new games, on those we have entered, if we are
        ahead in profit, cash out, if not (but predicted to), wait"). Real only. On when the WIND_DOWN file is in the data folder
        (tools-local/endrun.sh) or the run (run.json) ends within wind_down_before_end_min: no new entries; a lot that a sale at
        the quickest resting price would close above its cost is offered there at once; the others keep the usual rules (held
        while the model calls for it). Once nothing sellable (5+ shares) is held and nothing rests: Real is switched OFF here."""
        if not getattr(self, 'real', False) or time.time() - getattr(self, 't_wind', 0.0) < 2:
            return
        self.t_wind = time.time()
        if not hasattr(self, 'winding'):
            self.winding, self.wind_done = False, False
        fp = os.path.join(self.a.data, 'WIND_DOWN')
        flag, near = os.path.exists(fp), False
        try:
            rj = json.load(open(os.path.join(self.a.data, 'run.json')))
            left = float(rj.get('ends_ms') or 0) - time.time() * 1000
            m = self.cfg.get('wind_down_before_end_min')
            near = m is not None and 0 < left < float(m) * 60000
        except Exception:
            pass
        was, self.winding = self.winding, flag or near
        if self.winding and not was:
            self.log('WINDING DOWN (' + ('the WIND_DOWN file' if flag else f'the run ends within {self.cfg.get("wind_down_before_end_min")} min') + '): no new entries; lots ahead are offered at once, the rest follow the usual rules; Real goes off when nothing sellable is left')
            self.journal('wind_down', on=True, why='file' if flag else 'run end')
        if self.winding and not self.wind_done:
            sellable = any(abs(self.pos(g)) >= float(self.cfg['min_order_shares']) - 1e-9 for g in list(self.lots) if self.lots.get(g))
            resting = any(it.get('funded') and it.get('rest') is not None for it in self.intents.values())
            if not sellable and not resting:
                try:
                    http_post(self.xurl + '/maker/real', {'real': False}, 5)
                    self.wind_done = True
                    self.log('WIND-DOWN COMPLETE: nothing sellable held, nothing resting: Real switched OFF')
                    self.journal('wind_down', on=False, why='complete')
                    if flag:
                        os.replace(fp, fp + '.done')
                except Exception as e:
                    self.log(f'wind-down: could not switch Real off ({repr(e)[:120]}); trying again')

    @staticmethod
    def jump_risk(jr, sport, live_min, spread_c, fam30, price):
        """29 Nov 2026: the chance that a fill here is followed by a 10c+ move against us within 2 minutes (a logistic score fitted
        on 859 replay entries of 20-26 Nov; scratchpad jr_fit.py). On real money since 26 Nov (hockey and basketball left out)
        entries scoring 0.20+ lost -$12.27 on 67 trades while the rest made +$47.63 on 178; the paper copy -$9.91 on 148.
        Inputs as in the fit: sport, minutes since the game's start, the decision's spread (c), fam30 < 0, the token's price."""
        sp = list(jr['sports'])
        f = [1.0] + [1.0 if sport == x else 0.0 for x in sp[1:]]
        f += [1.0 if 30 <= live_min < 60 else 0.0, 1.0 if 60 <= live_min < 120 else 0.0, 1.0 if live_min >= 120 else 0.0]
        f += [1.0 if 8 <= spread_c < 13 else 0.0, 1.0 if spread_c >= 13 else 0.0, 1.0 if fam30 < 0 else 0.0]
        f += [1.0 if price < 0.2 else 0.0, 1.0 if 0.6 <= price < 0.8 else 0.0, 1.0 if price >= 0.8 else 0.0]
        z = sum(a * b for a, b in zip(f, jr['w']))
        return 1.0 / (1.0 + math.exp(-z))

    def reprice_now(self, key, s, old, w, now, c):
        """May this resting order move to the newly wanted price now? (the clean book, part 2, 28 Nov 2026). Only once the new
        price has been wanted for reprice_up_ms (to beat a better price) / reprice_down_ms (to come back down) in a row; until
        then the order stays where it is. Not a pull: a hard reason (no want at all) never comes here. 0 / 0 = at once, as before."""
        up_ms, down_ms = float(c.get('reprice_up_ms') or 0), float(c.get('reprice_down_ms') or 0)
        if not (up_ms or down_ms) or not old or old['kind'] != w['kind'] or abs(old['size'] - w['size']) > 1e-9 or not old.get('funded'):
            return True
        up = s * (w['price'] - old['price']) > 0
        wait = up_ms if up else down_ms
        rw = self.__dict__.setdefault('reprice_wait', {})
        pend = rw.get(key)
        if pend is None or abs(pend[0] - w['price']) > 1e-9 or now - pend[2] > 2000:     # a new price, or the last wish is stale
            pend = rw[key] = [w['price'], now, now]
        pend[2] = now
        if now - pend[1] < wait:
            self.counts[f'{old["kind"]} kept: a new price not yet settled ({"up" if up else "down"})'] += 1
            return False
        rw.pop(key, None)
        return True

    def quote_price(self, g, s, r, now):
        """Our price: a cent better than the best on our side. 28 Nov 2026 (real run 13: Hokori re-placed 29 times a minute,
        58 -> 59 -> 60 -> 61 and 65 -> 66 -> 67 -> 68 within 3 s): the book we read holds OUR OWN order, a moment late, so a cent
        better than "the best" was a cent better than ourselves, again and again. With no_self_outbid: when the best is a price we
        rest at, or rested at in the last own_ghost_ms, it is ours: we JOIN it and never step above ourselves."""
        px = r['qb'] if s > 0 else r['qa']
        c = self.rules(now)
        if not c.get('no_self_outbid'):
            return px
        best = r['bid'] if s > 0 else r['ask']
        if best is None:
            return px
        ghost = float(c.get('own_ghost_ms', 2000))
        mine = [p for t, p in getattr(self, 'own_px', {}).get((g, s), ()) if now - t <= ghost]
        it = self.intents.get((g, s))
        if it and it.get('funded'):
            mine.append(it['price'])
        if any(abs(best - p) < 1e-9 for p in mine):
            self.counts['quote: the best is our own order: joined, not outbid'] += 1
            return best
        return px

    HARD = ('no decision', 'no bookmaker line', 'not in play', 'late in the game', 'league blocked', 'winding down', 'real entry cap', 'bookmakers moved against', 'jump risk',
            'holding', 'position cap', 'real throttle', 'price outside', 'no book', 'not started')   # (as hold_decision_ok had it; the last two never reach it)

    def hard_reason(self, reason):
        """A reason that pulls a resting order whatever else holds (the game, the run or the bookmakers, never the book's spread
        or the model's call, which our own order can move)."""
        return any(reason.startswith(h) for h in self.HARD)

    def hold_decision_ok(self, r, s, it, reason, now):
        """`hold_entries`: may this resting entry stay after a decision that would not place it now? Soft reasons only."""
        c = self.rules(now)
        if not c.get('hold_entries') or not it or it['kind'] != 'entry':
            return False
        if self.hard_reason(reason) or not r.get('ok') or r.get('books', 0) < 1 or not r.get('inplay'):
            return False
        if self.real_cap_hit() or s * r.get('fam30', 0) < 0:
            return False
        call = r['call_buy'] if s > 0 else r['call_sell']
        if not (call > float(c.get('min_call_c', 0.0)) - float(c.get('hold_call_margin_c', 0.25))):
            return False
        return self.hold_book_ok(r['g'], s, it, now)

    # ---- the loop
    def run(self):
        threading.Thread(target=lambda: asyncio.run(ws_main(self)), daemon=True).start()
        while not self.stop:
            t0 = time.time()
            if t0 - self.t_clock > 300:
                self.t_clock = t0
                self.sync_clock()
            if t0 - self.t_disc > 30:
                self.t_disc = t0
                self.discover()
            self.poll_quotes()
            now = self.now()                             # after the reads: a decision is asked for as of the newest data, never as of the start of a slow pass
            for g, (fut, T) in list(self.pending.items()):
                if fut.done():
                    del self.pending[g]
                    try:
                        self.on_decision(fut.result())
                    except Exception as e:
                        self.counts['decision failures'] += 1
                        self.log(f'decision failed for game {g}: {repr(e)[:200]}')
            for g in self.games:
                if self.eligible(g, now):
                    if g not in self.pending:
                        G = self.games[g]
                        k = g % len(self.ex)
                        try:
                            self.pending[g] = (self.ex[k].submit(decide, g, G['sport'], G['start'], now), now)
                        except Exception as e:                      # a worker died: start a new one, it reloads its games
                            self.log(f'worker {k} is gone ({repr(e)[:80]}): starting a new one')
                            self.counts['workers restarted'] += 1
                            self.ex[k] = cf.ProcessPoolExecutor(max_workers=1, initializer=_init, initargs=(self.a.db, MD.default_path(self.a.data)))
                else:
                    self.drop_intents(g, now)
            self.fund(now)
            self.sync_executor(now)
            while True:
                try:
                    tr = self.trades.get_nowait()
                except queue.Empty:
                    break
                try:
                    self.on_trade(tr)
                except Exception as e:
                    self.log(f'trade handling failed: {repr(e)[:200]}')
            self.settle(now)
            if t0 - self.t_status > 5:
                self.t_status = t0
                self.status(now)
                self.save()
            if t0 - self.t_beat > 60:
                self.t_beat = t0
                inv = sum(l[0] * (l[1] if l[3] > 0 else 1 - l[1]) for ls in self.lots.values() for l in ls)
                self.journal('minute', cash=round(self.cash, 2), held=round(inv, 2), games=len(self.games), resting=len(self.intents), closed=self.closed_n, pnl=round(self.closed_pnl, 2), ws_trades=self.ws_state['trades'])
            self.cyc.append(time.time() - t0)
            time.sleep(max(0.05, 0.5 - (time.time() - t0)))


async def ws_main(bot):
    import websockets
    while not bot.stop:
        toks = sorted(bot.asset)
        if not toks:
            await asyncio.sleep(3)
            continue
        try:
            async with websockets.connect(WS_URL, ping_interval=None, max_size=2 ** 24) as ws:
                await ws.send(json.dumps({'assets_ids': toks, 'type': 'market', 'custom_feature_enabled': True}))
                sub, t_conn, t_ping = set(toks), time.time(), time.time()
                bot.ws_state['err'] = ''
                while not bot.stop:
                    if time.time() - t_conn > 20 and set(bot.asset) != sub:
                        break                                     # the games changed: subscribe again
                    if time.time() - t_ping > 10:
                        await ws.send('PING')
                        t_ping = time.time()
                    try:
                        msg = await asyncio.wait_for(ws.recv(), timeout=3)
                    except asyncio.TimeoutError:
                        continue
                    bot.ws_state['last'] = time.time()
                    if not msg or msg == 'PONG':
                        continue
                    bot.ws_state['msgs'] += 1
                    try:
                        data = json.loads(msg)
                    except Exception:
                        continue
                    for it in (data if isinstance(data, list) else [data]):
                        if not isinstance(it, dict) or it.get('event_type') != 'last_trade_price':
                            continue
                        a_ = bot.asset.get(str(it.get('asset_id')))
                        if not a_:
                            continue
                        try:
                            p, size, side = float(it['price']), float(it.get('size') or 0), str(it.get('side') or '').upper()
                            ts = int(float(it.get('timestamp') or 0))
                        except Exception:
                            continue
                        if size <= 0 or side not in ('BUY', 'SELL'):
                            continue
                        ts = ts * 1000 if ts < 10 ** 11 else ts
                        recv = bot.now()
                        tau = ts if abs(recv - ts) < 10_000 else recv
                        g, is_home = a_
                        taker = (1 if side == 'BUY' else -1) * (1 if is_home else -1)
                        bot.trades.put((tau, g, taker, p if is_home else 1 - p, size))
        except Exception as e:
            bot.ws_state['err'] = repr(e)[:160]
            await asyncio.sleep(3)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--db', required=True)
    ap.add_argument('--data', required=True)
    ap.add_argument('--api', default='http://127.0.0.1:8787')
    a = ap.parse_args()
    a.db, a.data = os.path.abspath(a.db), os.path.abspath(a.data)
    Bot(a).run()


if __name__ == '__main__':
    main()
