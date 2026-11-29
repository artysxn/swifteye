"""Checks of the bot's real-money bookkeeping, with no collector and no exchange:  python -I tools/maker/test_real.py

1. A fill the collector reports is booked on the right side at the right price (buying the away token = selling
   home), and the cash moves as the real dollars do.
2. The order a real bot would send for an intent: entries buy the token of their side, exits sell the token held.
3. In real mode a public trade never creates a fill (fills come from the collector only).
4. The program refuses to start in real mode while the collector's Real switch is off (run by hand, see the end)."""
import collections
import os
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import paperbot as PB  # noqa: E402


def bot(real=True):
    b = PB.Bot.__new__(PB.Bot)
    b.a = type('A', (), {'data': tempfile.mkdtemp(prefix='maker-test-')})()
    b.cfg = dict(PB.DEFAULTS)
    b.real, b.tag, b.offset = real, 'real_' if real else '', 0.0
    b.tokens = {'7': {'home_token': '111', 'away_token': '222'}}
    b.games = {7: {'title': 'A v B', 'sport': 'cs2', 'home_token': '111', 'away_token': '222'}}
    b.meta = {'7': {'title': 'A v B'}}
    b.cash, b.lots, b.last_fill = 100.0, {}, {}
    b.locked, b.pairs = {}, {}
    b.closed_n, b.closed_won, b.closed_pnl = 0, 0, 0.0
    b.day_pnl = collections.defaultdict(lambda: [0, 0, 0.0])
    b.counts = collections.Counter()
    b.intents, b.hist = {}, collections.defaultdict(lambda: collections.deque(maxlen=40))
    b.tob = {7: {'bid': 0.44, 'ask': 0.50, 'ts': 0, 'any': 0, 'h': collections.deque()}}
    b.ws_state = {'trades': 0, 'buy_n': 0, 'buy_above': 0}
    b.x_seq, b.settled_tokens, b.started = 0, [], 0
    b.real_entries = set()
    return b


def near(a, b):
    assert abs(a - b) < 1e-9, (a, b)


def fills():
    b = bot()
    f = lambda seq, token, buy, price, shares, key: {'seq': seq, 'ts_ms': 1000 * seq, 'key': key, 'token': token, 'buy': buy, 'price': price, 'shares': shares, 'order_id': f'0x{seq}', 'kind': 'entry'}
    # buy 20 home at 45c: $9 leaves, 20 home shares held
    b.on_real_fill(f(1, '111', True, 0.45, 20.0, '7:1'))
    near(b.cash, 91.0)
    assert b.lots[7] == [[20.0, 0.45, 1000, 1]], b.lots
    # sell them at 50c: $10 back, $1 made, nothing held
    b.on_real_fill(f(2, '111', False, 0.50, 20.0, '7:-1'))
    near(b.cash, 101.0)
    near(b.closed_pnl, 1.0)
    assert b.lots[7] == [] and b.closed_n == 1 and b.closed_won == 1
    # buy 10 of the AWAY token at 60c = selling home at 40c: $6 leaves
    b.on_real_fill(f(3, '222', True, 0.60, 10.0, '7:-1'))
    near(b.cash, 95.0)
    assert b.lots[7][0][3] == -1
    near(b.lots[7][0][1], 0.40)
    near(b.pos(7), -10.0)
    # sell the away token at 65c (in home terms: bought back at 35c): $6.50 back, 50c made
    b.on_real_fill(f(4, '222', False, 0.65, 10.0, '7:1'))
    near(b.cash, 101.5)
    near(b.closed_pnl, 1.5)
    assert b.lots[7] == []
    # a fill for a token of another game is never booked
    try:
        b.on_real_fill(f(5, '999', True, 0.5, 5.0, '7:1'))
        raise SystemExit('a fill for an unknown token was booked')
    except ValueError:
        pass
    near(b.cash, 101.5)
    print('1. fills from the collector are booked on the right side and the cash matches the real dollars: OK')


def orders():
    b = bot()
    it = lambda side, kind, price, size: dict(g=7, side=side, kind=kind, price=price, size=size, funded=True)
    # entry buy home at 45c -> BUY the home token at 45c
    i1 = it(1, 'entry', 0.45, 20.0)
    b.order_action('place', i1, 1)
    assert (i1['order']['token'], i1['order']['side'], i1['order']['price']) == ('111', 'BUY', 0.45), i1['order']
    # entry sell home at 49c -> BUY the away token at 51c
    i2 = it(-1, 'entry', 0.49, 10.0)
    b.order_action('place', i2, 1)
    assert (i2['order']['token'], i2['order']['side'], i2['order']['price']) == ('222', 'BUY', 0.51), i2['order']
    # holding home: the exit sells the home token at its price
    b.lots = {7: [[20.0, 0.45, 0, 1]]}
    i3 = it(-1, 'exit', 0.52, 20.0)
    b.order_action('place', i3, 1)
    assert (i3['order']['token'], i3['order']['side'], i3['order']['price']) == ('111', 'SELL', 0.52), i3['order']
    # holding away (short home): the exit sells the away token at 1 - price
    b.lots = {7: [[10.0, 0.40, 0, -1]]}
    i4 = it(1, 'exit', 0.36, 10.0)
    b.order_action('place', i4, 1)
    assert (i4['order']['token'], i4['order']['side'], i4['order']['price']) == ('222', 'SELL', 0.64), i4['order']
    assert all(i['order']['post_only'] for i in (i1, i2, i3, i4))
    print('2. the orders a real bot sends: entries buy the token of their side, exits sell the token held: OK')


