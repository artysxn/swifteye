"""Two (or more) resting-orders bots on ONE feed, to see which rules do better from the same moment on (25 Nov 2026).

  python -I -u tools/maker/duo.py --db ~/swifteye/oddsfeed.db --data ~/swifteye/maker --also ~/swifteye/maker_b

The FIRST bot (--data) is paperbot.py exactly as it is: its rules, its files, its hand-off to the collector's order
keeper. This program only replaces its loop with one that passes the SAME data on to the other bots:
  - the games, the Polymarket quotes and the token ids are read once;
  - a decision (the 173 inputs and the model's call) is computed once a game and given to every bot;
  - every public trade from the one trade stream is shown to every bot.
Each further bot (--also FOLDER) is a `Variant`: the same code with its own config.json, its own paper wallet,
journal, status and orders file in its own folder, and two rules the first bot does not have:

  strong_mult    (an existing setting) 1 = ONE order size: no doubling where the model's call is strong.
  strong_call_c  where "strong" begins, in cents, for THIS bot (the first bot uses the line stored with the model,
                 0.642c). That line was meant to be the model's median call, so that the top half is doubled; the
                 deployed model calls higher (live median about 1.0c), so the first bot doubles three orders in four.
                 A bot with 1.0 here doubles about half, which is the rule the backtest tested. Not set = the model's.
  sweep_stop_c   the STOP AFTER A SWEEP. When an entry fills and the real trade printed this many cents or more
                 through the best quote we had recorded a second earlier, a big order has just run through the book.
                 `stop_delay_ms` later (1 s) the whole holding in that game is sold AT THE BID (or bought back at the
                 ask), paying Polymarket's taker fee (`taker_fee` x p x (1 - p) a share), and what rests there is
                 pulled. If the best price holds fewer shares than we sell, the whole sale is priced 2c worse.
                 0 = off. Under 5 shares nothing can be sold (Polymarket's smallest order): it waits as before.

Why these two (the first night, 82 entry fills, night log 25 Nov 03:15): 72% of fills printed at our price and kept
+3.2c a share after 5 minutes; the 12 swept by 2c or more lost 12.6c; double-size fills did worse than single ones.
Both rules were picked in hindsight on one night: this program is the forward test.

A Variant is PAPER ONLY. The collector's order keeper holds one bot's orders, so a Variant never mirrors to it and
refuses `"mode": "real"`; and its stop is an order that TAKES, which the keeper cannot send (post-only). Real money
stays what it was: the first bot, the owner's switch (README.md).
"""
import argparse
import asyncio
import collections
import concurrent.futures as cf
import copy
import json
import os
import queue
import sys
import threading
import time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import paperbot as PB  # noqa: E402

EXTRA = {'sweep_stop_c': 0, 'stop_delay_ms': 1000, 'taker_fee': 0.05, 'stop_thin_c': 2, 'strong_call_c': None}


def model_with_line(model, line):
    """The same model with its own doubling line: a light copy (the arrays are shared), so the first bot's line stays."""
    if line is None:
        return model
    m = copy.copy(model)
    m.c0 = float(line)
    return m


