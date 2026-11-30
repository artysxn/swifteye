"""Paper bot for the CS2 map rule (owner, 30 Nov 2026). PAPER ONLY: no order ever leaves this machine.

    python mapbot.py refresh        daily: new bo3.gg results -> map table -> strength score refitted (fit_live.json)
    python mapbot.py loop           every 60 s: decide, paper-bet, settle (state in ~/swifteye/mapbot/)
    python mapbot.py once           one pass, printed (for checking)

The rule, as backtested (cv.py / losers.py / sizing.py / julaug.py):
  - Polymarket "Map N Winner" markets of CS2 matches; the model knows the two teams and the map name, nothing else
    (strength score refitted daily + the second layer fitted 15 Jun - 29 Nov: side-averaged map chance, Valve points,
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
  2. bo3.gg game map names (usually too late: often only after the map was played)
  3. Thunderpick's live feed (Oddin's view of the map being played): map 1 only, only while its round score is 0-0
    python mapbot.py layer          refit the second layer (side-averaged map chance, Valve points, map pool depth)
"""
import calendar
import gzip
import json
import math
import os
import re
import sqlite3
import sys
import time
import urllib.parse
import urllib.request

import numpy as np
from scipy.special import expit, logit

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import strength as S  # noqa: E402
from compare import sim  # noqa: E402

HOME = os.path.expanduser('~/swifteye/mapbot')
DB = os.path.expanduser('~/swifteye/oddsfeed.db')
UA = {'User-Agent': 'research-script/1.0'}
FEE, SLIP, EDGE, LEAD = 0.05, 0.02, 0.06, 300
K_FRAC, CAP_SHARE, CAP_USD, START_CASH = 0.125, 0.10, 50.0, 100.0
MIN_MAP_VOL, MIN_MATCH_VOL = 2000.0, 20000.0          # live liquidity proxy (logged with the final volume to compare)
MAPS = {'de_dust2': 'Dust2', 'de_ancient': 'Ancient', 'de_mirage': 'Mirage', 'de_nuke': 'Nuke', 'de_cache': 'Cache',
        'de_inferno': 'Inferno', 'de_anubis': 'Anubis', 'de_train': 'Train', 'de_overpass': 'Overpass'}


def log(msg):
    line = time.strftime('%d %b %H:%M:%S') + ' ' + msg
    print(line, flush=True)
    with open(os.path.join(HOME, 'bot.log'), 'a') as f:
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

    def known(self, team):
        return team in self.D.tix

    def comfort(self, team, mp):
        return sum(math.exp(-(self.now - r['t']) / (60 * S.DAY)) for r in self.D.M
                   if r['map'] == mp and team in (r['a'], r['b']) and self.now - r['t'] < 120 * S.DAY)

    def p(self, a, b, mp):
        """Chance that bo3 team a beats team b on map mp (teams + map name only)."""
        if not (self.known(a) and self.known(b)) or mp not in self.D.mix:
            return None
        ps = S.map_prob(self.D, self.x, np.array([self.D.tix[a]]), np.array([self.D.tix[b]]), np.array([self.D.mix[mp]]),
                        np.zeros(1))[0]
        f = {'zn': float(logit(min(max(ps, 1e-4), 1 - 1e-4))), 'vrs': (self.pts.get(a, 300) - self.pts.get(b, 300)) / 400,
             'comfort': math.log((1 + self.comfort(a, mp)) / (1 + self.comfort(b, mp)))}
        return float(expit(sum(self.w[k] * f[k] for k in self.w)))


# ------------------------------------------------------------------ live data
def upcoming_events():
    """Polymarket CS2 events the collector knows, starting between 3 h ago and 2 h from now."""
    db = sqlite3.connect('file:' + DB + '?mode=ro', uri=True, timeout=10)
    now = int(time.time() * 1000)
    rows = db.execute("SELECT book_event_id, home, away, start_ms FROM book_events WHERE book='polymarket' AND sport='cs2' "
                      "AND start_ms BETWEEN ? AND ?", (now - 3 * 3600 * 1000, now + 2 * 3600 * 1000)).fetchall()
    db.close()
    return rows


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
                       'prices': [float(x) for x in json.loads(m.get('outcomePrices') or '[]')], 'cid': m.get('conditionId')}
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


def price_move_3h(token):
    now = int(time.time())
    j = jget(f'https://clob.polymarket.com/prices-history?market={token}&startTs={now - 3 * 3600 - 900}&endTs={now}&fidelity=1')
    h = j.get('history') or []
    if len(h) < 2:
        return None
    old = [p for p in h if p['t'] <= now - 3 * 3600]
    p0 = (old[-1] if old else h[0])['p']
    return h[-1]['p'] - p0


