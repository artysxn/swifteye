"""Checks of the 28 Nov 2026 paper fixes (paper = real, owner's rule 1), run on paperbot_next.py before it replaces paperbot.py:
    python -I tools/maker/test_paperfix.py
17. queue_behind: an order that joins BEHIND the best gets no fill at its price until that level has shown as the best; then the
    size shown there is ahead of us; a trade THROUGH our price still fills us.
18. paper_partial_rest: a part-filled order keeps resting for the rest of its shares (as real), and ends when full.
19. paper_throttle_as_real: a resting order is not skipped by the one-fill-a-minute rule (real has no such skip)."""
import collections
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import paperbot_next as PB  # noqa: E402
import test_real as TR  # noqa: E402

TR.PB = PB


def mk(bid, bsz, size=5.0, **cfg):
    b = TR.bot(real=False)
    b.cfg.update(fill_tol_c=0.25, queue_ahead=True, paper_like_real=True, throttle_s=0, order_delay_ms=300, **cfg)
    b.tob[7].update(bid=bid, ask=0.50, bsz=bsz, asz=10.0, any=0)
    b.tob[7]['hz'] = collections.deque()
    it = dict(g=7, side=1, kind='entry', price=0.44, size=size, funded=False, rest=None, end=None, seen=0, ready=0, as_of=0, call=1.0, spread_c=6, fam30=0, bid=bid, ask=0.5)
    b.intents[(7, 1)] = it
    b.fund(0)
    return b, it


def held(b):
    return sum(l[0] for l in b.lots.get(7, []))


def queue_behind():
    b, it = mk(0.46, 30.0, queue_behind=True)
    assert it['funded'] and it['ahead'] is None, it
    b.on_trade((1000, 7, -1, 0.44, 5.0))
    assert held(b) == 0, 'our level never showed as the best: the trade went to those already there'
    b, it = mk(0.46, 30.0, queue_behind=True)
    b.tob[7]['hz'].append((500, 0.44, 20.0, 0.50, 10.0))       # the best moved down to our level: 20 shown there
    b.on_trade((1000, 7, -1, 0.44, 30.0))
    assert abs(held(b) - 5.0) < 1e-9 and abs(it['ahead']) < 1e-9, (held(b), it['ahead'])
    b, it = mk(0.46, 30.0, queue_behind=True)
    b.on_trade((1000, 7, -1, 0.43, 3.0))
    assert abs(held(b) - 3.0) < 1e-9, 'a trade through our price fills us whatever the queue'
    b, it = mk(0.46, 30.0)
    assert it['ahead'] == 0.0, 'queue_behind off: as before (nobody counted ahead)'
    print('17. queue_behind: behind the best = no fill at our price until the level shows as the best, then its size is ahead; through fills: OK')


def partial_rest():
    b, it = mk(0.43, 0.0, size=10.0, paper_partial_rest=True)
    b.on_trade((1000, 7, -1, 0.44, 4.0))
    assert abs(held(b) - 4.0) < 1e-9 and b.intents.get((7, 1)) is it and not it.get('filled'), 'a part fill keeps the order resting'
    b.on_trade((1500, 7, -1, 0.44, 4.0))
    assert abs(held(b) - 8.0) < 1e-9
    b.on_trade((2000, 7, -1, 0.44, 10.0))
    assert abs(held(b) - 10.0) < 1e-9 and it.get('filled') and (7, 1) not in b.intents, 'full: the order ends, never over its size'
    b, it = mk(0.43, 0.0, size=10.0)
    b.on_trade((1000, 7, -1, 0.44, 4.0))
    assert abs(held(b) - 4.0) < 1e-9 and it.get('filled') and (7, 1) not in b.intents, 'paper_partial_rest off: ends at its first fill, as before'
    print('18. paper_partial_rest: a part-filled order rests on for the rest of its shares and ends when full: OK')


