"""Paper bot for the CS2 map rule (owner, 30 Nov 2026). PAPER ONLY: no order ever leaves this machine.

    python mapbot.py refresh        by hand: new bo3.gg results -> map table -> strength score refitted (fit_live.json)
    python mapbot.py loop           every 60 s: decide, paper-bet, settle (state in ~/swifteye/mapbot/)
    python mapbot.py once           one pass, printed (for checking)

The rule, as backtested (cv.py / losers.py / sizing.py / julaug.py):
  - Polymarket "Map N Winner" markets of CS2 matches; the model knows the two teams and the map name, nothing else
    (strength score, refitted by hand with refresh, + the second layer fitted 15 Jun - 29 Nov: side-averaged map chance, Valve points,
    map pool depth)
  - decided 5 minutes before the match starts, or as soon as the map's name is known if that is later, and only
    while that map has not started
  - bet the side whose model chance beats (mid price + 2c) by 6c+, only if it is the underdog (mid under 50c), not
    when both teams are in the Valve top 50, not when the match price moved 10+ points against that team in the last
    3 hours, only on markets with enough money (live proxy below; the backtest used final volume $20k+)
  - stake: 1/8 Kelly of the paper wallet ($100 at the start), at most 10% of it and at most $50, bought at the REAL
    best ask of the order book + fee (the backtest paid mid + 2c + fee); settled by Polymarket's resolution
Map names, in this order:
  1. ~/swifteye/mapbot/maps_in.json, written by any outside tool (the owner's), read on every pass:
       {"matches": [{"polymarket_event": "1467767",            optional: Polymarket event id (Gamma); else by names
                     "team1": "Team A", "team2": "Team B",      as the veto page names them
                     "maps": ["Mirage", "Nuke", "Ancient"],     map 1, 2, 3 in order ("de_mirage" / "mirage" also fine)
                     "known_at": 1796040000}]}                  optional: epoch seconds when the veto was seen
  2. a veto file at ~/swifteye/mapbot/veto.json, written by tools/esports/hltv/veto_check.py: the loop runs that
     script itself (one browser pass about every 90 s, its output in veto_check.log). vetofile.py also reads
     $MAPBOT_VETO and <repo>/out.json; a match the veto shows live counts as started
Matches, start times, live flags, prices and results come from Polymarket; bo3.gg and Thunderpick are not read live. Team
names must be the same after clean-up and aliases (built in, and ~/swifteye/mapbot/aliases.json:
{"PVISION": "PARIVISION"}).
    python mapbot.py layer          refit the second layer (side-averaged map chance, Valve points, map pool depth)
"""
import calendar
import gzip
import json
import math
import os
import re
import subprocess
import sys
import time
import unicodedata
import urllib.parse
import urllib.request

import numpy as np
from scipy.special import expit, logit

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import strength as S  # noqa: E402
import vetofile  # noqa: E402
from compare import norm, sim  # noqa: E402

HOME = os.path.expanduser('~/swifteye/mapbot')
UA = {'User-Agent': 'research-script/1.0'}
FEE, SLIP, EDGE, LEAD = 0.05, 0.02, 0.06, 300
K_FRAC, CAP_SHARE, CAP_USD, START_CASH = 0.125, 0.10, 50.0, 100.0
SERIES = 10310                 # Polymarket's CS2 match series
MIN_MAP_VOL, MIN_MATCH_VOL = 2000.0, 20000.0          # live liquidity proxy (logged with the final volume to compare)
REPO = os.path.abspath(os.path.join(HERE, '..', '..', '..'))
VETO_SCRIPT = os.path.join(REPO, 'tools', 'esports', 'hltv', 'veto_check.py')
VETO_OUT = os.environ.get('MAPBOT_VETO') or os.path.join(HOME, 'veto.json')
VETO_EVERY = 90                # s between veto checks (owner: once a minute or two)


def veto_python():
    """Interpreter for the veto script: the first candidate that has camoufox (the repo .venv here; on the Mac this
    is the bot's own venv). Probed without -I: launchd runs the bot with -I, so -c would see an empty path and lie."""
    cands = [sys.executable,
             os.path.join(REPO, '.venv', 'Scripts', 'python.exe'),   # repo venv, Windows
             os.path.join(REPO, '.venv', 'bin', 'python')]           # repo venv, unix
    for c in dict.fromkeys(cands):
        if c != sys.executable and not os.path.exists(c):
            continue
        try:
            subprocess.run([c, '-c', 'import camoufox'], timeout=120,
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=True)
            return c
        except Exception:
            continue
    return sys.executable


