"""Checks of the map bot's live pass: no network, no real state, starts no script.   python test_vetofile.py"""
import json
import os
import sys
import tempfile
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import mapbot as B  # noqa: E402
import vetofile as V  # noqa: E402

STEPS = ['1. PARIVISION removed Nuke', '2. 100 Thieves removed Ancient', '3. PARIVISION picked Inferno',
         '4. 100 Thieves picked Dust2', '5. 100 Thieves removed Anubis', '6. PARIVISION removed Cache',
         '7. Mirage was left over']
NOW = time.time()
B.safe_console()
ALL = ['Inferno', 'Dust2', 'Mirage']


def no_network(*a, **k):
    raise AssertionError('network call')


B.jget = no_network
B.subprocess.run = no_network
REAL_SETTLE, REAL_SHADOW = B.settle, B.shadow
B.settle = lambda st, cache: None
B.shadow = lambda st: None


def entry(**k):
    return {**{'teams': ['PARIVISION', '100 Thieves'], 'format': 'bo3', 'live': False, 'real_veto': STEPS,
               'start_unix_ms': int((NOW + 200) * 1000)}, **k}


class Model:
    rank = {1: 60, 2: 70}
    ids = {'100thieves': 1, 'parivision': 2}

    def __init__(self):
        self.calls = []

    def team(self, name):
        return self.ids.get(B.tkey(name))

    def p(self, a, b, mp):
        self.calls.append(mp)
        return 0.60 if a == 1 else 0.40


def run(entries, start=200, live=False, age=0, raw=None, teams=('100 Thieves', 'PVISION'), st=None, book=None, move=None,
        extra=()):
    """One real run_once over fake Polymarket data: (state, maps asked for, journal kinds)."""
    with tempfile.TemporaryDirectory() as d:
        B.HOME = d
        B.SAID.clear()
        f = os.path.join(d, 'veto.json')
        with open(f, 'w', encoding='utf-8') as h:
            h.write(raw if raw is not None else json.dumps(entries))
        os.utime(f, (time.time() - age,) * 2)
        os.environ['MAPBOT_VETO'] = f
        mk = {'outcomes': list(teams), 'tokens': ['h', 'a'], 'vol': 50000.0, 'closed': False, 'prices': [0.4, 0.6], 'cid': 'c'}
        B.event_markets = lambda e, c: {'title': 'T', 'markets': {k: dict(mk) for k in ('match', 'map1', 'map2', 'map3')}}
        B.upcoming_events = lambda: [*extra, ('9', teams[0], teams[1], int((NOW + start) * 1000), live)]
        B.book = book or (lambda t: (0.39, 0.41, [(0.41, 500.0)]) if t == 'h' else (0.59, 0.61, [(0.61, 500.0)]))
        B.price_move_3h = move or (lambda t: 0.0)
        m = Model()
        st = st or {'cash': 100.0, 'open': [], 'closed': [], 'seen': {}}
        B.run_once(m, st, {})
        j = os.path.join(d, 'journal.jsonl')
        if not os.path.exists(j):
            return st, m.calls, []
        with open(j) as h:
            return st, m.calls, [(r['kind'], r.get('src')) for r in map(json.loads, h)]


# veto steps
def vm(s, f='bo3'):
    return V.veto_maps(s, f, B.map_name)


assert vm(STEPS) == ALL
assert vm(STEPS[:-1]) is None and vm(None) is None and vm([]) is None             # not finished
assert vm(STEPS[:3] + ['4. 100 Thieves chose Dust2'] + STEPS[4:]) is None         # wording we do not know
assert vm(STEPS[:2] + ['3. PARIVISION picked Cobblestone'] + STEPS[3:]) is None   # unknown map
assert vm([s.replace('picked', 'removed') for s in STEPS], 'bo1') == ['Mirage']
assert vm(STEPS, 'bo1') is None and vm(STEPS, '') is None                         # format does not fit