def throttle_as_real():
    b, it = mk(0.43, 0.0, size=10.0, paper_partial_rest=True, paper_throttle_as_real=True)
    b.cfg['throttle_s'] = 60
    b.on_trade((1000, 7, -1, 0.44, 4.0))
    b.on_trade((2000, 7, -1, 0.44, 4.0))
    assert abs(held(b) - 8.0) < 1e-9, 'a resting order is not skipped within the minute (real has no such skip)'
    b, it = mk(0.43, 0.0, size=10.0, paper_partial_rest=True)
    b.cfg['throttle_s'] = 60
    b.on_trade((1000, 7, -1, 0.44, 4.0))
    b.on_trade((2000, 7, -1, 0.44, 4.0))
    assert abs(held(b) - 4.0) < 1e-9, 'throttle as before: the second fill within the minute is skipped'
    print('19. paper_throttle_as_real: no fill is skipped within the minute (new orders wait instead, as real): OK')


def no_self_outbid():
    b = TR.bot(real=False)
    b.rules = lambda now: b.cfg
    r = {'bid': 0.45, 'ask': 0.52, 'qb': 0.46, 'qa': 0.51}
    b.intents[(7, 1)] = dict(g=7, side=1, kind='entry', price=0.45, size=20.4, funded=True, rest=0)
    assert abs(b.quote_price(7, 1, r, 1000) - 0.46) < 1e-9, 'option off: a cent above the best, as before'
    b.cfg['no_self_outbid'] = True
    assert abs(b.quote_price(7, 1, r, 1000) - 0.45) < 1e-9, 'the best is our own resting order: join it, never outbid ourselves'
    b.intents.clear()
    b.order_action('cancel', dict(g=7, side=1, kind='entry', price=0.45, size=20.4), 9000)
    assert abs(b.quote_price(7, 1, r, 10000) - 0.45) < 1e-9, 'a price we left 1 s ago still shows: it is ours (the book is late)'
    assert abs(b.quote_price(7, 1, r, 12000) - 0.46) < 1e-9, '3 s later the best is someone else: a cent above them'
    r2 = {'bid': 0.40, 'ask': 0.48, 'qb': 0.41, 'qa': 0.47}
    b.order_action('cancel', dict(g=7, side=-1, kind='entry', price=0.48, size=20.4), 9000)
    assert abs(b.quote_price(7, -1, r2, 10000) - 0.48) < 1e-9, 'the same on the selling side'
    print('20. no_self_outbid: the best at our own (or just-left) price is joined, never outbid; others are still outbid by a cent: OK')


def clean_book_reads():
    import sqlite3
    db = sqlite3.connect(':memory:')
    db.execute('CREATE TABLE pm_quotes(id INTEGER, bid REAL, ask REAL, bid_size REAL, ask_size REAL, bid_depth REAL, ask_depth REAL)')
    assert PB.pm_cols(db, True)['bid'] == 'bid', 'no clean columns yet (an old collector): the raw book'
    db.execute('ALTER TABLE pm_quotes ADD COLUMN own INTEGER')
    for c in ('x_bid', 'x_ask', 'x_bid_size', 'x_ask_size', 'x_bid_depth', 'x_ask_depth'):
        db.execute(f'ALTER TABLE pm_quotes ADD COLUMN {c} REAL')
    assert PB.pm_cols(db, False)['bid'] == 'bid', 'clean_book off: the raw book'
    c = PB.pm_cols(db, True)
    db.execute('INSERT INTO pm_quotes VALUES (1, 0.65, 0.70, 20.4, 10, 50, 30, 1, 0.60, 0.70, 30, 10, 30, 30)')   # ours alone at 65c
    db.execute('INSERT INTO pm_quotes VALUES (2, 0.55, 0.70, 10, 10, 20, 30, NULL, NULL, NULL, NULL, NULL, NULL, NULL)')   # none of ours
    db.execute('INSERT INTO pm_quotes VALUES (3, 0.65, 0.70, 20.4, 10, 20.4, 30, 1, NULL, 0.70, NULL, 10, NULL, 30)')  # the only bid is ours
    got = db.execute(f'SELECT id, {c["bid"]}, {c["bid_size"]} FROM pm_quotes ORDER BY id').fetchall()
    assert got == [(1, 0.60, 30.0), (2, 0.55, 10.0), (3, 0.64, 20.4)], got      # 3: our order the only bid -> a cent behind ours (bid size: raw)
    print('21. the clean book: read without our own orders where the collector recorded them, raw elsewhere and on old data: OK')