def no_guessed_fills():
    b = bot()
    b.intents[(7, 1)] = dict(g=7, side=1, kind='entry', price=0.45, size=20.0, funded=True, rest=0, end=None, call=1.0, spread_c=6.0, fam30=0, bid=0.44, ask=0.50, as_of=0)
    b.on_trade((5000, 7, -1, 0.44, 50.0))            # a taker sells home at 44c: on paper this would fill our 45c bid
    assert b.lots == {} and b.cash == 100.0, (b.lots, b.cash)
    p = bot(real=False)
    p.intents[(7, 1)] = dict(b.intents[(7, 1)])
    p.on_trade((5000, 7, -1, 0.44, 50.0))
    assert p.lots[7] and p.cash < 100.0
    print('3. in real mode a public trade never becomes a fill (on paper the same trade does): OK')


def entry_cap():
    b = bot()
    b.cfg['real_max_entries'] = 2
    b.close_intent = lambda key, now: b.intents.pop(key, None)
    b.now = lambda: 0
    f = lambda seq, token, buy, price, shares, key, kind, oid: {'seq': seq, 'ts_ms': 1000 * seq, 'key': key, 'token': token, 'buy': buy, 'price': price, 'shares': shares, 'order_id': oid, 'kind': kind}
    rest = lambda: {(7, 1): dict(kind='entry'), (8, -1): dict(kind='entry'), (9, 1): dict(kind='exit')}
    b.on_real_fill(f(1, '111', True, 0.45, 2.0, '7:1', 'entry', 'A'))          # part of order A
    b.on_real_fill(f(2, '111', True, 0.45, 3.0, '7:1', 'entry', 'A'))          # the rest of order A: still ONE entry
    b.on_real_fill(f(3, '111', False, 0.50, 5.0, '7:-1', 'exit', 'X'))         # an exit never counts
    assert len(b.real_entries) == 1 and not b.real_cap_hit(), b.real_entries
    b.intents = rest()
    b.on_real_fill(f(4, '222', True, 0.60, 5.0, '7:-1', 'entry', 'B'))         # the second entry order: cap reached
    assert b.real_cap_hit()
    assert set(b.intents) == {(9, 1)}, b.intents                                # every entry order pulled at once, the exit stays
    p = bot(real=False)
    p.cfg['real_max_entries'] = 2
    p.real_entries = {'A', 'B', 'C'}
    assert not p.real_cap_hit()                                                  # paper is never capped
    print('4. the real entry cap: part fills of one order count once, exits never; at the cap every entry order is pulled and exits stay; paper is never capped: OK')