# names
with tempfile.TemporaryDirectory() as d:
    B.HOME = d
    for x, y in (('Spirit', 'Team Spirit'), ('NAVI', 'Natus Vincere'), ('NIP', 'Ninjas in Pyjamas'), ('PVISION', 'PARIVISION'),
                 ('Honvéd', 'Honved'), ('G2', 'G2 Esports')):
        assert B.same_team(x, y), (x, y)
    for x, y in (('Spirit', 'Spirit Academy'), ('MOUZ', 'MOUZ NXT'), ('Natus Vincere', 'NAVI Junior'), ('Vitality', 'Vitality.Bee'),
                 ('', ''), ('Falcons', 'Falcons Force')):
        assert not B.same_team(x, y), (x, y)
    assert not B.same_team('Foo', 'Bar')
    with open(os.path.join(d, 'aliases.json'), 'w') as h:
        json.dump({'Foo': 'Bar'}, h)
    assert B.same_team('Foo', 'Bar') and B.same_team('NAVI', 'Natus Vincere')     # owner's on top of the built-in ones
    m = B.Model.__new__(B.Model)
    m.now = NOW
    m.by_name = {'spirit': {1: (NOW, 'Spirit')}, 'oldboys': {2: (NOW, 'OldBoys'), 3: (NOW, 'OLDBOYS-')},
                 'x': {4: (NOW - 200 * 86400, 'X'), 5: (NOW, 'X')}}
    assert m.team('Team Spirit') == 1 and m.team('Spirit Academy') is None
    assert m.team('OldBoys') == 2 and m.team('OLDBOYS-') == 3 and m.team('Old boys') is None
    assert m.team('X') == 5                                                        # the one still playing

# the pass
st, maps, kinds = run([entry()])
assert maps == ALL and len(st['open']) == 3, (maps, st)
assert set(kinds) == {('decision', 'veto file')} and {b['outcome'] for b in st['open']} == {'100 Thieves'}
assert run([entry()], st=st)[1] == []                                              # decided once
st, maps, _ = run([entry()], teams=('PVISION', '100 Thieves'),
                  book=lambda t: (0.59, 0.61, [(0.61, 9.0)]) if t == 'h' else (0.39, 0.41, [(0.41, 9.0)]))
assert {b['outcome'] for b in st['open']} == {'100 Thieves'}                       # sides swapped on Polymarket
assert run([entry(real_veto=STEPS[:4])])[1] == []
assert run([entry(start_unix_ms=int((NOW + 3000) * 1000))], start=3000)[1] == []   # known early: waits
assert run([entry()], age=3600)[1] == []
assert run([entry(start_unix_ms=int((NOW - 9000) * 1000))])[1] == []               # another match of the same teams
assert run([entry(teams=['PARIVISION Academy', '100 Thieves'])])[1] == []
assert run(None, raw='[{"teams": ["PARI')[1] == []                                 # half written
for kw in ({'live': True}, {}):                                                    # live on either side: never bet
    e = entry() if kw else entry(live=True, start_unix_ms=None)
    st, maps, kinds = run([e], **({'start': 200, **kw} if kw else {'start': -60}))
    assert maps == [] and st['open'] == [] and {k for k, _ in kinds} == {'late'}, (kw, maps, kinds)
st, maps, kinds = run([entry(start_unix_ms=int((NOW - 30) * 1000))], start=-30)    # due, not flagged live yet
assert maps == [] and kinds == []
assert run([entry()], start=-600)[1] == ALL                                        # delayed: the veto file's later start


# failures: nothing is bet, nothing is marked decided, the next pass tries again
def bad(t):
    if t == 'a':
        raise OSError('down')
    return 0.39, 0.41, [(0.41, 500.0)]


def fail(t):
    raise OSError('down')


for kw in ({'book': bad}, {'move': fail}):
    st, maps, kinds = run([entry()], **kw)
    assert st['open'] == [] and st['seen'] == {} and len(kinds) == 3, (kw, st)
    assert len(run([entry()], st=st)[0]['open']) == 3
st, _, kinds = run([entry(teams=['Nobody', '100 Thieves'])], teams=('100 Thieves', 'Nobody'))
assert st['seen'] == {} and len(kinds) == 3
st, maps, _ = run([entry()], extra=[('8', None, 5, 'x', False)])                   # one broken event, the rest goes on
assert maps == ALL and len(st['open']) == 3

# warnings: logged when they appear and when they clear, not every pass
with tempfile.TemporaryDirectory() as d:
    B.HOME = d
    f = os.environ['MAPBOT_VETO'] = os.path.join(d, 'veto.json')
    open(f, 'w').close()
    os.utime(f, (time.time() - 3600,) * 2)
    w = B.input_warnings()
    assert len(w) == 1 and 'ignored' in w[0], w
    B.WARNED.clear()
    B.log_warnings(w)
    B.log_warnings([x.replace('60', '61') for x in w])
    os.utime(f)
    assert B.input_warnings() == []
    B.log_warnings([])
    with open(os.path.join(d, 'bot.log')) as h:
        t = h.read()
    assert t.count('WARNING') == 1 and t.count('cleared') == 1
    B.MODEL_AT[0] = NOW - 9 * 86400
    assert 'model knows' in B.input_warnings()[0]