def reprice_wait():
    b = TR.bot(real=False)
    c = {'reprice_up_ms': 300, 'reprice_down_ms': 1500}
    old = dict(kind='entry', price=0.45, size=20.4, funded=True)
    up, down = dict(kind='entry', price=0.46, size=20.4), dict(kind='entry', price=0.44, size=20.4)
    assert b.reprice_now((7, 1), 1, old, up, 0, {}), 'no waits set: at once, as before'
    assert not b.reprice_now((7, 1), 1, old, up, 1000, c) and not b.reprice_now((7, 1), 1, old, up, 1200, c)
    assert b.reprice_now((7, 1), 1, old, up, 1300, c), 'a better price wanted for 300 ms in a row: move up'
    assert not b.reprice_now((7, 1), 1, old, down, 2000, c) and not b.reprice_now((7, 1), 1, old, down, 3000, c)
    assert not b.reprice_now((7, 1), 1, old, up, 3100, c) and not b.reprice_now((7, 1), 1, old, down, 3200, c), 'a flicker (down, up, down) restarts the wait'
    assert b.reprice_now((7, 1), 1, old, down, 4700, c), 'coming down only after 1.5 s of the same wish'
    assert not b.reprice_now((7, 1), 1, old, down, 9000, c), 'a wish last seen over 2 s ago is stale: the wait starts again'
    sell_old, sell_up = dict(kind='exit', price=0.60, size=20.38, funded=True), dict(kind='exit', price=0.59, size=20.38)
    assert not b.reprice_now((7, -1), -1, sell_old, sell_up, 0, c) and b.reprice_now((7, -1), -1, sell_old, sell_up, 300, c), 'selling: a lower ask is the "up" side'
    print('22. reprice waits: a new price only once it has lasted 0.3 s (to beat others) / 1.5 s (to come down); flicker never moves us: OK')


JR = {"skip_above": 0.20, "sports": ["cs2", "dota2", "valorant", "tennis", "hockey", "basketball", "amfootball"],
      "w": [-2.8508364940035418, 0.38806676381145183, -0.039414459582084206, 0.6003834663529385, 0.5644065093641527, -0.14486685136095603, 0.29563212893725466,
            0.19879669027785532, 0.3148835573520891, 0.8419531108632873, 0.3969244548684115, 0.6783973209661067, 0.4382744345375493, -1.337290192644641,
            0.6927902433142452, 0.221081792932281]}