def log(msg):
    line = time.strftime('%d %b %H:%M:%S') + ' ' + msg
    print(line, flush=True)
    with open(os.path.join(HOME, 'bot.log'), 'a', encoding='utf-8') as f:
        f.write(line + '\n')


def jget(url, headers=None, data=None, timeout=20):
    h = dict(UA)
    h.update(headers or {})
    req = urllib.request.Request(url, headers=h, data=data)
    with urllib.request.urlopen(req, timeout=timeout) as r:
        raw = r.read()
        if r.headers.get('Content-Encoding') == 'gzip':
            raw = gzip.decompress(raw)
    return json.loads(raw)


# ------------------------------------------------------------------ team names
ALIASES = {'NAVI': 'Natus Vincere', 'NAVI Junior': 'Natus Vincere Junior', 'NIP': 'Ninjas in Pyjamas',
           'PVISION': 'PARIVISION'}
_AL = {}


def fold(x):
    return unicodedata.normalize('NFKD', x or '').encode('ascii', 'ignore').decode()


def aliases():
    """{name key: name key}: the built-in ones and aliases.json, read again when that file changes."""
    f = os.path.join(HOME, 'aliases.json')
    at = os.path.getmtime(f) if os.path.exists(f) else 0
    if _AL.get('at') != (f, at):
        d = dict(ALIASES)
        if at:
            try:
                with open(f, encoding='utf-8') as h:
                    d.update(json.load(h))
            except Exception as e:
                log(f'aliases.json unreadable: {e}')
        _AL.update(at=(f, at), map={norm(fold(k)): norm(fold(v)) for k, v in d.items()})
    return _AL['map']


def tkey(name):
    k = norm(fold(name))
    return aliases().get(k, k)


def same_team(x, y):
    """Same name after clean-up and aliases: 'Spirit Academy' is not 'Spirit'."""
    a, b = tkey(x), tkey(y)
    return bool(a) and a == b


# ------------------------------------------------------------------ model
class Model:
    def __init__(self):
        self.D = S.Data()
        f = os.path.join(S.CACHE, 'fit_live.json')
        self.x = np.array(json.load(open(f if os.path.exists(f) else os.path.join(S.CACHE, 'fit_latest.json'))))
        self.w = json.load(open(os.path.join(HOME, 'second_layer.json')))
        self.pts, self.rank, self.name = {}, {}, {}
        for r in self.D.M:
            for s in 'ab':
                self.pts[r[s]] = r['p' + s] or 300
                self.rank[r[s]] = r['r' + s]
                self.name[r[s]] = r[s + 'n']
        self.now = max(r['t'] for r in self.D.M)
        self.by_name = {}                                  # name key -> {team id: (last map, name)}
        for r in self.D.M:
            for s in 'ab':
                k = tkey(r[s + 'n'])
                if k:
                    self.by_name.setdefault(k, {})[r[s]] = (r['t'], r[s + 'n'])

    def team(self, name):
        """The model's team for a Polymarket name; None when there is none or it could be two active teams."""
        c = self.by_name.get(tkey(name)) or {}
        c = {i: v for i, v in c.items() if self.now - v[0] < 60 * S.DAY} or c
        if len(c) > 1:
            c = {i: v for i, v in c.items() if (v[1] or '').lower() == (name or '').lower()}
        return next(iter(c)) if len(c) == 1 else None

    def known(self, team):
        return team in self.D.tix

    def comfort(self, team, mp):
        return sum(math.exp(-(self.now - r['t']) / (60 * S.DAY)) for r in self.D.M
                   if r['map'] == mp and team in (r['a'], r['b']) and self.now - r['t'] < 120 * S.DAY)

    def p(self, a, b, mp):
        """Chance that team a beats team b (the model's ids) on map mp (teams + map name only)."""
        if not (self.known(a) and self.known(b)) or mp not in self.D.mix:
            return None
        ps = S.map_prob(self.D, self.x, np.array([self.D.tix[a]]), np.array([self.D.tix[b]]), np.array([self.D.mix[mp]]),
                        np.zeros(1))[0]
        f = {'zn': float(logit(min(max(ps, 1e-4), 1 - 1e-4))), 'vrs': (self.pts.get(a, 300) - self.pts.get(b, 300)) / 400,
             'comfort': math.log((1 + self.comfort(a, mp)) / (1 + self.comfort(b, mp)))}
        return float(expit(sum(self.w[k] * f[k] for k in self.w)))