# fills: cheapest first, fees included, never dearer than the best ask + 2c
spent, shares, avg = B.fill([(0.40, 10.0), (0.41, 10.0), (0.50, 1e6)], 100.0)
assert shares == 20 and abs(avg - 0.405) < 1e-9 and spent < 9
spent, shares, avg = B.fill([(0.40, 1e6)], 10.0)
assert abs(spent - 10) < 1e-6 and abs(shares * (0.40 + B.fee(0.40)) - 10) < 1e-6
assert B.fill([], 10.0)[0] == 0


def thin(sz):
    return lambda t: (0.39, 0.41, [(0.41, sz)]) if t == 'h' else (0.59, 0.61, [(0.61, 500.0)])


st, _, _ = run([entry()], book=thin(1.0))                                          # under $1 on offer: no bet, decided
assert st['open'] == [] and len(st['seen']) == 3 and st['cash'] == 100.0
st, _, _ = run([entry()], book=thin(5.0))
assert all(b['shares'] == 5.0 and b['stake'] < b['wanted'] for b in st['open']) and len(st['open']) == 3
assert abs(100.0 - st['cash'] - sum(b['stake'] for b in st['open'])) < 1e-9


# settlement: by token, cancelled maps pay 50c once resolved
def settled(prices, toks, outs, resolved=True, closed=True):
    with tempfile.TemporaryDirectory() as d:
        B.HOME = d
        B.SAID.clear()
        B.event_markets = lambda e, c: {'markets': {'map1': {'closed': closed, 'prices': prices, 'outcomes': outs,
                                                             'tokens': toks, 'vol': 1, 'resolved': resolved}}}
        pos = {'eid': '1', 'n': 1, 'title': 'Sūkerorg', 'outcome': 'A', 'token': 'ta', 'stake': 5.0, 'shares': 10.0}
        st = {'cash': 50.0, 'open': [pos], 'closed': [], 'seen': {}, 'pending': [
            {'eid': '1', 'n': 1, 'map': 'X', 'title': 'T', 'decided': NOW - 7200, 'sides': []}]}
        REAL_SETTLE(st, {})
        REAL_SHADOW(st)
        txt = open(os.path.join(d, 'bot.log'), encoding='utf-8').read() if os.path.exists(os.path.join(d, 'bot.log')) else ''
        return st['cash'], [(x['won'], x['void'], x['pnl']) for x in st['closed']], len(st['open']), len(st['pending']), txt


r = settled([1.0, 0.0], ['ta', 'tb'], ['A renamed', 'B'])
assert r[:4] == (60.0, [(True, False, 5.0)], 0, 0) and 'wallet $60.00' in r[4] and 'ū' in r[4], r
assert settled([1.0, 0.0], ['tb', 'ta'], ['B', 'A'])[:4] == (50.0, [(False, False, -5.0)], 0, 0)
assert settled([0.5, 0.5], ['ta', 'tb'], ['A', 'B'])[:4] == (55.0, [(False, True, 0.0)], 0, 0)
assert settled([0.5, 0.5], ['ta', 'tb'], ['A', 'B'], resolved=False)[:4] == (50.0, [], 1, 1)
assert settled([0.5, 0.5], ['ta', 'tb'], ['A', 'B'], closed=False)[:4] == (50.0, [], 1, 1)
assert 'CANNOT SETTLE' in settled([1.0, 0.0], ['x', 'y'], ['A', 'B'])[4]

# one bot at a time; foreign names; veto names that match nothing
with tempfile.TemporaryDirectory() as d:
    B.HOME = d
    a = B.lock()
    assert a is not None and B.lock() is None
    a.close()
    c = B.lock()
    assert c is not None
    c.close()
with tempfile.TemporaryDirectory() as d:
    B.HOME = d
    B.SAID.clear()
    v = [{'team1': 'PARIVISIONX', 'team2': '100 Thieves', 'maps': ALL, 'live': False, 'start': NOW + 200, 'known_at': NOW}]
    for _ in (1, 2):
        B.unmatched(v, [('9', '100 Thieves', 'Sūkerorg', int((NOW + 200) * 1000), False)])
    with open(os.path.join(d, 'bot.log'), encoding='utf-8') as h:
        t = h.read()
    assert t.count('no Polymarket match') == 1 and 'alias missing for 100 Thieves v Sūkerorg' in t, t
    B.unmatched([dict(v[0], team1='PARIVISION')], [('9', '100 Thieves', 'PVISION', int((NOW + 200) * 1000), False)])
    with open(os.path.join(d, 'bot.log'), encoding='utf-8') as h:
        assert h.read() == t
print('ok')