def hold_rule():
    """hold_entries: a resting entry survives soft reasons, never chases its own price, and still goes on hard reasons."""
    def mk(hold, line=0.0):
        b = bot(real=False)
        b.cfg.update(hold_entries=hold, min_call_c=line, base_shares=5, strong_mult=1)
        b.model = type('M', (), {'c0': 0.642})()
        b.took, b.lat = collections.deque(maxlen=40), collections.deque(maxlen=40)
        b.games[7]['start'] = 0
        b.now = lambda: 1_000_000
        b.tob[7].update(bid=0.44, ask=0.50, any=1_000_000)
        return b
    def dec(b, bid, ask, fam=0.0, call=1.0, late=10, ok=True):
        b.tob[7].update(bid=bid, ask=ask, any=1_000_000)
        b.on_decision({'g': 7, 'took': 0.1, 'ok': ok, 'grid_s': 10_000, 'books': 2, 'inplay': True, 'age_s': 1, 'mid': (bid + ask) / 2,
                       'spread_c': round((ask - bid) * 100), 'fam30': fam, 'qb': round(bid + 0.01, 2), 'qa': round(ask - 0.01, 2),
                       'call_buy': call, 'call_sell': -1.0, 'T': 999_500, 'bid': bid, 'ask': ask, 'live_min': late})
        return b.intents.get((7, 1))
    # without the rule: an entry resting at 45c is pulled when the spread narrows to 4c
    b = mk(False)
    assert dec(b, 0.44, 0.50)['price'] == 0.45
    assert dec(b, 0.44, 0.48) is None
    # with it: kept at 4c; pulled at 3c
    b = mk(True)
    it = dec(b, 0.44, 0.50)
    assert dec(b, 0.44, 0.48) is it and b.counts['entry kept (hold): spread under 5c (4c)'] == 1, dict(b.counts)
    assert dec(b, 0.45, 0.48) is it          # 3c recorded with the best at OUR price (real: our own order): the market's is 4c: kept
    b = mk(True); it = dec(b, 0.44, 0.50)
    assert dec(b, 0.44, 0.47) is None        # 3c: pulled
    # no chasing: the best bid comes up to our 45c with a 5c spread; a fresh order would go to 46c; we stay at 45c
    b = mk(True); it = dec(b, 0.44, 0.50)
    assert dec(b, 0.45, 0.50) is it and it['price'] == 0.45 and b.counts['entry kept (hold): the best is at our price'] == 1
    # outbid: the best bid goes to 46c, above ours: re-priced to 47c
    b = mk(True); dec(b, 0.44, 0.50)
    assert dec(b, 0.46, 0.52)['price'] == 0.47
    # hard reasons pull at once: bookmakers against, late in the game, no decision
    for kw in (dict(fam=-1.0), dict(late=200), dict(ok=False)):
        b = mk(True); dec(b, 0.44, 0.50)
        b.games[7]['sport'] = 'tennis'
        assert dec(b, 0.44, 0.48, **kw) is None, kw
    # the call: entered above 0.75c, kept down to 0.5c (margin 0.25), pulled below
    b = mk(True, line=0.75); it = dec(b, 0.44, 0.50, call=1.0)
    assert dec(b, 0.44, 0.50, call=0.6) is it
    assert dec(b, 0.44, 0.50, call=0.4) is None
    # EXITS (second real run, 26 Nov: the exit walked down 80c, 79c, ... 73c chasing its own offer): holding 5 home shares,
    # the exit sells at one cent under the ask; once our offer IS the best ask it stays where it is
    b = mk(True)
    b.lots = {7: [[5.0, 0.30, 0, 1]]}
    def dec_x(b, bid, ask, fam=0.0):
        b.tob[7].update(bid=bid, ask=ask, any=1_000_000)
        b.on_decision({'g': 7, 'took': 0.1, 'ok': True, 'grid_s': 10_000, 'books': 2, 'inplay': True, 'age_s': 1, 'mid': (bid + ask) / 2,
                       'spread_c': round((ask - bid) * 100), 'fam30': fam, 'qb': round(bid + 0.01, 2), 'qa': round(ask - 0.01, 2),
                       'call_buy': -1.0, 'call_sell': -1.0, 'T': 999_500, 'bid': bid, 'ask': ask, 'live_min': 10})
        return b.intents.get((7, -1))
    x = dec_x(b, 0.30, 0.40)
    assert x['kind'] == 'exit' and x['price'] == 0.39
    assert dec_x(b, 0.30, 0.39) is x and x['price'] == 0.39          # our offer is the best ask: no step down to 38c
    assert b.counts['exit kept (hold): the best is at our price'] == 1
    assert dec_x(b, 0.37, 0.39) is x                                   # 2c recorded with our offer at the best = 3c market: still offered
    b2 = mk(False); b2.lots = {7: [[5.0, 0.30, 0, 1]]}
    dec_x(b2, 0.30, 0.40)
    assert dec_x(b2, 0.30, 0.39)['price'] == 0.38                      # without the rule: the old chase
    print('5. the hold rule: kept on a 4c spread, a quiet-book or a call just under the line; never re-priced to chase our own price; re-priced when outbid; pulled on 3c and on every hard reason; an exit no longer walks down chasing its own offer: OK')


def handoff():
    """The message for the keeper carries paper's one-fill-a-minute rule, and a reply applied twice books its fills once
    (duo.py sends from a thread: replies can repeat fills the bot has already seen)."""
    b = bot()
    b.cfg.update(mirror=False, throttle_s=60)
    b.save = lambda: None
    b.x, b.x_ms, b.x_wait = {}, collections.deque(maxlen=40), 0.0
    body = b.sync_body()
    assert body['mode'] == 'real' and body['throttle_ms'] == 60_000 and body['orders'] == [] and body['since'] == 0, body
    f = {'seq': 1, 'ts_ms': 1000, 'key': '7:1', 'token': '111', 'buy': True, 'price': 0.45, 'shares': 5.0, 'order_id': '0x1', 'kind': 'entry'}
    r = {'ok': True, 'fills': [f], 'refused': []}
    b.sync_apply(r, 3.0)
    b.sync_apply(r, 3.0)
    assert b.lots[7] == [[5.0, 0.45, 1000, 1]] and b.x_seq == 1, (b.lots, b.x_seq)
    b.sync_apply(None, 0.0, RuntimeError('keeper busy'))
    assert b.counts['order keeper: calls failed'] == 1 and b.lots[7] == [[5.0, 0.45, 1000, 1]]
    p = bot(real=False)
    p.cfg.update(mirror=False)
    assert p.sync_body() is None                       # a paper bot without mirror hands nothing over
    print('6. the hand-off message carries "one fill a side a game a minute"; a reply applied twice books its fill once; a failed call books nothing: OK')