# ------------------------------------------------------------------ live data
def upcoming_events():
    """Polymarket CS2 events starting between 3 h ago and 2 h from now: [(id, home, away, start ms, live or over)]."""
    now, out = time.time(), []
    lo, hi = (time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime(t)) for t in (now - 3 * 3600, now + 2 * 3600))
    for off in range(0, 500, 100):
        q = urllib.parse.urlencode({'series_id': SERIES, 'closed': 'false', 'limit': 100, 'offset': off,
                                    'start_time_min': lo, 'start_time_max': hi})
        page = jget('https://gamma-api.polymarket.com/events?' + q, headers={'Accept-Encoding': 'gzip'})
        for e in page:
            t = [x.get('name') for x in e.get('teams') or []]
            if len(t) != 2 or not all(t):
                m = next((m for m in e.get('markets') or [] if m.get('sportsMarketType') == 'moneyline'), None)
                t = json.loads((m or {}).get('outcomes') or '[]')
            if len(t) != 2 or not e.get('startTime'):
                continue
            ms = calendar.timegm(time.strptime(e['startTime'][:19], '%Y-%m-%dT%H:%M:%S')) * 1000
            out.append((str(e['id']), t[0], t[1], ms, bool(e.get('live') or e.get('ended'))))
        if len(page) < 100:
            break
    return out


def event_markets(eid, cache):
    """Match and map markets of an event (Gamma), cached; volumes refreshed every 5 minutes."""
    c = cache.get(eid)
    if c and time.time() - c['at'] < 300:
        return c
    e = jget(f'https://gamma-api.polymarket.com/events/{eid}')
    mk = {}
    for m in e.get('markets') or []:
        t = m.get('groupItemTitle') or ''
        g = re.match(r'Map (\d) Winner', t)
        key = f'map{g.group(1)}' if g and m.get('sportsMarketType') == 'child_moneyline' else \
            ('match' if m.get('sportsMarketType') == 'moneyline' else None)
        if key:
            mk[key] = {'outcomes': json.loads(m.get('outcomes') or '[]'), 'tokens': json.loads(m.get('clobTokenIds') or '[]'),
                       'vol': float(m.get('volumeNum') or 0), 'closed': bool(m.get('closed')),
                       'prices': [float(x) for x in json.loads(m.get('outcomePrices') or '[]')], 'cid': m.get('conditionId'),
                       'resolved': m.get('umaResolutionStatus') == 'resolved'}
    c = {'at': time.time(), 'title': e.get('title'), 'start': e.get('startTime') or e.get('startDate'), 'markets': mk,
         'live': e.get('live'), 'ended': e.get('ended')}
    cache[eid] = c
    return c


def book(token):
    j = jget(f'https://clob.polymarket.com/book?token_id={token}')
    bids = sorted((float(x['price']), float(x['size'])) for x in j.get('bids') or [])
    asks = sorted((float(x['price']), float(x['size'])) for x in j.get('asks') or [])
    bb = bids[-1][0] if bids else None
    ba = asks[0][0] if asks else None
    return bb, ba, asks


def fee(px):
    return FEE * px * (1 - px)


def fill(asks, dollars):
    """Buy up to `dollars` (fees included) from the offers, cheapest first, no dearer than the best ask + SLIP:
    (dollars spent, shares, average price before fees)."""
    spent = shares = paid = 0.0
    for px, size in asks:
        if px > asks[0][0] + SLIP + 1e-9 or dollars - spent < 0.005:
            break
        n = min(size, (dollars - spent) / (px + fee(px)))
        spent, shares, paid = spent + n * (px + fee(px)), shares + n, paid + n * px
    return spent, shares, (paid / shares if shares else None)


def price_move_3h(token):
    now = int(time.time())
    j = jget(f'https://clob.polymarket.com/prices-history?market={token}&startTs={now - 3 * 3600 - 900}&endTs={now}&fidelity=1')
    h = j.get('history') or []
    if len(h) < 2:
        return None
    old = [p for p in h if p['t'] <= now - 3 * 3600]
    p0 = (old[-1] if old else h[0])['p']
    return h[-1]['p'] - p0


def map_name(x):
    k = re.sub(r'[^a-z0-9]', '', (x or '').lower().replace('de_', ''))
    return {'dust2': 'Dust2', 'dust': 'Dust2', 'mirage': 'Mirage', 'ancient': 'Ancient', 'anubis': 'Anubis',
            'inferno': 'Inferno', 'nuke': 'Nuke', 'cache': 'Cache', 'train': 'Train', 'overpass': 'Overpass',
            'vertigo': 'Vertigo'}.get(k)