def jump_risk():
    import math
    f = PB.Bot.jump_risk
    assert abs(f(JR, 'cs2', 10, 6, 0.0, 0.45) - 1 / (1 + math.exp(2.8508364940035418))) < 1e-12, 'cs2, early, 6c, 45c: the constant alone (5.5%)'
    z = -2.8508364940035418 + 0.6003834663529385 + 0.8419531108632873 + 0.6783973209661067 + 0.6927902433142452
    assert abs(f(JR, 'tennis', 130, 14, 0.0, 0.70) - 1 / (1 + math.exp(-z))) < 1e-12, 'every feature switched on adds its weight'
    assert f(JR, 'tennis', 70, 6, 0.0, 0.65) >= 0.20 > f(JR, 'tennis', 70, 6, 0.0, 0.45), 'the same entry over the line at 65c (22%), under it at 45c (13%)'

    def dec(cfg_jr, mid, live_s=10 * 60, resting=False):
        b = TR.bot(real=False)
        b.cfg.update(base_shares=20.4, strong_mult=1, min_call_c=0.0, hold_entries=True, jump_risk=cfg_jr)
        b.rules = lambda now: b.cfg
        b.model = type('M', (), {'c0': 0.642})()
        b.took, b.lat = collections.deque(maxlen=40), collections.deque(maxlen=40)
        b.games[7].update(start=0, sport='tennis')
        now = live_s * 1000
        b.now = lambda: now
        bid, ask = round(mid - 0.03, 2), round(mid + 0.03, 2)
        b.tob[7].update(bid=bid, ask=ask, any=now)
        if resting:
            b.intents[(7, 1)] = dict(g=7, side=1, kind='entry', price=round(bid + 0.01, 2), size=20.4, funded=True, rest=now - 5000, end=None, seen=now - 5000,
                                     ready=now - 5000, as_of=now - 5000, call=1.0, spread_c=6, fam30=0.0, bid=bid, ask=ask)
        b.on_decision({'g': 7, 'took': 0.1, 'ok': True, 'grid_s': 10_000, 'books': 2, 'inplay': True, 'age_s': 1, 'mid': mid, 'spread_c': 6, 'fam30': 0.0,
                       'qb': round(bid + 0.01, 2), 'qa': round(ask - 0.01, 2), 'call_buy': 1.0, 'call_sell': -1.0, 'T': now - 500, 'bid': bid, 'ask': ask, 'live_min': live_s / 60})
        return b, b.intents.get((7, 1))

    b, it = dec(JR, 0.47, 70 * 60)                       # tennis 70 min in, buy at 45c: 13% -> placed
    assert it and it['kind'] == 'entry', it
    b, it = dec(JR, 0.67, 70 * 60)                       # buy at 65c: 22% -> skipped
    assert it is None and b.counts.get('no entry: jump risk', 0) + sum(v for k, v in b.counts.items() if 'jump risk' in k) >= 1, (it, dict(b.counts))
    b, it = dec(None, 0.67, 70 * 60)
    assert it and it['kind'] == 'entry', 'option off: placed, as before'
    b, it = dec(JR, 0.67, 70 * 60, resting=True)
    assert (7, 1) not in b.intents or b.intents[(7, 1)].get('end') is not None, 'a resting entry is pulled once its risk reaches the line (a hard reason)'
    b, it = dec(JR, 0.47, 70 * 60, resting=True)
    assert it and it['kind'] == 'entry' and it.get('end') is None, 'under the line it rests on'
    print('23. jump_risk: the fitted score exactly; at 0.20+ no entry and a resting one is pulled; under it as before; off = as before: OK')