def reconcile_and_fallback():
    """Real holdings cut to the keeper's (sold by hand / settled), never raised; and real_check refuses a collector that is
    off or silent (the bot then runs on paper instead of exiting)."""
    b = bot()
    b.save = lambda: None
    b.lots = {7: [[5.0, 0.45, 1, 1], [5.0, 0.47, 2, 1]], 8: [[3.0, 0.5, 3, 1]]}
    b.tokens['8'] = {'home_token': '333', 'away_token': '444'}
    b.reconcile_lots({'111': {'shares': 7.0}})                 # game 7: 10 home counted, 7 held; game 8: none held
    assert b.lots[7] == [[2.0, 0.45, 1, 1], [5.0, 0.47, 2, 1]] and 8 not in b.lots, b.lots
    b.reconcile_lots({'111': {'shares': 50.0}})                # never raised
    assert sum(l[0] for l in b.lots[7]) == 7.0
    assert PB.real_check({'real': True}) == (True, '')
    assert PB.real_check({'real': False})[0] is False and 'OFF' in PB.real_check({'real': False})[1]
    assert PB.real_check({'_err': 'refused'})[0] is False
    print('7. real holdings follow the account (cut, oldest first, never raised); Real off or a silent collector = run on paper: OK')


def sizes_and_books():
    """26 Nov 2026 (a buy of 5 settled as 4.9963 and could never be sold; a doubled holding was over the keeper's order limit):
    buys of 5.1, a sale offers 0.02 less than booked, the hundredths left behind neither get an order nor block an entry,
    and one share of each side of a game is no difference between the bot's books and the keeper's."""
    b = bot()
    assert b.exit_size(5.0) == 5.0 and b.exit_size(-10.0) == 10.0 and b.exit_size(3.11) == 3.11     # without the setting: as before
    b.cfg.update(exit_keep_shares=0.02, base_shares=5.1, strong_mult=1)
    for held, offered in ((5.1, 5.08), (-10.2, 10.18), (5.0, 5.0), (10.0, 9.98), (5.12, 5.1), (5.01, 5.0), (9.9963, 9.97)):
        near(b.exit_size(held), offered)

    def mk(lots):
        b = bot()
        b.cfg.update(exit_keep_shares=0.02, base_shares=5.1, strong_mult=1, min_call_c=0.0)
        b.model = type('M', (), {'c0': 0.642})()
        b.took, b.lat = collections.deque(maxlen=40), collections.deque(maxlen=40)
        b.games[7]['start'] = 0
        b.now = lambda: 1_000_000
        b.lots = {7: [[sh, 0.45, 900_000, 1] for sh in lots]}
        b.tob[7].update(bid=0.44, ask=0.50, any=1_000_000)
        b.on_decision({'g': 7, 'took': 0.1, 'ok': True, 'grid_s': 10_000, 'books': 2, 'inplay': True, 'age_s': 1, 'mid': 0.47, 'spread_c': 6, 'fam30': 0.0,
                       'qb': 0.45, 'qa': 0.49, 'call_buy': 1.0, 'call_sell': -1.0, 'T': 999_500, 'bid': 0.44, 'ask': 0.50, 'live_min': 10})
        return b.intents.get((7, 1)), b.intents.get((7, -1))
    buy, sell = mk([])
    assert buy and buy['kind'] == 'entry' and abs(buy['size'] - 5.1) < 1e-9 and sell is None, (buy, sell)
    buy, sell = mk([5.1])                                   # one buy held: its sale offers 5.08, a second buy of 5.1 is still wanted
    assert sell and sell['kind'] == 'exit' and abs(sell['size'] - 5.08) < 1e-9, sell
    assert buy and buy['kind'] == 'entry' and abs(buy['size'] - 5.1) < 1e-9, buy
    buy, sell = mk([5.1, 5.1])                              # two buys held: one sale of 10.18, no third buy
    assert sell and abs(sell['size'] - 10.18) < 1e-9 and buy is None, (buy, sell)
    buy, sell = mk([0.02])                                  # what a sale left behind: no order for it, and a fresh entry as if nothing were held
    assert sell is None and buy and buy['kind'] == 'entry' and abs(buy['size'] - 5.1) < 1e-9, (buy, sell)
    buy, sell = mk([0.02, 5.1])                             # ... and the second buy on top of it is not stopped by the cap
    assert sell and abs(sell['size'] - 5.1) < 1e-9 and buy and buy['kind'] == 'entry', (buy, sell)
    buy, sell = mk([0.02, 5.1, 5.1])
    assert sell and abs(sell['size'] - 10.2) < 1e-9 and buy is None, (buy, sell)
    buy, sell = mk([3.11])                                  # a part fill under 5: no sale (Polymarket's smallest order), topped up by an entry
    assert sell is None and buy and buy['kind'] == 'entry', (buy, sell)

    tk = {'7': {'home_token': '111', 'away_token': '222'}}
    assert PB.books_diff({'111': 0.52}, {'111': 5.0, '222': 4.48}, tk) == 0          # 4.48 pairs: no difference
    assert PB.books_diff({'111': 0.52}, {'111': 5.0}, tk) == 1
    assert PB.books_diff({'111': 0.02}, {'111': 0.02}, tk) == 0
    assert PB.books_diff({'111': 5.1}, {'111': 5.1, '999': 5.0}, tk) == 1            # a token of no known game counts by itself
    assert PB.books_diff({}, {}, tk) == 0
    print('8. buys of 5.1: a sale offers 0.02 less (5.08, 10.18), never under 5; the hundredths left get no order and block no entry; a pair of both sides is no difference in the books: OK')