def bo3_matches():
    """bo3.gg matches from 4 h ago to 3 h ahead with games (map names when bo3.gg has them)."""
    import datetime as dt
    now = dt.datetime.now(dt.timezone.utc)
    lo = (now - dt.timedelta(hours=4)).strftime('%Y-%m-%dT%H:%M:%SZ')
    hi = (now + dt.timedelta(hours=3)).strftime('%Y-%m-%dT%H:%M:%SZ')
    q = urllib.parse.urlencode({'page[limit]': 100, 'sort': 'start_date', 'with': 'teams,games',
                                'filter[matches.discipline_id][eq]': 1, 'filter[matches.start_date][gt]': lo,
                                'filter[matches.start_date][lt]': hi}, safe='[],')
    j = jget('https://api.bo3.gg/api/v1/matches?' + q, headers={'Accept-Encoding': 'gzip'})
    out = []
    for m in j.get('results') or []:
        games = {g['number']: {'map': MAPS.get((g.get('map_name') or '').lower()), 'status': g.get('status'),
                               'begin': g.get('begin_at')} for g in m.get('games') or []}
        out.append({'id': m['id'], 'start': m.get('start_date'), 'status': m.get('status'), 'bo': m.get('bo_type'),
                    't1': m.get('team1_id'), 't2': m.get('team2_id'), 'n1': (m.get('team1') or {}).get('name'),
                    'n2': (m.get('team2') or {}).get('name'), 'games': games})
    return out


def thunderpick_live():
    """{(home, away): (map being played, its number, rounds home, rounds away)} from Thunderpick's live list
    (Oddin's 3D view names the map being played)."""
    body = json.dumps({"gameIds": [6], "competitionId": None, "country": None, "parentTournamentUrlAcronym": None,
                       "matchesView": "normal"}).encode()
    j = jget('https://thunderpick.io/api/matches', headers={'Content-Type': 'application/json',
                                                          'Referer': 'https://thunderpick.io/sports'}, data=body)
    out = {}
    for m in (j.get('data') or {}).get('live') or []:
        u = m.get('live3dVisualizationUrl') or ''
        g = re.search(r'/map/([a-z0-9_]+)/', u)
        sc = m.get('score') or {}
        cur = sc.get('currentPeriod')
        rounds = next(((p['score'].get('homeScore'), p['score'].get('awayScore')) for p in sc.get('periodScores') or []
                       if p.get('periodNumber') == cur), (None, None))
        if g:
            t = m.get('teams') or {}
            out[((t.get('home') or {}).get('name'), (t.get('away') or {}).get('name'))] = \
                (MAPS.get('de_' + g.group(1), g.group(1).capitalize()), cur, rounds[0], rounds[1])
    return out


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
        j = json.load(open(f))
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
        if min(sim(t1, home), sim(t2, away)) >= 0.6:
            return e, False
        if min(sim(t1, away), sim(t2, home)) >= 0.6:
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


# ------------------------------------------------------------------ one pass
def tie(ev_home, ev_away, start_ms, bo3):
    best = None
    for m in bo3:
        if not m['n1'] or not m['n2'] or not m['start']:
            continue
        ms = calendar.timegm(time.strptime(m['start'][:19], '%Y-%m-%dT%H:%M:%S')) * 1000
        if abs(ms - start_ms) > 6 * 3600 * 1000:
            continue
        s1 = min(sim(ev_home, m['n1']), sim(ev_away, m['n2']))
        s2 = min(sim(ev_home, m['n2']), sim(ev_away, m['n1']))
        s, flip = (s1, False) if s1 >= s2 else (s2, True)
        if s >= 0.6 and (best is None or s > best[0]):
            best = (s, m, flip)
    return best