def own_order_guard():
    """24. (29 Nov 2026, owner: "Get it fucking fixed") the real bot never pulls or re-prices an order because the book it read
    holds that same order: the book poll reads an unmarked row's best at our resting price as a cent behind it, and a decision
    that saw our order at the best keeps it for soft reasons (call, spread); hard reasons and paper mode as before."""
    import sqlite3
    b = TR.bot(real=True)
    b.cfg.update(clean_book=True, hold_entries=True, own_ghost_ms=2000)
    b.db = sqlite3.connect(':memory:')
    b.db.execute('CREATE TABLE pm_quotes(id INTEGER, ts_ms INTEGER, match_id INTEGER, outcome TEXT, bid REAL, ask REAL, bid_size REAL, ask_size REAL, '
                 'bid_depth REAL, ask_depth REAL, own INTEGER, x_bid REAL, x_ask REAL, x_bid_size REAL, x_ask_size REAL, x_bid_depth REAL, x_ask_depth REAL)')
    b.pmc, b.pm_id, b.now = PB.pm_cols(b.db, True), 0, (lambda: 10_000)
    b.intents[(7, 1)] = dict(g=7, side=1, kind='entry', price=0.44, size=20.4, funded=True, rest=9000)
    b.db.execute("INSERT INTO pm_quotes VALUES (1, 9990, 7, 'home', 0.44, 0.49, 20.4, 10, 20.4, 10, NULL, NULL, NULL, NULL, NULL, NULL, NULL)")
    b.poll_quotes()
    assert abs(b.tob[7]['bid'] - 0.43) < 1e-9 and abs(b.tob[7]['ask'] - 0.49) < 1e-9, ('an unmarked row: our bid read out', b.tob[7])
    b.db.execute("INSERT INTO pm_quotes VALUES (2, 9995, 7, 'home', 0.44, 0.49, 20.4, 10, 20.4, 10, 1, 0.40, 0.49, 30, 10, 30, 10)")
    b.poll_quotes()
    assert abs(b.tob[7]['bid'] - 0.40) < 1e-9, ('a marked row: the collector\'s clean bid, left alone', b.tob[7])
    b.db.execute("INSERT INTO pm_quotes VALUES (3, 9998, 7, 'home', 0.45, 0.49, 5, 10, 5, 10, NULL, NULL, NULL, NULL, NULL, NULL, NULL)")
    b.poll_quotes()
    assert abs(b.tob[7]['bid'] - 0.45) < 1e-9, 'someone else above us: the market, as it is'
    p = TR.bot(real=False)
    p.cfg.update(clean_book=True)
    p.db, p.pmc, p.pm_id, p.now = b.db, b.pmc, 0, (lambda: 10_000)
    p.intents[(7, 1)] = dict(b.intents[(7, 1)])
    p.poll_quotes()
    assert abs(p.tob[7]['bid'] - 0.45) < 1e-9 and p.counts.get('book: our own bid read out (not yet marked by the collector)', 0) == 0, 'paper: our orders are never in the book'

    def dec(real, best, call=-1.0, cfg=None, lots=None, kind='entry', s=1, fam=0.0):
        d = TR.bot(real=real)
        d.cfg.update(dict(dict(base_shares=20.4, strong_mult=1, min_call_c=0.0, hold_entries=True, clean_book=True, own_ghost_ms=2000, min_spread_c=5), **(cfg or {})))
        d.rules = lambda now: d.cfg
        d.model = type('M', (), {'c0': 0.642})()
        d.took, d.lat = collections.deque(maxlen=40), collections.deque(maxlen=40)
        d.games[7]['start'] = 0
        d.now = lambda: 1_000_000
        d.lots = lots or {}
        d.tob[7].update(bid=best - 0.01, ask=0.50, any=1_000_000)         # the poll already read our order out
        d.intents[(7, s)] = dict(g=7, side=s, kind=kind, price=best, size=20.4, funded=True, rest=990_000, end=None, seen=990_000, ready=990_000,
                                 as_of=990_000, call=1.0, spread_c=6, fam30=0.0, bid=best, ask=0.50)
        bid, ask = (best, 0.50) if s > 0 else (0.40, best)
        d.on_decision({'g': 7, 'took': 0.1, 'ok': True, 'grid_s': 10_000, 'books': 2, 'inplay': True, 'age_s': 1, 'mid': (bid + ask) / 2, 'spread_c': (ask - bid) * 100,
                       'fam30': fam, 'qb': round(bid + 0.01, 2), 'qa': round(ask - 0.01, 2), 'call_buy': call, 'call_sell': call, 'T': 999_500, 'bid': bid, 'ask': ask, 'live_min': 10})
        return d, d.intents.get((7, s))
    d, it = dec(True, 0.46)                            # the decision read OUR bid 46c as the market (call under the line)
    assert it and it['price'] == 0.46 and d.counts.get('entry kept: the decision read our own order in the book') == 1, (it, dict(d.counts))
    d, it = dec(True, 0.46, cfg={'no_entry_leagues': {'cs2': ['']}})
    assert it is None, 'a hard reason (league blocked) still pulls it'
    d, it = dec(False, 0.46)
    assert it is None or d.counts.get('entry kept: the decision read our own order in the book', 0) == 0, 'paper mode: as before'
    d, it = dec(True, 0.46, cfg={'clean_book': False})
    assert d.counts.get('entry kept: the decision read our own order in the book', 0) == 0, 'clean_book off: as before'
    d, it = dec(True, 0.48, kind='exit', s=-1, lots={7: [[20.4, 0.45, 900_000, 1]]}, cfg={'exit_min_spread_c': 2})
    assert it and it['kind'] == 'exit' and d.counts.get('exit kept: the decision read our own order in the book') == 1, ('our own sale narrowed the spread: kept', it, dict(d.counts))
    d, it = dec(True, 0.48, kind='exit', s=-1, lots={}, cfg={'exit_min_spread_c': 2})
    assert it is None, 'nothing held any more: the sale goes'
    print('24. own-order guard: an unmarked row reads our order out, a marked one is left alone, paper untouched; a decision that read our own '
          'order keeps it for soft reasons, hard reasons and an empty lot still pull: OK')