def early_rule():
    """26 Nov 2026: early_cutoff_min {'hockey': 60}: no entry in a hockey game's first hour; at 70 minutes the entry is wanted,
    and other sports are never held back by it."""
    def mk(sport, live_min):
        b = bot(real=False)
        b.cfg.update(base_shares=5.1, strong_mult=1, min_call_c=0.0, early_cutoff_min={'hockey': 60})
        b.model = type('M', (), {'c0': 0.642})()
        b.took, b.lat = collections.deque(maxlen=40), collections.deque(maxlen=40)
        b.games[7].update(start=0, sport=sport)
        b.now = lambda: 1_000_000
        b.tob[7].update(bid=0.44, ask=0.50, any=1_000_000)
        b.on_decision({'g': 7, 'took': 0.1, 'ok': True, 'grid_s': 10_000, 'books': 2, 'inplay': True, 'age_s': 1, 'mid': 0.47, 'spread_c': 6, 'fam30': 0.0,
                       'qb': 0.45, 'qa': 0.49, 'call_buy': 1.0, 'call_sell': -1.0, 'T': 999_500, 'bid': 0.44, 'ask': 0.50, 'live_min': live_min})
        return b.intents.get((7, 1)), b.counts
    it, cnt = mk('hockey', 30)
    assert it is None and cnt['no entry: early in the game'] == 1, (it, dict(cnt))
    it, _ = mk('hockey', 70)
    assert it and it['kind'] == 'entry', it
    it, _ = mk('cs2', 5)
    assert it and it['kind'] == 'entry', it
    print('9. the early rule: no hockey entry in the first hour, wanted at 70 minutes; other sports never held back: OK')


def queue_rule():
    """26 Nov 2026: shares already at our price when we join are ahead of us: a trade AT our price fills them first; a trade
    THROUGH our price clears the level and fills us; an order that beats the best price has nobody ahead."""
    def mk(bid, bsz):
        b = bot(real=False)
        b.cfg.update(fill_tol_c=0.25, queue_ahead=True, paper_like_real=True, throttle_s=0, order_delay_ms=300)
        b.tob[7].update(bid=bid, ask=0.50, bsz=bsz, asz=10.0, any=0)
        it = dict(g=7, side=1, kind='entry', price=0.44, size=5.0, funded=False, rest=None, end=None, seen=0, ready=0, as_of=0, call=1.0, spread_c=6, fam30=0, bid=bid, ask=0.5)
        b.intents[(7, 1)] = it
        b.fund(0)
        return b, it
    b, it = mk(0.44, 50.0)
    assert it['funded'] and abs(it['ahead'] - 50) < 1e-9, it
    b.on_trade((1000, 7, -1, 0.44, 30.0))
    assert not b.lots.get(7), 'the queue ahead takes the first 30'
    b.on_trade((1500, 7, -1, 0.44, 30.0))
    assert b.lots.get(7) and abs(b.lots[7][0][0] - 5.0) < 1e-9, b.lots
    b, it = mk(0.44, 50.0)
    b.on_trade((1000, 7, -1, 0.43, 3.0))
    assert b.lots.get(7) and abs(b.lots[7][0][0] - 3.0) < 1e-9, 'a trade through our price fills us whatever the queue'
    b, it = mk(0.43, 50.0)
    assert it['ahead'] == 0.0, 'our price beats the best: nobody ahead'
    b.on_trade((1000, 7, -1, 0.44, 2.0))
    assert b.lots.get(7) and abs(b.lots[7][0][0] - 2.0) < 1e-9
    print('10. the queue: a trade at our price fills those ahead first, a trade through it fills us; beating the best = first in line: OK')


def narrow_rule():
    """27 Nov 2026 (night tests): narrow_spread_c 4 / narrow_min_call_c 1.0: in a 4c spread an entry only above a call of 1.0c
    (in 5c+ the usual 0.75c line); a 3c spread never; the game stays eligible in a 4c spread (so it is decided)."""
    def mk(bid, ask, call):
        b = bot(real=False)
        b.cfg.update(base_shares=5.1, strong_mult=1, min_call_c=0.75, min_spread_c=5, narrow_spread_c=4, narrow_min_call_c=1.0)
        b.model = type('M', (), {'c0': 0.642})()
        b.took, b.lat = collections.deque(maxlen=40), collections.deque(maxlen=40)
        b.games[7].update(start=0, sport='tennis')
        b.now = lambda: 1_000_000
        b.tob[7].update(bid=bid, ask=ask, any=1_000_000)
        sp = round((ask - bid) * 100)
        b.on_decision({'g': 7, 'took': 0.1, 'ok': True, 'grid_s': 10_000, 'books': 2, 'inplay': True, 'age_s': 1, 'mid': (bid + ask) / 2, 'spread_c': sp, 'fam30': 0.0,
                       'qb': round(bid + 0.01, 2), 'qa': round(ask - 0.01, 2), 'call_buy': call, 'call_sell': -1.0, 'T': 999_500, 'bid': bid, 'ask': ask, 'live_min': 20})
        return b.intents.get((7, 1)), b
    it, b = mk(0.44, 0.48, 0.9)
    assert it is None and b.eligible(7, 1_000_000), it                 # 4c, call 0.9: no entry, but decided
    it, _ = mk(0.44, 0.48, 1.1)
    assert it and it['kind'] == 'entry' and abs(it['price'] - 0.45) < 1e-9, it     # 4c, call 1.1: a cent inside, 3c off the ask... 2c
    it, _ = mk(0.44, 0.49, 0.8)
    assert it and it['kind'] == 'entry', it                             # 5c: the usual 0.75c line
    it, b = mk(0.44, 0.47, 5.0)
    assert it is None and not b.eligible(7, 1_000_000), it              # 3c: never
    print('11. narrow spreads: a 4c spread takes an entry only above 1.0c (5c+ above 0.75c), a 3c spread never: OK')