def run_once(model, st, cache, verbose=False):
    now = time.time()
    try:
        bo3 = bo3_matches()
    except Exception as e:
        log(f'bo3.gg read failed: {e}')
        bo3 = []
    try:
        tp = thunderpick_live()
    except Exception as e:
        log(f'thunderpick read failed: {e}')
        tp = {}
    owner = owner_maps()
    for eid, home, away, start_ms in upcoming_events():
        try:
            ev = event_markets(eid, cache)
        except Exception as e:
            log(f'gamma {eid} failed: {e}')
            continue
        t0 = start_ms / 1000
        tied = tie(home, away, start_ms, bo3)
        if not tied:
            continue
        _, m, flip = tied
        a, b = (m['t2'], m['t1']) if flip else (m['t1'], m['t2'])          # a = Polymarket's home side
        for n in (1, 2, 3):
            key = f'map{n}'
            mk = ev['markets'].get(key)
            if not mk or mk['closed'] or len(mk['tokens']) != 2:
                continue
            seen_key = f'{eid}:{n}'
            if seen_key in st['seen']:
                continue
            g = m['games'].get(n) or {}
            g1 = m['games'].get(1) or {}
            mp = g.get('map')
            src = 'bo3.gg' if mp else None
            oe, _ = owner_entry(owner, eid, home, away)
            if oe and len(oe.get('maps') or []) >= n and map_name(oe['maps'][n - 1]):
                mp, src = map_name(oe['maps'][n - 1]), 'maps_in.json'
            live = None
            for (h_, a_), info in tp.items():
                if min(sim(h_, home), sim(a_, away)) >= 0.6 or min(sim(h_, away), sim(a_, home)) >= 0.6:
                    live = info
            # the match has started once bo3.gg shows map 1 being played or done, or Thunderpick shows rounds played
            fresh_live = bool(live and live[1] == 1 and str(live[2]) == '0' and str(live[3]) == '0')
            started = g1.get('status') in ('current', 'finished') or (live is not None and not fresh_live)
            if not mp and n == 1 and fresh_live:
                mp, src = live[0], 'thunderpick live, 0-0'          # map 1 named at go-live, no round played yet
            if not mp:
                continue
            ok = (not started and now >= t0 - LEAD) or (n == 1 and src == 'thunderpick live, 0-0')
            if not ok:
                if started:
                    st['seen'][seen_key] = {'why': 'map name known only after the match started', 'at': now, 'map': mp}
                    journal({'t': now, 'kind': 'late', 'eid': eid, 'n': n, 'map': mp, 'src': src, 'title': ev['title']})
                continue
            # decide now: both outcomes
            st['seen'][seen_key] = {'at': now, 'map': mp, 'src': src}
            rec = {'t': now, 'kind': 'decision', 'eid': eid, 'title': ev['title'], 'n': n, 'map': mp, 'src': src,
                   'mins_to_start': round((t0 - now) / 60, 1), 'bo3_match': m['id'], 'vol_map': mk['vol'],
                   'vol_match': (ev['markets'].get('match') or {}).get('vol')}
            pa = model.p(a, b, mp)
            if pa is None:
                rec['skip'] = 'team or map unknown to the model'
                journal(rec)
                continue
            rank_a, rank_b = model.rank.get(a), model.rank.get(b)
            both50 = (rank_a or 999) <= 50 and (rank_b or 999) <= 50
            move = None
            mm = ev['markets'].get('match')
            if mm and len(mm['tokens']) == 2:
                try:
                    move = price_move_3h(mm['tokens'][0])        # outcome 0 of the match market
                except Exception:
                    move = None
            sides = []
            for i in (0, 1):
                try:
                    bb, ba, asks = book(mk['tokens'][i])
                except Exception as e:
                    rec['skip'] = f'order book failed: {e}'
                    break
                mine = pa if sim(mk['outcomes'][i], home) >= sim(mk['outcomes'][i], away) else 1 - pa
                team = a if mine == pa else b
                mid = (bb + ba) / 2 if bb is not None and ba is not None else None
                mv = None if move is None else (move if sim(mm['outcomes'][0], mk['outcomes'][i]) >= 0.6 else -move)
                sides.append({'outcome': mk['outcomes'][i], 'token': mk['tokens'][i], 'team': team, 'model': round(mine, 4),
                              'bid': bb, 'ask': ba, 'mid': mid, 'rank': model.rank.get(team), 'move_3h': mv,
                              'ask_depth_2c': round(sum(sz * px for px, sz in asks if ba is not None and px <= ba + 0.02), 2)})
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
                cost = bet['ask'] + FEE * bet['ask'] * (1 - bet['ask'])
                fr = max(0.0, min(K_FRAC * (bet['model'] - cost) / (1 - cost), CAP_SHARE))
                stake = round(min(fr * equity(st), CAP_USD, st['cash']), 2)
                if stake >= 1.0 and cost < 0.95:
                    st['cash'] = round(st['cash'] - stake, 2)
                    pos = {'eid': eid, 'n': n, 'map': mp, 'title': ev['title'], 'outcome': bet['outcome'],
                           'token': bet['token'], 'model': bet['model'], 'mid': bet['mid'], 'ask': bet['ask'],
                           'cost': round(cost, 4), 'stake': stake, 'shares': round(stake / cost, 4), 'placed': now,
                           'cid': mk['cid']}
                    st['open'].append(pos)
                    rec['bet'] = pos
                    log(f'PAPER BET {ev["title"][:60]} map {n} {mp}: {bet["outcome"]} model {bet["model"]:.0%} '
                        f'ask {bet["ask"]:.2f} stake ${stake:.2f} (wallet ${equity(st):.2f})')
            journal(rec)
            if rec.get('sides'):
                st.setdefault('pending', []).append({'eid': eid, 'n': n, 'map': mp, 'title': ev['title'], 'decided': now,
                                                     'sides': [{k: sd.get(k) for k in ('outcome', 'model', 'mid', 'ask', 'why_not')}
                                                               for sd in rec['sides']]})
            if verbose:
                print(json.dumps(rec)[:600])
    settle(st, cache)
    shadow(st)
    save_state(st)
    with open(os.path.join(HOME, 'status.txt'), 'w') as f:
        f.write(status(st))