class Variant(PB.Bot):
    """A second paper bot. It reads nothing itself: the lead hands it the games, the book, the decisions and the trades."""

    def __init__(self, lead, data):
        os.makedirs(data, exist_ok=True)
        cp = os.path.join(data, 'config.json')
        cfg = json.load(open(cp)) if os.path.exists(cp) else {}
        for k, v in EXTRA.items():
            cfg.setdefault(k, v)
        if cfg.setdefault('mode', 'paper') != 'paper':
            raise SystemExit(f'{cp}: a second bot is paper only (the order keeper holds one bot\'s orders). Nothing started.')
        cfg['mirror'] = False
        json.dump(cfg, open(cp, 'w'), indent=1)
        super().__init__(argparse.Namespace(db=lead.a.db, data=data, api=lead.a.api))
        for e in self.ex:                                  # no workers of its own: the lead's decisions are passed on
            e.shutdown(wait=False)
        self.ex = []
        self.lead = lead
        lead.meta.update({k: v for k, v in self.meta.items() if k not in lead.meta})
        self.games, self.tob, self.tokens, self.asset, self.meta = lead.games, lead.tob, lead.tokens, lead.asset, lead.meta
        self.model, self.offset = model_with_line(lead.model, self.cfg.get('strong_call_c')), lead.offset
        self.stops = []                                    # [due ms, game, cents the trade printed through, tries]
        open(os.path.join(data, 'bot.pid'), 'w').write(str(os.getpid()))

    # every paper fill passes through here: the one place to see a sweep without touching paperbot.py
    def journal(self, kind, **kw):
        super().journal(kind, **kw)
        c = float(self.cfg.get('sweep_stop_c') or 0)
        if kind == 'fill' and c > 0 and not kw.get('real') and kw.get('what') == 'entry':
            ins = kw.get('trade_inside_our_recorded_quote_c')
            if ins is not None and ins <= -c + 1e-9:
                self.stops.append([int(kw['trade']['ts']) + int(self.cfg['stop_delay_ms']), kw['g'], ins, 0])
                self.counts['stops armed (an entry fill printed through our quote)'] += 1

    def run_stops(self, now):
        for st in [s for s in self.stops if s[0] <= now]:
            due, g, ins, tries = st
            p = self.pos(g)
            title = self.meta.get(str(g), {}).get('title', g)
            if abs(p) < self.cfg['min_order_shares'] - 1e-9:
                self.stops.remove(st)
                self.counts['stops not sent: under 5 shares held'] += 1
                self.journal('stop', g=g, title=title, done=False, why='under 5 shares held', printed_c=ins)
                continue
            t = self.tob.get(g)
            s = -1 if p > 0 else 1                         # in home terms: sell the home shares held / buy home back
            px = None if not t else (t['bid'] if s < 0 else t['ask'])
            if px is None or now - t['any'] > self.cfg['max_age_s'] * 1000:
                if now - due < 10_000:                     # no usable book this pass: try for 10 s, then leave it to the usual exit
                    st[3] += 1
                    continue
                self.stops.remove(st)
                self.counts['stops not sent: no book to sell into'] += 1
                self.journal('stop', g=g, title=title, done=False, why='no book to sell into for 10 s', printed_c=ins)
                continue
            self.stops.remove(st)
            row = self.db.execute("SELECT bid_size, ask_size FROM pm_quotes WHERE match_id = ? AND outcome = 'home' ORDER BY ts_ms DESC LIMIT 1", (g,)).fetchone()
            at_touch = None if not row else (row[0] if s < 0 else row[1])
            thin = at_touch is not None and at_touch < abs(p) - 1e-9
            worse = float(self.cfg['stop_thin_c']) / 100 if thin else 0.0
            px_eff = min(max(px - worse if s < 0 else px + worse, 0.0), 1.0)
            fee = float(self.cfg['taker_fee']) * px_eff * (1 - px_eff)
            px_net = min(max(px_eff - fee if s < 0 else px_eff + fee, 0.0), 1.0)     # the fee is in the price, so the wallet and every closed trade carry it
            for key in ((g, 1), (g, -1)):
                self.close_intent(key, now)
            cost = sum(l[0] * (l[1] if l[3] > 0 else 1 - l[1]) for l in self.lots.get(g, []))
            cash0 = self.cash
            self.apply(g, s, abs(p), px_net, now, 'stop')
            self.counts['stops done'] += 1
            self.journal('stop', g=g, title=title, done=True, shares=abs(p), held='home' if p > 0 else 'away', book_price=px, thin=thin, shares_at_best=at_touch, fee_c=round(fee * 100, 3),
                         price_net=round(px_net, 5), result=round(self.cash - cash0 - cost, 4), printed_c=ins, ms_after_fill=now - due + int(self.cfg['stop_delay_ms']), cash=round(self.cash, 2))
            self.log(f'STOP {title}: {abs(p):g} {"home" if p > 0 else "away"} shares out at {(px_net if p > 0 else 1 - px_net) * 100:.1f}c net after a fill that printed {ins:+.0f}c through our quote; result ${self.cash - cash0 - cost:+.2f}; cash ${self.cash:.2f}')

    def status(self, now):
        super().status(now)
        c = self.cfg
        with open(os.path.join(self.a.data, self.tag + 'status.txt'), 'a', encoding='utf-8') as fh:
            fh.write(f'\nvariant rules: order size {c["base_shares"]} x {c["strong_mult"]} where the call is {self.model.c0:.3f}c or more; entries only where the call is above {c.get("min_call_c", 0.0):g}c; stop after a sweep of {c["sweep_stop_c"]}c or more: '
                     f'{"off" if not c["sweep_stop_c"] else "on, " + str(c["stop_delay_ms"]) + " ms later, taker fee " + str(c["taker_fee"])}; stops waiting {len(self.stops)}. Fed by the bot in {self.lead.a.data}\n')