def soft_pulls():
    """25. (29 Nov 2026) a quiet book (no change for max_age_s while the feed is live) keeps a RESTING order; a soft reason (call,
    spread) pulls a resting order only once it has lasted soft_pull_ms; hard reasons at once; both off = as before."""
    b = TR.bot(real=True)
    b.cfg.update(max_age_s=15, hold_max_age_s=120, quiet_book_ok=True, soft_pull_ms=1500, min_spread_c=5, price_lo=0.1, price_hi=0.9)
    b.rules = lambda now: b.cfg
    b.games[7]['start'] = 0
    b.tob[7].update(bid=0.40, ask=0.46, any=100_000)
    b.intents[(7, -1)] = dict(g=7, side=-1, kind='entry', price=0.45, size=20.4, funded=True)
    b.feed_ts = 119_000                                  # the feed is live (another game changed 1 s ago)
    assert b.eligible(7, 120_000), 'a quiet game (20 s) with our order resting, live feed: eligible'
    b.feed_ts = 100_000
    assert not b.eligible(7, 120_000), 'the whole feed is 20 s old: not eligible (a dead feed)'
    b.feed_ts = 119_000
    b.intents[(7, -1)]['funded'] = False
    assert not b.eligible(7, 120_000), 'nothing of ours resting: a fresh entry needs a fresh book'
    b.intents[(7, -1)]['funded'] = True
    b.cfg['quiet_book_ok'] = False
    assert not b.eligible(7, 120_000), 'quiet_book_ok off: as before'
    it = b.intents[(7, -1)]
    assert b.soft_wait((7, -1), it, 'call at or under the line', 1000) and b.soft_wait((7, -1), it, 'call at or under the line', 2000)
    assert not b.soft_wait((7, -1), it, 'call at or under the line', 2600), 'a soft reason that lasted 1.6 s: pulled'
    assert not b.soft_wait((7, 1), dict(it, side=1), 'league blocked', 5000), 'a hard reason: at once'
    b.soft_since = {}
    assert b.soft_wait((7, -1), it, 'spread under 5c (4c)', 10_000) and b.soft_wait((7, -1), it, 'spread under 5c (4c)', 13_000), 'last seen 3 s ago: the wait starts again'
    b.cfg['soft_pull_ms'] = 0
    assert not b.soft_wait((7, -1), it, 'call at or under the line', 20_000), 'soft_pull_ms 0: as before'
    print('25. quiet book + soft pulls: a resting order survives a quiet book in a live feed and a soft reason under 1.5 s; dead feed, '
          'hard reasons and the options off: as before: OK')


if __name__ == '__main__':
    queue_behind()
    partial_rest()
    throttle_as_real()
    no_self_outbid()
    clean_book_reads()
    reprice_wait()
    jump_risk()
    own_order_guard()
    soft_pulls()
    print('all OK')