def settle(st, cache):
    still = []
    for pos in st['open']:
        try:
            ev = event_markets(pos['eid'], {})
        except Exception:
            still.append(pos)
            continue
        mk = ev['markets'].get(f"map{pos['n']}")
        if mk and mk['closed'] and len(mk['prices']) == 2 and max(mk['prices']) > 0.9:
            i = mk['outcomes'].index(pos['outcome']) if pos['outcome'] in mk['outcomes'] else None
            won = i is not None and mk['prices'][i] > 0.5
            pay = round(pos['shares'] if won else 0.0, 2)
            st['cash'] = round(st['cash'] + pay, 2)
            pos.update({'won': won, 'payout': pay, 'pnl': round(pay - pos['stake'], 2), 'settled': time.time(),
                        'vol_final': mk['vol']})
            st['closed'].append(pos)
            journal({'t': time.time(), 'kind': 'settled', **pos})
            log(f'SETTLED {pos["title"][:60]} map {pos["n"]}: {"WON" if won else "lost"} {pos["pnl"]:+.2f} '
                f'(wallet ${equity(st):.2f})')
        else:
            still.append(pos)
    st['open'] = still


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
        if mk and mk['closed'] and len(mk['prices']) == 2 and max(mk['prices']) > 0.9:
            winner = mk['outcomes'][0] if mk['prices'][0] > 0.5 else mk['outcomes'][1]
            journal({'t': time.time(), 'kind': 'outcome', **d, 'winner': winner, 'vol_final': mk['vol']})
        elif time.time() - d['decided'] > 3 * 86400:
            journal({'t': time.time(), 'kind': 'outcome', **d, 'winner': None, 'note': 'never settled'})
        else:
            still.append(d)
    st['pending'] = still


def status(st):
    cl = st['closed']
    won = sum(1 for b in cl if b['won'])
    pnl = sum(b['pnl'] for b in cl)
    lines = [f'CS2 MAP PAPER BOT - {time.strftime("%d %b %H:%M:%S")}  (paper only, no order leaves this machine)',
             f'wallet ${equity(st):.2f} (cash ${st["cash"]:.2f} + ${sum(b["stake"] for b in st["open"]):.2f} in '
             f'{len(st["open"])} open bets); started with ${START_CASH:.2f}',
             f'settled bets {len(cl)}, won {won}, result ${pnl:+.2f}' + (f', {pnl / sum(b["stake"] for b in cl) * 100:+.1f}% a $' if cl else ''),
             f'maps decided {len(st["seen"])}']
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


def main():
    os.makedirs(HOME, exist_ok=True)
    cmd = sys.argv[1] if len(sys.argv) > 1 else 'once'
    if cmd == 'refresh':
        refresh()
        return
    if cmd == 'layer':
        layer()
        return
    model = Model()
    st = load_state()
    cache = {}
    if cmd == 'once':
        run_once(model, st, cache, verbose=True)
        print(status(st))
        return
    last_refresh = time.time()
    log('loop started (paper only)')
    while True:
        try:
            run_once(model, st, cache)
        except Exception as e:
            log(f'pass failed: {e!r}')
        if time.time() - last_refresh > 6 * 3600 and time.localtime().tm_hour == 6:
            try:
                refresh()
                model = Model()
                last_refresh = time.time()
            except Exception as e:
                log(f'refresh failed: {e!r}')
        time.sleep(60)


if __name__ == '__main__':
    main()