def model_exit():
    """27 Nov 2026 (night tests): exit_min_call_c -1.0: holding home shares, the sale rests only where the model's call for a
    fill on the selling side (call_sell) is above -1c; at -1.5c no sale is offered (the model expects the price to go our way)."""
    def mk(call_sell):
        b = bot(real=False)
        b.cfg.update(base_shares=5.1, strong_mult=1, min_call_c=0.75, exit_min_call_c=-1.0, smart_exit=True, exit_keep_shares=0.02)
        b.model = type('M', (), {'c0': 0.642})()
        b.took, b.lat = collections.deque(maxlen=40), collections.deque(maxlen=40)
        b.games[7].update(start=0, sport='tennis')
        b.now = lambda: 1_000_000
        b.tob[7].update(bid=0.44, ask=0.50, any=1_000_000)
        b.lots[7] = [[5.1, 0.45, 900_000, 1]]
        b.on_decision({'g': 7, 'took': 0.1, 'ok': True, 'grid_s': 10_000, 'books': 2, 'inplay': True, 'age_s': 1, 'mid': 0.47, 'spread_c': 6, 'fam30': 0.0,
                       'qb': 0.45, 'qa': 0.49, 'call_buy': -1.0, 'call_sell': call_sell, 'T': 999_500, 'bid': 0.44, 'ask': 0.50, 'live_min': 20})
        return b.intents.get((7, -1))
    it = mk(-1.5)
    assert it is None, it
    it = mk(-0.5)
    assert it and it['kind'] == 'exit' and abs(it['price'] - 0.49) < 1e-9 and abs(it['size'] - 5.08) < 1e-9, it
    print('12. the model exit: holding, no sale offered while the selling side\'s call is -1c or lower; above it the sale rests a cent inside: OK')


def real_mechanics():
    """27 Nov 2026 (paper = real): (a) a sale tried within exit_settle_ms of the buy is refused as real refuses it and rests
    exit_retry_ms later; after that it rests at once; (b) an entry the keeper's per-token cap would refuse is not placed;
    (c) an entry that nets the other side's lot locks a dollar a share until the result, and the result gives it back."""
    def exit_at(now, lf):
        b = bot(real=False)
        b.cfg.update(paper_like_real=True, exit_settle_ms=650, exit_retry_ms=5000, queue_ahead=False)
        b.last_fill[(7, 1)] = lf
        it = dict(g=7, side=-1, kind='exit', price=0.49, size=5.0, funded=False, rest=None, end=None, seen=now, ready=now, as_of=now, call=0.0, spread_c=6, fam30=0, bid=0.44, ask=0.5)
        b.intents[(7, -1)] = it
        b.fund(now)
        return it, b.counts
    it, cnt = exit_at(1_000_400, 1_000_000)
    assert it['funded'] and it['rest'] == 1_005_400 and cnt['sales refused: the shares not in the wallet yet (as real; retried)'] == 1, it
    it, _ = exit_at(1_000_700, 1_000_000)
    assert it['funded'] and it['rest'] == 1_000_700, it

    def capped(lot, pairs, net):
        b = bot(real=False)
        b.cfg.update(keeper_max_position_shares=11, keeper_cap_net=net, paper_like_real=True, queue_ahead=False)
        b.lots[7] = [[lot, 0.60, 0, 1]]
        b.pairs[7] = pairs
        for side in (1, -1):
            b.intents[(7, side)] = dict(g=7, side=side, kind='entry', price=0.45 if side > 0 else 0.49, size=5.1, funded=False, rest=None, end=None, seen=0, ready=0, as_of=0, call=1.0, spread_c=6, fam30=0, bid=0.44, ask=0.5)
        b.fund(0)
        return b.intents[(7, 1)]['funded'], b.intents[(7, -1)]['funded']
    assert capped(4.58, 5.0, False) == (False, True)       # Dinamo 9.58 + Salavat 5.0 (26 Nov 16:01), the keeper before 27 Nov: refused
    assert capped(4.58, 5.0, True) == (True, True)         # the keeper since 27 Nov counts the pair net: 4.58 + 5.1 <= 11
    assert capped(9.58, 0.0, True) == (False, True)        # 9.58 of one token, no pair: still refused

    b = bot(real=False)
    b.cfg.update(pair_cash_lock=True)
    b.lots[7] = [[3.0, 0.40, 0, 1]]                              # 3 home shares (a part fill)
    b.cash = 50.0
    b.apply(7, -1, 5.1, 0.45, 1000, 'exit fill', kind='entry')    # an entry on the other side: real buys 5.1 away at 55c
    near(b.cash, 50.0 + 3.0 * 0.45 - 3.0 - 2.1 * 0.55)          # the pair's $3 is locked; the 2.1 new away shares cost 55c
    near(b.locked[7], 3.0); near(b.pairs[7], 3.0)
    b.tob[7].update(bid=0.99, ask=None, any=0)
    b.decided_since = {7: (0, 1.0)}
    b.settle(10_000_000)
    near(b.cash, 50.0 + 3.0 * 0.45 - 3.0 - 2.1 * 0.55 + 3.0 + 0.0)   # home won: the pair pays $3, the away shares $0
    assert not b.locked and not b.pairs
    print('13. paper = real: a sale tried in the first 0.65 s is refused and rests 5 s later; the keeper\'s per-token cap (pairs net since 27 Nov); a pair\'s dollar locked until the result: OK')