def owner_maps():
    """Entries of ~/swifteye/mapbot/maps_in.json (see the top of this file); [] when absent or unreadable."""
    f = os.path.join(HOME, 'maps_in.json')
    if not os.path.exists(f):
        return []
    try:
        j = json.load(open(f, encoding='utf-8'))
    except Exception as e:
        log(f'maps_in.json unreadable: {e}')
        return []
    return (j.get('matches') if isinstance(j, dict) else j) or []


def owner_entry(entries, eid, home, away):
    for e in entries:
        if str(e.get('polymarket_event') or '') == str(eid):
            return e, False
    for e in entries:
        t1, t2 = e.get('team1') or '', e.get('team2') or ''
        if same_team(t1, home) and same_team(t2, away):
            return e, False
        if same_team(t1, away) and same_team(t2, home):
            return e, True
    return None, False


# ------------------------------------------------------------------ state
def load_state():
    f = os.path.join(HOME, 'state.json')
    if os.path.exists(f):
        return json.load(open(f))
    return {'cash': START_CASH, 'open': [], 'closed': [], 'seen': {}}


def save_state(st):
    tmp = os.path.join(HOME, 'state.json.tmp')
    json.dump(st, open(tmp, 'w'), indent=1)
    os.replace(tmp, os.path.join(HOME, 'state.json'))


def journal(rec):
    with open(os.path.join(HOME, 'journal.jsonl'), 'a') as f:
        f.write(json.dumps(rec) + '\n')


def equity(st):
    return st['cash'] + sum(b['stake'] for b in st['open'])


def safe_console():
    for out in (sys.stdout, sys.stderr):
        if hasattr(out, 'reconfigure'):
            out.reconfigure(errors='replace')             # a console that lacks a letter must not stop a pass