class Lead(PB.Bot):
    """paperbot.py's bot, with a loop that also feeds the Variants."""

    def __init__(self, a):
        super().__init__(a)
        self.followers = [Variant(self, os.path.abspath(os.path.expanduser(d))) for d in a.also]
        self.sub = {}                                      # game -> (ms a decision was asked for, the book time it saw)
        # THE RECORDER (26 Nov 2026, owner: paper, real, backtest and replay "have to be identical"): every trade of the stream
        # and every decision (asked at T, applied at) go to two files, so simbot.py can replay a live hour with EXACTLY the
        # inputs the live bots had (--trades, --decisions) and must then give the same fills.
        self.rec_trades = open(os.path.join(a.data, 'live_trades.jsonl'), 'a', encoding='utf-8')
        self.rec_dec = open(os.path.join(a.data, 'live_decisions.jsonl'), 'a', encoding='utf-8')
        # The hand-off to the keeper runs in a thread (26 Nov 2026: a keeper busy with 20 venue calls held the whole loop
        # for 3 s, and then pulled every order for silence). The loop leaves the newest message in a slot; the thread
        # sends one at a time; replies are applied by the loop, in order.
        self.x_slot, self.x_cv, self.x_replies = None, threading.Condition(), queue.Queue()
        threading.Thread(target=self._handoff, daemon=True).start()
        open(os.path.join(a.data, 'bot.pid'), 'w').write(str(os.getpid()))     # also when a service manager starts it
        self.log(f'one feed, {1 + len(self.followers)} bots: ' + '; '.join(f'{b.a.data} (size x{b.cfg["strong_mult"]} from {b.model.c0:.3f}c, sweep stop {b.cfg.get("sweep_stop_c", 0)}c, wallet ${b.cash:.2f})' for b in [self] + self.followers))

    def _handoff(self):
        while not self.stop:
            with self.x_cv:
                while self.x_slot is None and not self.stop:
                    self.x_cv.wait(1.0)
                body, self.x_slot = self.x_slot, None
            if body is None:
                continue
            t0 = time.time()
            try:
                self.x_replies.put((PB.http_post(self.xurl + '/maker/sync', body, 4), (time.time() - t0) * 1000, None))
            except Exception as e:
                self.x_replies.put((None, 0.0, e))

    def sync_async(self):
        body = self.sync_body()
        if body is not None:
            with self.x_cv:
                self.x_slot = body                       # the newest wins: an older unsent one is never sent
                self.x_cv.notify()
        while True:
            try:
                r, ms, e = self.x_replies.get_nowait()
            except queue.Empty:
                break
            self.sync_apply(r, ms, e)

    def discover(self):
        mine = self.lots                                   # a game stays known while ANY bot holds shares in it
        held = {g: [[1.0, 0.0, 0, 1]] for b in self.followers for g, l in b.lots.items() if l and not mine.get(g)}
        if held:
            self.lots = {**mine, **held}
        try:
            super().discover()
        finally:
            self.lots = mine
        now = self.now()
        for b in self.followers:
            for (g, s) in list(b.intents):
                if g not in self.games:
                    b.close_intent((g, s), now)

    def run(self):
        threading.Thread(target=lambda: asyncio.run(PB.ws_main(self)), daemon=True).start()
        bots = [self] + self.followers
        while not self.stop:
            t0 = time.time()
            if t0 - self.t_clock > 300:
                self.t_clock = t0
                self.sync_clock()
            if t0 - self.t_disc > 30:
                self.t_disc = t0
                self.discover()
            self.poll_quotes()
            for b in self.followers:
                b.offset = self.offset
                b.ws_state['last'], b.ws_state['err'] = self.ws_state['last'], self.ws_state['err']
            now = self.now()                             # after the reads, as in paperbot.py
            lat = float(self.cfg.get('decision_latency_ms') or 0)
            for g, (fut, T) in list(self.pending.items()):
                if fut.done() and now >= T + lat:          # applied at T + decision_latency_ms, as simbot.py does (late = when done)
                    del self.pending[g]
                    try:
                        r = fut.result()
                    except Exception as e:
                        self.counts['decision failures'] += 1
                        self.log(f'decision failed for game {g}: {repr(e)[:200]}')
                        continue
                    self.rec_dec.write(json.dumps({'g': g, 'T': T, 'at': now, 'ok': bool(r.get('ok'))}) + '\n')
                    for b in bots:                       # ONE decision, every bot applies its own rules to it
                        try:
                            b.on_decision(r)
                        except Exception as e:
                            b.counts['decision failures'] += 1
                            self.log(f'decision failed for game {g} in {b.a.data}: {repr(e)[:200]}')
            # DECISIONS, SCHEDULED (26 Nov 2026): a decision costs ~0.65 s of a worker, so when many games are live (09:00)
            # asking for one per game whenever its book changes queued work, and decisions ran on data 1.6-4 s old. Now each
            # worker takes ONE game at a time (no queue, so a decision always starts on fresh data), and the games where a
            # bot holds shares or rests an order go first, then the one waiting longest. Under load the quiet games wait.
            c_min, c_every = float(self.cfg.get('decide_min_ms') or 0), float(self.cfg.get('decide_every_ms') or 0)
            nw = max(len(self.ex), 1)
            cands = []
            for g in self.games:
                el = [b.eligible(g, now) for b in bots]
                for b, e_ in zip(bots, el):
                    if not e_:
                        b.drop_intents(g, now)
                if not any(el) or g in self.pending:
                    continue
                t_, last = self.tob.get(g), self.sub.get(g)
                if (c_min or c_every) and last is not None:     # react to a changed book at once, refresh an unchanged one less often
                    changed = t_ is not None and t_.get('ts', 0) > last[1]
                    if not ((changed and now - last[0] >= c_min) or now - last[0] >= c_every):
                        continue
                ours = any(b.lots.get(g) or (g, 1) in b.intents or (g, -1) in b.intents for b in bots)
                cands.append((0 if ours else 1, last[0] if last else 0, g))
            busy = collections.Counter(g % nw for g in self.pending)
            waited = 0
            for prio, _, g in sorted(cands):
                k = g % nw                                # a game stays on its worker: the worker keeps its rows
                if busy[k] >= 1:
                    waited += 1
                    continue
                G = self.games[g]
                try:
                    self.pending[g] = (self.ex[k].submit(PB.decide, g, G['sport'], G['start'], now), now)
                    t2 = self.tob.get(g)
                    self.sub[g] = (now, t2.get('ts', 0) if t2 else 0)
                    busy[k] += 1
                except Exception as e:                      # a worker died: start a new one, it reloads its games
                    self.log(f'worker {k} is gone ({repr(e)[:80]}): starting a new one')
                    self.counts['workers restarted'] += 1
                    self.ex[k] = cf.ProcessPoolExecutor(max_workers=1, initializer=PB._init, initargs=(self.a.db, PB.MD.default_path(self.a.data)))
            if waited:
                self.counts['decisions waiting for a free worker (a pass)'] += 1
            for b in bots:
                b.fund(now)
            self.sync_async()                            # only the first bot talks to the collector's order keeper (from a thread)
            while True:
                try:
                    tr = self.trades.get_nowait()
                except queue.Empty:
                    break
                self.rec_trades.write(json.dumps({'tau': tr[0], 'g': tr[1], 'taker': tr[2], 'p': tr[3], 'size': tr[4], 'recv': now}) + '\n')
                for b in bots:                           # ONE trade stream, every bot checks its own resting orders
                    try:
                        b.on_trade(tr)
                    except Exception as e:
                        self.log(f'trade handling failed in {b.a.data}: {repr(e)[:200]}')
            for b in self.followers:
                try:
                    b.run_stops(self.now())
                except Exception as e:
                    self.log(f'stop handling failed in {b.a.data}: {repr(e)[:200]}')
            for b in bots:
                b.settle(now)
            if t0 - self.t_status > 5:
                self.t_status = t0
                self.rec_trades.flush()
                self.rec_dec.flush()
                for b in bots:
                    b.status(now)
                    b.save()
            if t0 - self.t_beat > 60:
                self.t_beat = t0
                for b in bots:
                    inv = sum(l[0] * (l[1] if l[3] > 0 else 1 - l[1]) for ls in b.lots.values() for l in ls)
                    b.journal('minute', cash=round(b.cash, 2), held=round(inv, 2), games=len(b.games), resting=len(b.intents), closed=b.closed_n, pnl=round(b.closed_pnl, 2), ws_trades=self.ws_state['trades'])
            for b in bots:
                b.cyc.append(time.time() - t0)
            loop = float(self.cfg.get('loop_s') or 0.5)
            time.sleep(max(min(0.05, loop), loop - (time.time() - t0)))


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--db', required=True)
    ap.add_argument('--data', required=True, help='the first bot: paperbot.py as it is')
    ap.add_argument('--also', action='append', default=[], help='a folder for one more bot with its own config.json (repeat for more)')
    ap.add_argument('--api', default='http://127.0.0.1:8787')
    a = ap.parse_args()
    a.db, a.data = os.path.abspath(os.path.expanduser(a.db)), os.path.abspath(os.path.expanduser(a.data))
    Lead(a).run()


if __name__ == '__main__':
    main()