def league_block():
    """28 Nov 2026 (owner: "Veto those"): no_entry_leagues {'hockey': ['AHL', 'NHL', 'American Hockey']}: no new entry in those
    leagues (a resting entry there is pulled), other hockey leagues and other sports untouched, and a held lot's sale still rests."""
    def mk(sport, league, held=False):
        b = bot(real=False)
        b.cfg.update(base_shares=5.1, strong_mult=1, min_call_c=0.0, no_entry_leagues={'hockey': ['AHL', 'NHL', 'American Hockey']})
        b.model = type('M', (), {'c0': 0.642})()
        b.took, b.lat = collections.deque(maxlen=40), collections.deque(maxlen=40)
        b.games[7].update(start=0, sport=sport, league=league)
        b.now = lambda: 1_000_000
        b.tob[7].update(bid=0.44, ask=0.50, any=1_000_000)
        if held:
            b.lots[7] = [[5.1, 0.40, 900_000, 1]]
        b.on_decision({'g': 7, 'took': 0.1, 'ok': True, 'grid_s': 10_000, 'books': 2, 'inplay': True, 'age_s': 1, 'mid': 0.47, 'spread_c': 6, 'fam30': 0.0,
                       'qb': 0.45, 'qa': 0.49, 'call_buy': 1.0, 'call_sell': 1.0, 'T': 999_500, 'bid': 0.44, 'ask': 0.50, 'live_min': 90})
        return b.intents, b.counts
    its, cnt = mk('hockey', 'AHL')
    assert not its and cnt['no entry: league blocked'] == 1, (its, dict(cnt))
    its, _ = mk('hockey', 'USA - American Hockey League')
    assert not its, its
    its, _ = mk('hockey', 'NHL / Regular season')
    assert not its, its
    its, _ = mk('hockey', 'Finland / Liiga')
    assert its.get((7, 1)) and its[(7, 1)]['kind'] == 'entry', its
    its, _ = mk('basketball', 'NCAAB')
    assert its.get((7, 1)) and its[(7, 1)]['kind'] == 'entry', its
    its, _ = mk('hockey', 'AHL', held=True)
    assert its.get((7, -1)) and its[(7, -1)]['kind'] == 'exit' and not any(v['kind'] == 'entry' for v in its.values()), its
    print('14. the league block: no entry in AHL / NHL / American Hockey League games, other leagues and sports untouched, a held lot still offered for sale: OK')