def lock():
    """Held until the process ends, however it ends; None when another bot has it."""
    f = open(os.path.join(HOME, 'bot.lock'), 'a+')
    try:
        if os.name == 'nt':
            import msvcrt
            f.seek(0)
            msvcrt.locking(f.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl
            fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        f.close()
        return None
    return f


# ------------------------------------------------------------------ inputs
def missing_inputs():
    """What the bot cannot start without, one line each."""
    out = []
    if not os.path.exists(os.path.join(S.CACHE, 'maps.json')):
        out.append(f'map table not found: {os.path.join(S.CACHE, "maps.json")} (python data.py)')
    if not any(os.path.exists(os.path.join(S.CACHE, f)) for f in ('fit_live.json', 'fit_latest.json')):
        out.append('no strength fit in the cache (python model.py --refresh)')
    if not os.path.exists(os.path.join(HOME, 'second_layer.json')):
        out.append(f'second layer not found: {os.path.join(HOME, "second_layer.json")} (python mapbot.py layer)')
    return out


MODEL_AT = [None]                # newest map the model has seen


def input_warnings():
    """Inputs that are missing or old (file times only)."""
    out, now = [], time.time()
    if MODEL_AT[0] and now - MODEL_AT[0] > 7 * 86400:
        out.append(f'model knows results up to {time.strftime("%d %b", time.gmtime(MODEL_AT[0]))} only')
    age = vetofile.age(HOME, now)
    if age is None:
        out.append('no veto file')
    elif age > vetofile.MAX_AGE:
        out.append(f'veto file {age / 60:.0f} min old, ignored')
    elif age > 900:
        out.append(f'veto file {age / 60:.0f} min old')
    return out


WARNED = set()


def log_warnings(warn):
    """Log a warning when it appears and when it clears, not on every pass (numbers do not count)."""
    now = {re.sub(r'\d+ min', 'N min', w): w for w in warn}
    for k, w in now.items():
        if k not in WARNED:
            log('WARNING ' + w)
    for k in WARNED - set(now):
        log('cleared: ' + k)
    WARNED.clear()
    WARNED.update(now)


# ------------------------------------------------------------------ one pass
SAID = set()


def once(key, rec):
    """Journal and log something that is tried again every pass, the first time only."""
    if key not in SAID:
        SAID.add(key)
        journal(rec)
        log(f'{rec["title"][:60]} map {rec["n"]}: {rec["skip"]}')


def unmatched(veto, events):
    """Log once each veto entry that fits no Polymarket match, naming the match it probably is when one team fits."""
    for v in veto:
        key = ('veto', v['team1'], v['team2'])
        ids = [e for e in events if isinstance(e[3], int) and vetofile.near([v], e[3] / 1000)]
        if key in SAID or not v['maps'] or not events or any(owner_entry([v], e[0], e[1], e[2])[0] for e in ids):
            continue
        SAID.add(key)
        near = [f'{e[1]} v {e[2]}' for e in ids if any(same_team(x, y) for x in (v['team1'], v['team2']) for y in e[1:3])]
        log(f'veto {v["team1"]} v {v["team2"]}: no Polymarket match with these names'
            + (f' (an alias missing for {"; ".join(near)}?)' if near else ''))


def run_once(model, st, cache, verbose=False):
    now = time.time()
    log_warnings(input_warnings())
    owner = owner_maps()
    veto = vetofile.read(HOME, map_name, now, log)
    try:
        events = upcoming_events()
    except Exception as e:
        log(f'polymarket event list failed: {e!r}')
        events = []
    unmatched(veto, events)
    for ev in events:
        try:
            one_event(model, st, cache, owner, veto, ev, now, verbose)
        except Exception as e:
            log(f'event {ev[0]} {ev[1]} v {ev[2]} failed: {e!r}')
    for step in (settle, shadow):
        try:
            step(st, cache) if step is settle else step(st)
        except Exception as e:
            log(f'{step.__name__} failed: {e!r}')
    save_state(st)
    with open(os.path.join(HOME, 'status.txt'), 'w', encoding='utf-8') as f:
        f.write(status(st))


def one_event(model, st, cache, owner, veto, event, now, verbose=False):
    eid, home, away, start_ms, pm_live = event
    t0 = start_ms / 1000
    ve, _ = owner_entry(vetofile.near(veto, t0), eid, home, away)
    oe, _ = owner_entry(owner, eid, home, away)
    if not ve and not oe:
        return
    # started: Polymarket or the veto file has it live. Either may be minutes behind, so nothing is bet past the start
    # time either (a delayed match has its later start in the veto file)
    start = max(t0, (ve or {}).get('start') or 0)
    live = pm_live or bool(ve and ve['live'])
    ev = event_markets(eid, cache)
    a, b = model.team(home), model.team(away)
    for n in (1, 2, 3):
        mk = ev['markets'].get(f'map{n}')
        if not mk or mk['closed'] or len(mk['tokens']) != 2:
            continue
        seen_key = f'{eid}:{n}'
        if seen_key in st['seen']:
            continue
        mp = src = None
        if ve and len(ve['maps']) >= n:
            mp, src = ve['maps'][n - 1], 'veto file'
        if oe and len(oe.get('maps') or []) >= n and map_name(oe['maps'][n - 1]):
            mp, src = map_name(oe['maps'][n - 1]), 'maps_in.json'
        if not mp:
            continue
        if live:
            st['seen'][seen_key] = {'why': 'not decided before the match started', 'at': now, 'map': mp}
            journal({'t': now, 'kind': 'late', 'eid': eid, 'n': n, 'map': mp, 'src': src, 'title': ev['title']})
            continue
        if not start - LEAD <= now < start:
            continue
        # decide now: both outcomes
        rec = {'t': now, 'kind': 'decision', 'eid': eid, 'title': ev['title'], 'n': n, 'map': mp, 'src': src,
               'mins_to_start': round((start - now) / 60, 1), 'home': a, 'away': b, 'vol_map': mk['vol'],
               'vol_match': (ev['markets'].get('match') or {}).get('vol')}
        pa = model.p(a, b, mp) if a is not None and b is not None else None
        if pa is None:
            who = ' / '.join(x for x, i in ((home, a), (away, b)) if i is None)
            rec['skip'] = f'the model has no team {who}' if who else 'map unknown to the model'
            once((seen_key, 'unknown'), rec)          # tried again: an alias may be added
            continue
        rank_a, rank_b = model.rank.get(a), model.rank.get(b)
        both50 = (rank_a or 999) <= 50 and (rank_b or 999) <= 50
        move = None
        mm = ev['markets'].get('match')
        if mm and len(mm['tokens']) == 2:
            try:
                move = price_move_3h(mm['tokens'][0])        # outcome 0 of the match market
            except Exception as e:
                rec['skip'] = f'3 h price move failed, tried again next pass: {e!r}'
                once((seen_key, 'move'), rec)
                continue
        sides, offers = [], {}
        home_i = 0 if sim(mk['outcomes'][0], home) >= sim(mk['outcomes'][1], home) else 1
        for i in (0, 1):
            try:
                bb, ba, asks = book(mk['tokens'][i])
            except Exception as e:
                rec['skip'] = f'order book failed, tried again next pass: {e!r}'
                break
            mine, team = (pa, a) if i == home_i else (1 - pa, b)
            offers[mk['tokens'][i]] = asks
            mid = (bb + ba) / 2 if bb is not None and ba is not None else None
            mm_home = None if move is None else sim(mm['outcomes'][0], home) >= sim(mm['outcomes'][1], home)
            mv = None if move is None else (move if mm_home == (i == home_i) else -move)
            sides.append({'outcome': mk['outcomes'][i], 'token': mk['tokens'][i], 'team': team, 'model': round(mine, 4),
                          'bid': bb, 'ask': ba, 'mid': mid, 'rank': model.rank.get(team), 'move_3h': mv,
                          'edge_paid': None if ba is None else round(mine - ba - fee(ba), 4),   # at the real ask + fee
                          'ask_depth_2c': round(sum(sz * px for px, sz in asks if ba is not None and px <= ba + 0.02), 2)})
        if len(sides) != 2:
            once((seen_key, 'book'), rec)
            continue
        st['seen'][seen_key] = {'at': now, 'map': mp, 'src': src}
        rec['sides'] = sides
        rec['both_top50'] = both50
        bet = None
        for sd in sides:
            if sd['mid'] is None or sd['ask'] is None:
                continue
            why = []
            if sd['model'] - (sd['mid'] + SLIP) < EDGE:
                why.append('edge under 6c')
            if sd['mid'] >= 0.5:
                why.append('not the underdog')
            if both50:
                why.append('both top 50')
            if sd['move_3h'] is not None and sd['move_3h'] <= -0.10:
                why.append('late move against')
            if mk['vol'] < MIN_MAP_VOL and (rec['vol_match'] or 0) < MIN_MATCH_VOL:
                why.append('too little money')
            sd['why_not'] = why
            if not why:
                bet = sd
        if bet:
            cost = bet['ask'] + fee(bet['ask'])
            fr = max(0.0, min(K_FRAC * (bet['model'] - cost) / (1 - cost), CAP_SHARE))
            stake = round(min(fr * equity(st), CAP_USD, st['cash']), 2)
            wanted = stake
            spent, shares, avg = fill(offers[bet['token']], wanted) if wanted >= 1.0 and cost < 0.95 else (0.0, 0.0, None)
            stake = round(spent, 2)
            if stake < 1.0:
                rec['no_bet'] = (f'only ${stake:.2f} of ${wanted:.2f} on offer within {SLIP * 100:.0f}c of the ask'
                                 if wanted >= 1.0 and cost < 0.95 else f'stake ${wanted:.2f} at {cost:.3f}')
            else:
                st['cash'] = round(st['cash'] - stake, 2)
                pos = {'eid': eid, 'n': n, 'map': mp, 'title': ev['title'], 'outcome': bet['outcome'],
                       'token': bet['token'], 'model': bet['model'], 'mid': bet['mid'], 'ask': bet['ask'],
                       'cost': round(spent / shares, 4), 'stake': stake, 'wanted': wanted, 'avg_price': round(avg, 4),
                       'edge_paid': round(bet['model'] - spent / shares, 4), 'shares': round(shares, 4), 'placed': now,
                       'cid': mk['cid']}
                st['open'].append(pos)
                rec['bet'] = pos
                log(f'PAPER BET {ev["title"][:60]} map {n} {mp}: {bet["outcome"]} model {bet["model"]:.0%} '
                    f'paid {avg:.3f} stake ${stake:.2f} of ${wanted:.2f} (wallet ${equity(st):.2f})')
        journal(rec)
        if rec.get('sides'):
            st.setdefault('pending', []).append({'eid': eid, 'n': n, 'map': mp, 'title': ev['title'], 'decided': now,
                                                 'sides': [{k: sd.get(k) for k in ('outcome', 'model', 'mid', 'ask', 'why_not')}
                                                           for sd in rec['sides']]})
        if verbose:
            print(json.dumps(rec)[:600])
        save_state(st)                        # a bet must survive a crash later in the pass


def payout(mk):
    """What a share of each outcome pays, None while Polymarket has not settled: (1, 0), (0, 1), or (0.5, 0.5) for a
    cancelled map (only once Polymarket says it is resolved)."""
    if not mk or not mk['closed'] or len(mk['prices']) != 2:
        return None
    if max(mk['prices']) > 0.9:
        return (1.0, 0.0) if mk['prices'][0] > 0.5 else (0.0, 1.0)
    if mk.get('resolved') and all(abs(x - 0.5) < 0.01 for x in mk['prices']):
        return (0.5, 0.5)
    return None


def settle(st, cache):
    for pos in list(st['open']):
        try:
            mk = event_markets(pos['eid'], {})['markets'].get(f"map{pos['n']}")
        except Exception:
            continue
        pay = payout(mk)
        if pay is None:
            continue
        if pos['token'] not in mk['tokens']:               # the token is what was bought; its label can be renamed
            if ('token', pos['token']) not in SAID:
                SAID.add(('token', pos['token']))
                log(f'CANNOT SETTLE {pos["title"][:60]} map {pos["n"]}: the bought token is no longer in the market')
            continue
        each = pay[mk['tokens'].index(pos['token'])]
        got = round(pos['shares'] * each, 2)
        st['cash'] = round(st['cash'] + got, 2)
        st['open'] = [x for x in st['open'] if x is not pos]
        pos.update({'won': each == 1.0, 'void': each == 0.5, 'payout': got, 'pnl': round(got - pos['stake'], 2),
                    'settled': time.time(), 'vol_final': mk['vol']})
        st['closed'].append(pos)
        save_state(st)
        journal({'t': time.time(), 'kind': 'settled', **pos})
        word = 'cancelled, 50c a share' if each == 0.5 else 'WON' if each else 'lost'
        log(f'SETTLED {pos["title"][:60]} map {pos["n"]}: {word} {pos["pnl"]:+.2f} (wallet ${equity(st):.2f})')


def shadow(st):
    """Every decided map, bet or not: once Polymarket settles it, log who won and the market's final volume."""
    still = []
    for d in st.get('pending', []):
        if time.time() - d['decided'] < 1800:
            still.append(d)
            continue
        try:
            ev = event_markets(d['eid'], {})
        except Exception:
            still.append(d)
            continue
        mk = ev['markets'].get(f"map{d['n']}")
        pay = payout(mk)
        if pay == (0.5, 0.5):
            journal({'t': time.time(), 'kind': 'outcome', **d, 'winner': None, 'note': 'cancelled', 'vol_final': mk['vol']})
        elif pay:
            winner = mk['outcomes'][0] if pay[0] else mk['outcomes'][1]
            journal({'t': time.time(), 'kind': 'outcome', **d, 'winner': winner, 'vol_final': mk['vol']})
        elif time.time() - d['decided'] > 3 * 86400:
            journal({'t': time.time(), 'kind': 'outcome', **d, 'winner': None, 'note': 'never settled'})
        else:
            still.append(d)
    st['pending'] = still


def status(st):
    cl = st['closed']
    won = sum(1 for b in cl if b['won'])
    void = sum(1 for b in cl if b.get('void'))
    pnl = sum(b['pnl'] for b in cl)
    lines = [f'CS2 MAP PAPER BOT - {time.strftime("%d %b %H:%M:%S")}  (paper only, no order leaves this machine)',
             f'wallet ${equity(st):.2f} (cash ${st["cash"]:.2f} + ${sum(b["stake"] for b in st["open"]):.2f} in '
             f'{len(st["open"])} open bets); started with ${START_CASH:.2f}',
             f'settled bets {len(cl)}, won {won}' + (f', cancelled {void}' if void else '') + f', result ${pnl:+.2f}' + (f', {pnl / sum(b["stake"] for b in cl) * 100:+.1f}% a $' if cl else ''),
             f'maps decided {len(st["seen"])}']
    lines += ['WARNING ' + w for w in input_warnings()]
    for b in st['open'][-10:]:
        lines.append(f'  open: {b["title"][:55]} map {b["n"]} {b["map"]} {b["outcome"]} ${b["stake"]:.2f} at {b["ask"]:.2f}')
    return '\n'.join(lines) + '\n'


# ------------------------------------------------------------------ daily refresh
def refresh():
    """New bo3.gg days into cache/bo3 (team table's own fetchers), the map table, then the strength fit at now."""
    import datetime as dt
    import pathlib
    sys.path.insert(0, str(pathlib.Path(HERE).parent / 'teamtable'))
    import build
    build.CACHE = pathlib.Path(HERE) / 'cache' / 'bo3'
    (build.CACHE / 'matches').mkdir(parents=True, exist_ok=True)
    end = dt.date.today()
    start = end - dt.timedelta(days=4)
    ms = build.fetch_matches(start, end, offline=False)
    ids = [g['id'] for m in ms if m.get('status') == 'finished' for g in m.get('games') or []
           if g.get('status') == 'finished' and g.get('map')]
    build.fetch_games(ids, offline=False)
    import subprocess
    subprocess.run([sys.executable, '-I', os.path.join(HERE, 'data.py')], check=True)
    import importlib
    importlib.reload(S)
    D = S.Data()
    import model as MD
    x = S.fit(D, int(time.time()), MD.HP)
    json.dump(x.tolist(), open(os.path.join(S.CACHE, 'fit_live.json'), 'w'))
    log(f'refreshed: {len(D.M)} maps up to {max(r["day"] for r in D.M)}, strength refitted')


def layer():
    """Second layer: side-averaged map chance, Valve points, map pool depth, fitted on every map from 15 Jun with the
    walk-forward strength score (model.py's cache) -> ~/swifteye/mapbot/second_layer.json"""
    import model as MD
    import ideas as I
    D = S.Data()
    SP = json.load(open(os.path.join(S.CACHE, 'strength_preds.json')))
    rows = [(r, f) for r, f in MD.features(D, SP) if r['day'] >= '2026-06-15' and str(r['gid']) in SP]
    X = np.array([[float(logit(min(max(SP[str(r['gid'])]['walk_neutral'], 1e-4), 1 - 1e-4))), f['vrs'], f['comfort']]
                  for r, f in rows])
    w = I.fit(X, np.array([r['win'] for r, f in rows], dtype=float), l2=1.0)
    json.dump({'zn': float(w[0]), 'vrs': float(w[1]), 'comfort': float(w[2])}, open(os.path.join(HOME, 'second_layer.json'), 'w'))
    log(f'second layer refitted on {len(rows)} maps: zn {w[0]:+.3f} vrs {w[1]:+.3f} comfort {w[2]:+.3f}')


def veto_run(timeout_s=900):
    """Run the HLTV veto script once; its stdout goes to veto_check.log, its JSON to VETO_OUT."""
    log(f'veto check: {VETO_SCRIPT}')
    with open(os.path.join(HOME, 'veto_check.log'), 'a', encoding='utf-8') as lf:
        lf.write(f'--- {time.strftime("%Y-%m-%d %H:%M:%S")}\n')
        p = subprocess.run([veto_python(), VETO_SCRIPT, '-o', VETO_OUT], timeout=timeout_s,
                           stdout=lf, stderr=subprocess.STDOUT, cwd=REPO)
    if p.returncode:
        raise RuntimeError(f'veto script exited {p.returncode} (last lines above in veto_check.log)')


def veto_every(last, now, first_ok=True):
    """Due roughly every VETO_EVERY s; a fail or an in-flight timeout only delays the next try."""
    if now - last >= VETO_EVERY:
        try:
            veto_run()
            return time.time()
        except Exception as e:
            log(f'veto check failed: {e!r}')
            return now + (60 if first_ok else 0)
    return last


def main():
    os.makedirs(HOME, exist_ok=True)
    safe_console()
    cmd = sys.argv[1] if len(sys.argv) > 1 else 'once'
    if cmd == 'refresh':
        refresh()
        return
    if cmd == 'layer':
        layer()
        return
    if cmd == 'veto':
        veto_run()
        return
    if cmd == 'veto-file':
        import vetofile as vf
        j = json.load(open(vf.path(HOME), encoding='utf-8'))
        print(f'{len(j)} entries in {vf.path(HOME)} (last write: the newest mtime wins)')
        for r in j:
            print(f"  {r.get('why')} {r.get('teams')} veto {len(r.get('real_veto') or [])} lines")
        return
    held = lock()
    if held is None:
        sys.exit(f'another map bot is running on {HOME}')
    miss = missing_inputs()
    if miss:
        sys.exit('mapbot cannot start:\n  ' + '\n  '.join(miss))
    model = Model()
    MODEL_AT[0] = model.now
    st = load_state()
    cache = {}
    if cmd == 'once':
        veto_every(0.0, time.time())          # once = one pass: get fresh maps first
        run_once(model, st, cache, verbose=True)
        print(status(st))
        return
    veto_last = 0.0
    log('loop started (paper only; veto check every ~%ds)' % VETO_EVERY)
    while True:
        try:
            run_once(model, st, cache)
        except Exception as e:
            log(f'pass failed: {e!r}')
        veto_last = veto_every(veto_last, time.time())
        time.sleep(60)


if __name__ == '__main__':
    main()