def wind_down():
    """28 Nov 2026 (owner): the smooth end of a real run. Winding down: no new entry; a lot that a sale at the quickest resting price
    (a cent above the best bid) closes above its cost is offered there at once, whatever the model says; a lot that is not ahead keeps
    the usual rules (held while the model's call says hold, else the usual sale a cent inside); with nothing sellable held and
    nothing resting, Real is switched off."""
    def mk(lot_px=None, call_sell=-5.0):
        b = bot(real=False)
        b.cfg.update(base_shares=5.1, strong_mult=1, min_call_c=0.0, exit_min_call_c=-1.0)
        b.model = type('M', (), {'c0': 0.642})()
        b.took, b.lat = collections.deque(maxlen=40), collections.deque(maxlen=40)
        b.games[7].update(start=0, sport='cs2', league='x')
        b.now = lambda: 1_000_000
        b.tob[7].update(bid=0.44, ask=0.50, any=1_000_000)
        b.winding = True
        if lot_px is not None:
            b.lots[7] = [[5.1, lot_px, 900_000, 1]]
        b.on_decision({'g': 7, 'took': 0.1, 'ok': True, 'grid_s': 10_000, 'books': 2, 'inplay': True, 'age_s': 1, 'mid': 0.47, 'spread_c': 6, 'fam30': 0.0,
                       'qb': 0.45, 'qa': 0.49, 'call_buy': 2.0, 'call_sell': call_sell, 'T': 999_500, 'bid': 0.44, 'ask': 0.50, 'live_min': 90})
        return b.intents, b.counts
    its, cnt = mk()
    assert not its and cnt['no entry: winding down'] == 1, (its, dict(cnt))
    its, cnt = mk(lot_px=0.40, call_sell=-5.0)          # bought at 40c, a sale at 45c is ahead: offered at once although the model says hold
    assert its.get((7, -1)) and its[(7, -1)]['kind'] == 'exit' and abs(its[(7, -1)]['price'] - 0.45) < 1e-9 and (7, 1) not in its, its
    its, cnt = mk(lot_px=0.60, call_sell=-5.0)          # bought at 60c, not ahead, the model says hold: wait
    assert not its, its
    its, cnt = mk(lot_px=0.60, call_sell=+1.0)          # not ahead, the model does not hold: the usual sale a cent inside the ask
    assert its.get((7, -1)) and abs(its[(7, -1)]['price'] - 0.49) < 1e-9, its
    b = bot(real=True)
    b.xurl = 'http://keeper.test'
    sent = []
    PB.http_post = lambda url, body, timeout=4: sent.append((url, body)) or {}
    b.t_wind, b.winding, b.wind_done = 0.0, False, False
    open(os.path.join(b.a.data, 'WIND_DOWN'), 'w').close()
    b.lots[7] = [[10.2, 0.40, 900_000, 1]]
    b.wind_tick(1_000_000)
    assert b.winding and not sent, (b.winding, sent)
    b.lots[7] = [[0.02, 0.40, 900_000, 1]]
    b.intents.clear()
    b.t_wind = 0.0
    b.wind_tick(1_000_000)
    assert sent and sent[-1][0].endswith('/maker/real') and sent[-1][1] == {'real': False} and b.wind_done, sent
    assert os.path.exists(os.path.join(b.a.data, 'WIND_DOWN.done'))
    print('15. winding down: no new entry; a lot ahead offered at once (45c on a 40c lot, model ignored); not ahead: held while the model holds, else the usual sale; nothing sellable left: Real switched off: OK')


def evening_rules():
    """28 Nov 2026 (MK1): evening_rules lay FHX's settings over the config from 20:00 to midnight only: at 15:00 a hockey game
    30 minutes in gets no entry (the first-hour rule), at 21:00 it does (FHX: no first-hour rule), and at 23:59 still FHX."""
    import time as _t
    def at(hh, mm=0):
        lt = list(_t.localtime(_t.time()))
        lt[3], lt[4], lt[5] = hh, mm, 0
        return int(_t.mktime(_t.struct_time(lt)) * 1000)
    def mk(ms):
        b = bot(real=False)
        b.cfg.update(base_shares=5.1, strong_mult=1, min_call_c=0.0, early_cutoff_min={'hockey': 60},
                     evening_rules={'from_h': 20, 'to_h': 24, 'set': {'early_cutoff_min': {}}})
        b.model = type('M', (), {'c0': 0.642})()
        b.took, b.lat = collections.deque(maxlen=40), collections.deque(maxlen=40)
        b.games[7].update(start=0, sport='hockey')
        b.now = lambda: ms
        b.tob[7].update(bid=0.44, ask=0.50, any=ms)
        b.on_decision({'g': 7, 'took': 0.1, 'ok': True, 'grid_s': 10_000, 'books': 2, 'inplay': True, 'age_s': 1, 'mid': 0.47, 'spread_c': 6, 'fam30': 0.0,
                       'qb': 0.45, 'qa': 0.49, 'call_buy': 1.0, 'call_sell': -1.0, 'T': ms - 500, 'bid': 0.44, 'ask': 0.50, 'live_min': 30})
        return b.intents.get((7, 1)), b
    it, b = mk(at(15))
    assert it is None and b.counts['no entry: early in the game'] == 1, (it, dict(b.counts))
    it, b = mk(at(21))
    assert it and it['kind'] == 'entry', it
    it, b = mk(at(23, 59))
    assert it and it['kind'] == 'entry', it
    assert b.cfg['early_cutoff_min'] == {'hockey': 60}, 'the config itself is never changed'
    print("16. evening rules (MK1): FHX's settings only from 20:00 to midnight (no hockey entry 30 min in at 15:00, wanted at 21:00 and 23:59); the config itself unchanged: OK")


if __name__ == '__main__':
    fills()
    orders()
    no_guessed_fills()
    entry_cap()
    hold_rule()
    handoff()
    reconcile_and_fallback()
    sizes_and_books()
    early_rule()
    queue_rule()
    narrow_rule()
    model_exit()
    real_mechanics()
    league_block()
    wind_down()
    evening_rules()
    print('all OK.  By hand: with "mode": "real" in a config and Real off in the collector, the bot must start ON PAPER and say "REAL WAS ASKED FOR BUT REAL IS OFF".')
