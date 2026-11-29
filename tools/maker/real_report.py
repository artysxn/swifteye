"""The first REAL run of the resting-orders bot, measured (26 Nov 2026, owner: "authorize it to perform real trades
for the next 5 trades. The goal is simply to measure the fill rates, delays, etc.").

  python -I tools/maker/real_report.py              the real bot (~/swifteye/maker_freal) against its paper copy (~/swifteye/maker_f5)
  python -I tools/maker/real_report.py --paper      the same report on the real bot's PAPER files (a rehearsal before arming)
  python -I tools/maker/real_report.py --selftest   a made-up run with known answers, to check this report itself

It changes nothing. What it reads:
  the real bot's folder   real_orders.jsonl: every order it handed the collector's keeper, placed and pulled, with the
                          time of the data the decision was made on (as_of); real_journal.jsonl: the fills the keeper
                          reported (venue time, order id), closes, results, the cap
  the collector's table   bot_orders (bot = "maker"): every placement as Polymarket answered it (order id, status, the
                          trip in ms), every cancel, fill and refusal
  the paper copy          orders.jsonl, journal.jsonl: the same rules on paper at the same moments (5 shares, one size)
What it answers, per entry order that reached Polymarket: filled or not, how much, how long it rested first, at what
price; and whether the paper copy filled the same order. Then the delays (data -> decision -> keeper -> Polymarket),
the refusals, and the money of the closed trades, real against paper.
The bot's clock is set to the server's; the collector stamps the machine's clock: both on this Mac, a few ms apart.
"""
import argparse, collections, datetime as dt, json, os, sqlite3, statistics as stt, sys, tempfile, time

H = os.path.expanduser('~/swifteye')


def jl(path, since=0):
    out = []
    if not os.path.exists(path):
        return out
    for line in open(path, encoding='utf-8', errors='replace'):
        try:
            j = json.loads(line)
        except Exception:
            continue
        if isinstance(j.get('t'), (int, float)) and j['t'] >= since:
            out.append(j)
    return out


def med(v):
    return stt.median(v) if v else None


def ms(v):
    return '-' if v is None else (f'{v / 1000:.1f} s' if abs(v) >= 1000 else f'{v:.0f} ms')


def when(t):
    return dt.datetime.fromtimestamp(t / 1000).strftime('%d %b %H:%M:%S')


def bot_orders(lines):
    """The bot's place / cancel lines -> one record per order it wanted resting: placed t, pulled t (None = still on)."""
    out, open_ = [], {}
    for j in lines:
        k = (j.get('game'), j.get('token'), j.get('side'), j.get('price'), j.get('size'), j.get('kind'))
        if j.get('do') == 'place':
            o = dict(game=j.get('game'), title=j.get('title'), token=j.get('token'), side=j.get('side'), price=j.get('price'), size=j.get('size'), kind=j.get('kind'),
                     t=j['t'], as_of=j.get('as_of'), end=None)
            out.append(o)
            open_.setdefault(k, []).append(o)
        elif j.get('do') == 'cancel' and open_.get(k):
            open_[k].pop(0)['end'] = j['t']
    return out


def home_side(o, tokens):
    """+1 = the order buys (or, for an exit, sells) the home token; prices in home terms, as the paper journal keeps them."""
    tk = tokens.get(str(o['game'])) or {}
    home = o['token'] == tk.get('home_token')
    s = (1 if home else -1) * (1 if o['side'] == 'BUY' else -1)
    return s, (o['price'] if home else round(1 - o['price'], 4))


def paper_fill_for(o, fills, tokens, end, slack=2000):
    """The paper fill of the same order: same game, side and price (home terms), between its placing and `end`."""
    s, px = home_side(o, tokens)
    want = 'buy' if s > 0 else 'sell'
    for f in fills:
        if f.get('g') == o['game'] and f.get('what') == o['kind'] and f.get('side') == want and abs(float(f.get('price', -1)) - px) < 1e-6 \
                and o['t'] - slack <= int((f.get('trade') or {}).get('ts', f['t'])) <= (end if end is not None else 1e18) + slack:
            return f
    return None


def keeper_rows(db, since):
    if not db or not os.path.exists(db):
        return []
    c = sqlite3.connect('file:' + db + '?mode=ro', uri=True, timeout=10)
    rows = c.execute("SELECT ts_ms, ok, data FROM bot_orders WHERE bot = 'maker' AND id > (SELECT COALESCE(MAX(id), 0) - 5000 FROM bot_orders) AND ts_ms >= ? ORDER BY id", (since,)).fetchall()
    c.close()
    out = []
    for ts, ok, d in rows:
        try:
            j = json.loads(d)
        except Exception:
            continue
        j['ts_ms'], j['ok'] = ts, bool(ok)
        out.append(j)
    return out


def positions(real_dir, db, api='http://127.0.0.1:8787', out=print):
    """The REAL positions open now (26 Nov 2026, owner: "Add a command to show active positions"): per match the team held,
    shares, price paid, the book now, the result at the buyers' price and at the middle, how long it has been held, and
    the sale offer resting (or why none). Read-only: the keeper's /maker, the bot's real_state.json, the newest book."""
    import urllib.request
    try:
        k = json.load(urllib.request.urlopen(api.rstrip('/') + '/maker', timeout=5))
    except Exception as e:
        out(f'the collector does not answer ({repr(e)[:60]})')
        return
    tok = json.load(open(os.path.join(real_dir, 'tokens.json'))) if os.path.exists(os.path.join(real_dir, 'tokens.json')) else {}
    stp = os.path.join(real_dir, 'real_state.json')
    st = json.load(open(stp)) if os.path.exists(stp) else {}
    meta, lots = st.get('meta', {}), st.get('lots', {})
    acc = k.get('account') or {}
    acc_d = (acc['worth_now'] - acc['worth_at_arming']) if acc.get('worth_now') is not None and acc.get('worth_at_arming') is not None else None
    P = k.get('positions') or {}
    c = sqlite3.connect('file:' + db + '?mode=ro', uri=True, timeout=10) if os.path.exists(db) else None
    now = time.time() * 1000
    rows, tot_cost, tot_bid, tot_mid, tiny = [], 0.0, 0.0, 0.0, []
    for token, v in P.items():
        g = next((g for g, t in tok.items() if token in (t.get('home_token'), t.get('away_token'))), None)
        home = g is not None and tok[g].get('home_token') == token
        title = (meta.get(str(g)) or {}).get('title') or str(g)
        teams = title.split(' v ', 1) if ' v ' in title else [title, title]
        who = (teams[0] if home else teams[1]).strip()
        sh, cost = float(v.get('shares', 0)), float(v.get('cost', 0))
        if sh < 0.5:                                     # the hundredths a sale leaves behind (exit_keep_shares): counted, not listed
            tiny.append(cost)
            continue
        paid = cost / sh if sh else 0.0
        q = c.execute("SELECT ts_ms, bid, ask FROM pm_quotes WHERE match_id = ? AND outcome = 'home' ORDER BY ts_ms DESC LIMIT 1", (int(g),)).fetchone() if (c and g) else None
        bid = ask = None
        if q and q[1] is not None and q[2] is not None:
            bid, ask = (q[1], q[2]) if home else (round(1 - q[2], 4), round(1 - q[1], 4))
        at_bid = sh * (bid - paid) if bid is not None else None
        at_mid = sh * ((bid + ask) / 2 - paid) if bid is not None else None
        t_in = min([l[2] for l in lots.get(str(g), [])] or [now])
        offer = [o for o in (k.get('orders') or []) if o.get('real') and o.get('token') == token and o.get('kind') == 'exit']
        why = (f'sale offer {offer[0]["price"] * 100:.0f}c' if offer else 'under 5 shares: rides to the result' if sh < 5 - 1e-9
               else 'no sale offer now (spread under 2c, bookmakers on our side, or no line)')
        tot_cost += cost
        tot_bid += at_bid or 0.0
        tot_mid += at_mid or 0.0
        rows.append((t_in, f'• {who} ({title[:40]})\n   {sh:g} @ {paid * 100:.0f}c · now {bid * 100:.0f}/{ask * 100:.0f}c · {at_bid:+.2f} at the bid, {at_mid:+.2f} at the middle · held {int((now - t_in) // 60000)} m · {why}'
                     if bid is not None else f'• {who} ({title[:40]})\n   {sh:g} @ {paid * 100:.0f}c · no book now · held {int((now - t_in) // 60000)} m · {why}'))
    n = len(P) - len(tiny)
    head = f'{"REAL" if k.get("real") else "Real OFF"} · {n} open position{"" if n == 1 else "s"} · cost ${tot_cost:.2f} · {tot_bid:+.2f} at the bid, {tot_mid:+.2f} at the middle'
    if acc_d is not None:
        head += f' · account {acc_d:+.2f} since Real went on'
    out(head)
    for _, r in sorted(rows):
        out(r)
    if tiny:
        out(f'+ {len(tiny)} leftover{"" if len(tiny) == 1 else "s"} under half a share (cost ${sum(tiny):.2f}): wait for the result')
    if not rows and not tiny:
        out('nothing held')


def report(real_dir, twin_dir, db, paper=False, since=None, out=print):
    tag = '' if paper else 'real_'
    lines = jl(os.path.join(real_dir, tag + 'orders.jsonl'))
    jr = jl(os.path.join(real_dir, tag + 'journal.jsonl'))
    if since is None:
        since = min([j['t'] for j in lines[:1] + jr[:1]] or [0])
    lines = [j for j in lines if j['t'] >= since]
    jr = [j for j in jr if j['t'] >= since]
    tokens = json.load(open(os.path.join(real_dir, 'tokens.json'))) if os.path.exists(os.path.join(real_dir, 'tokens.json')) else {}
    tw_fills = [j for j in jl(os.path.join(twin_dir, 'journal.jsonl'), since - 60_000) if j.get('kind') == 'fill']
    tw_closes = [j for j in jl(os.path.join(twin_dir, 'journal.jsonl'), since) if j.get('kind') == 'close']
    K = [] if paper else keeper_rows(db, since - 5000)
    out(f'{"PAPER REHEARSAL of" if paper else "REAL RUN of"} {real_dir}  since {when(since) if since else "-"}  (paper copy: {twin_dir})')
    if not lines:
        out('   no orders yet.')
        return {}
    O = bot_orders(lines)
    # ---- the keeper's answer per order (real): the placement row, its fills, its cancel
    places = [k for k in K if k.get('what') == 'place']
    fills_k = [k for k in K if k.get('what') == 'fill']
    cancels = [k for k in K if k.get('what') in ('cancel', 'cancel all')]
    fills_b = [j for j in jr if j.get('kind') == 'fill' and (j.get('real') or paper)]
    used = set()
    for o in O:
        o['venue'] = None
        if paper:
            continue
        for i, k in enumerate(places):
            if i in used or k.get('token') != o['token'] or k.get('side') != o['side'].lower() or abs(float(k.get('price') or -1) - o['price']) > 1e-6:
                continue
            if o['t'] - 1000 <= k['ts_ms'] <= (o['end'] + 1500 if o['end'] else o['t'] + 15_000):     # placed while the bot still wanted it
                used.add(i)
                o['venue'] = k
                break
    res = collections.Counter()
    rows = []
    for o in O:
        end = o['end']
        if paper:
            f = paper_fill_for(o, fills_b, tokens, end)
            o.update(filled=float(f['shares']) if f else 0.0, first_fill=int(f['trade']['ts']) if f else None, fill_px=f['price'] if f else None, placed=o['t'] + 300, ok=True)
        else:
            v = o['venue']
            if v is None:
                o.update(filled=0.0, first_fill=None, placed=None, ok=False)
                continue
            if not v.get('ok'):
                o.update(filled=0.0, first_fill=None, placed=None, ok=False, why=v.get('error'))
                continue
            oid = v.get('order_id')
            fs = [j for j in fills_b if j.get('order_id') == oid]
            o.update(ok=True, placed=v['ts_ms'], order_id=oid, latency=v.get('latency_ms'), prep=v.get('prep_ms'), status=v.get('status'),
                     filled=sum(float(j['shares']) for j in fs), first_fill=min([int(j.get('venue_ts') or j['t']) for j in fs] or [0]) or None,
                     fill_px=fs[0]['price'] if fs else None)
            cx = next((k['ts_ms'] for k in cancels if oid in (k.get('ids') or [])), None)
            o['end_venue'] = cx
        tw = paper_fill_for(o, tw_fills, tokens, o['first_fill'] or end)
        o['paper'] = tw
        rows.append(o)
    for kind in ('entry', 'exit'):
        R = [o for o in rows if o['kind'] == kind]
        if not R:
            continue
        got = [o for o in R if o['filled'] > 1e-9]
        tw = [o for o in R if o['paper']]
        both = sum(1 for o in R if o['filled'] > 1e-9 and o['paper'])
        only_p = sum(1 for o in R if o['filled'] <= 1e-9 and o['paper'])
        only_r = sum(1 for o in R if o['filled'] > 1e-9 and not o['paper'])
        rest = [o['first_fill'] - o['placed'] for o in got if o['first_fill'] and o['placed']]
        rest_p = [int(o['paper']['trade']['ts']) - o['t'] for o in tw]
        sh_o, sh_f = sum(float(o['size']) for o in R), sum(min(o['filled'], float(o['size'])) for o in R)
        res[kind + ' orders'] = len(R)
        res[kind + ' filled'] = len(got)
        res[kind + ' paper filled'] = len(tw)
        out(f'\n{kind.upper()} ORDERS that reached {"the paper book" if paper else "Polymarket"}: {len(R)}')
        out(f'   filled (any part): {len(got)} = {100 * len(got) / len(R):.0f}%   | shares filled {sh_f:g} of {sh_o:g} ordered ({100 * sh_f / sh_o if sh_o else 0:.0f}%)'
            f' | part fills {sum(1 for o in got if o["filled"] < float(o["size"]) - 1e-9)}')
        out(f'   the paper copy filled the same order: {len(tw)} = {100 * len(tw) / len(R):.0f}%   | both {both}, only paper {only_p}, only real {only_r}, neither {len(R) - both - only_p - only_r}')
        out(f'   resting until the first fill: real median {ms(med(rest))} (longest {ms(max(rest) if rest else None)}) | paper median {ms(med(rest_p))}')
        px_off = [round((o['fill_px'] - home_side(o, tokens)[1]) * 100, 2) for o in got if o.get('fill_px') is not None]
        if px_off:
            out(f'   fill price against our order price (home terms, cents): {collections.Counter(px_off).most_common(4)}')
    # ---- delays
    dec = [o['t'] - o['as_of'] for o in O if o.get('as_of')]
    hand = [o['placed'] - o['t'] for o in rows if o.get('placed') and not paper]
    lat = [float(o['latency']) for o in rows if o.get('latency') is not None]
    out('\nDELAYS')
    out(f'   data -> the bot decided and handed over the order: median {ms(med(dec))}, slowest {ms(max(dec) if dec else None)} ({len(dec)} orders)')
    if not paper:
        out(f'   handed over -> Polymarket answered "placed": median {ms(med(hand))}, slowest {ms(max(hand) if hand else None)} | the trip itself: median {ms(med(lat))}, slowest {ms(max(lat) if lat else None)}')
        pulls = [o['end_venue'] - o['end'] for o in rows if o.get('end') and o.get('end_venue')]
        out(f'   the bot pulled an order -> Polymarket cancelled it: median {ms(med(pulls))}, slowest {ms(max(pulls) if pulls else None)} ({len(pulls)} cancels)')
        ref = [k for k in K if k.get('what') == 'place' and not k.get('ok')]
        out(f'   refused by Polymarket: {len(ref)}' + ('' if not ref else ' | ' + '; '.join(f'{n}x {w[:70]}' for w, n in collections.Counter(str(k.get("error")) for k in ref).most_common(4))))
        out(f'   bot orders the keeper never placed: {sum(1 for o in O if o["venue"] is None)} (pulled before the next hand-off, or refused by the keeper\'s own limits)')
        if fills_k and len(fills_k) != len([j for j in fills_b if j.get('real')]):
            out(f'   CHECK: the keeper logged {len(fills_k)} fills, the bot booked {len([j for j in fills_b if j.get("real")])}')
    # ---- money
    cl = [j for j in jr if j.get('kind') == 'close']
    games = {j.get('g') for j in cl}
    twc = [j for j in tw_closes if j.get('g') in games]
    out('\nCLOSED TRADES')
    out(f'   {"paper rehearsal" if paper else "real"}: {len(cl)} closed, {sum(1 for j in cl if j.get("pnl", 0) > 1e-9)} won, ${sum(j.get("pnl", 0) for j in cl):+.2f}'
        f' | the paper copy in the same games: {len(twc)} closed, ${sum(j.get("pnl", 0) for j in twc):+.2f}')
    capl = [j for j in jr if j.get('kind') == 'real_cap']
    if not paper:
        n_e = len({j.get('order_id') for j in fills_b if j.get('real') and j.get('what') == 'entry'})
        out(f'   real entries filled: {n_e}' + (f' - the cap was reached at {when(capl[0]["t"])}' if capl else ''))
    out('\nEACH ORDER (newest last)')
    for o in rows[-25:]:
        out(f'   {when(o["t"])} {o["kind"]:<5} {o["side"]} {o["size"]:g} @ {o["price"] * 100:.0f}c  {str(o.get("title"))[:34]:<34} '
            + ('NOT PLACED ' + str(o.get('why') or '')[:40] if not o.get('ok') else
               f'filled {o["filled"]:g}' + (f' after {ms(o["first_fill"] - o["placed"])}' if o.get('first_fill') and o.get('placed') else '') + f' | paper {"filled" if o["paper"] else "no fill"}'))
    res['rows'] = len(rows)
    return res


def selftest():
    """A made-up real run: 3 entry orders reach Polymarket; A fills in full after 4 s, B fills 2 of 5 shares, C never
    fills and is cancelled; one more order is refused. The paper copy fills A and C (not B). Known answers checked."""
    d = tempfile.mkdtemp(prefix='real-report-')
    real, twin = os.path.join(d, 'real'), os.path.join(d, 'twin')
    os.makedirs(real); os.makedirs(twin)
    T = 1_800_000_000_000
    json.dump({'1': {'home_token': 'H1', 'away_token': 'A1'}, '2': {'home_token': 'H2', 'away_token': 'A2'}}, open(os.path.join(real, 'tokens.json'), 'w'))
    W = lambda p, L: open(p, 'w').write(''.join(json.dumps(x) + '\n' for x in L))
    o = lambda t, do, g, tok, px, kind='entry': {'t': t, 'do': do, 'as_of': t - 600, 'game': g, 'title': f'game {g}', 'token': tok, 'side': 'BUY', 'price': px, 'size': 5.0, 'post_only': True, 'kind': kind}
    W(os.path.join(real, 'real_orders.jsonl'), [o(T, 'place', 1, 'H1', 0.40), o(T + 100, 'place', 2, 'A2', 0.30), o(T + 200, 'place', 1, 'A1', 0.55), o(T + 300, 'place', 2, 'H2', 0.66),
                                                 o(T + 20_000, 'cancel', 1, 'A1', 0.55), o(T + 20_000, 'cancel', 2, 'A2', 0.30)])
    W(os.path.join(real, 'real_journal.jsonl'), [
        {'t': T + 5000, 'kind': 'fill', 'real': True, 'g': 1, 'what': 'entry', 'side': 'buy', 'price': 0.40, 'shares': 5.0, 'order_id': 'oA', 'venue_ts': T + 4700},
        {'t': T + 9000, 'kind': 'fill', 'real': True, 'g': 2, 'what': 'entry', 'side': 'sell', 'price': 0.70, 'shares': 2.0, 'order_id': 'oB', 'venue_ts': T + 8600},
        {'t': T + 60_000, 'kind': 'close', 'g': 1, 'pnl': 0.25}])
    W(os.path.join(twin, 'journal.jsonl'), [
        {'t': T + 4200, 'kind': 'fill', 'g': 1, 'what': 'entry', 'side': 'buy', 'price': 0.40, 'shares': 5.0, 'trade': {'ts': T + 4100}},
        {'t': T + 12_000, 'kind': 'fill', 'g': 1, 'what': 'entry', 'side': 'sell', 'price': 0.45, 'shares': 5.0, 'trade': {'ts': T + 11_900}},
        {'t': T + 61_000, 'kind': 'close', 'g': 1, 'pnl': 0.30}])
    db = os.path.join(d, 'db.sqlite')
    c = sqlite3.connect(db)
    c.execute('CREATE TABLE bot_orders(id INTEGER PRIMARY KEY, ts_ms INTEGER NOT NULL, bot TEXT NOT NULL, venue TEXT NOT NULL, ok INTEGER NOT NULL, data TEXT NOT NULL)')
    rows = [(T + 700, 1, {'what': 'place', 'order_id': 'oA', 'status': 'live', 'token': 'H1', 'side': 'buy', 'price': 0.40, 'shares': 5.0, 'kind': 'entry', 'latency_ms': 180}),
            (T + 800, 1, {'what': 'place', 'order_id': 'oB', 'status': 'live', 'token': 'A2', 'side': 'buy', 'price': 0.30, 'shares': 5.0, 'kind': 'entry', 'latency_ms': 210}),
            (T + 900, 1, {'what': 'place', 'order_id': 'oC', 'status': 'live', 'token': 'A1', 'side': 'buy', 'price': 0.55, 'shares': 5.0, 'kind': 'entry', 'latency_ms': 250}),
            (T + 1000, 0, {'what': 'place', 'token': 'H2', 'side': 'buy', 'price': 0.66, 'shares': 5.0, 'error': 'not enough balance'}),
            (T + 5000, 1, {'what': 'fill', 'order_id': 'oA'}), (T + 9000, 1, {'what': 'fill', 'order_id': 'oB'}),
            (T + 20_400, 1, {'what': 'cancel', 'ids': ['oC', 'oB'], 'canceled': 2})]
    for ts, ok, data in rows:
        c.execute("INSERT INTO bot_orders(ts_ms, bot, venue, ok, data) VALUES (?, 'maker', 'polymarket', ?, ?)", (ts, ok, json.dumps(data)))
    c.commit(); c.close()
    text = []
    r = report(real, twin, db, out=text.append)
    print('\n'.join(text))
    assert r['entry orders'] == 3, r            # the refused one never reached Polymarket
    assert r['entry filled'] == 2, r            # A in full, B in part
    assert r['entry paper filled'] == 2, r      # paper filled A, and C (the away side of game 1 at 55c = home 45c)
    body = '\n'.join(text)
    assert 'part fills 1' in body and 'both 1, only paper 1, only real 1, neither 0' in body, body
    assert 'refused by Polymarket: 1' in body and 'real median 5.9 s (longest 7.8 s) | paper median 7.9 s' in body, body
    assert 'real: 1 closed, 1 won, $+0.25' in body and 'paper copy in the same games: 1 closed, $+0.30' in body, body
    print('\nselftest: OK')


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--real', default=os.path.join(H, 'maker_freal'))
    ap.add_argument('--twin', default=os.path.join(H, 'maker_f5'))
    ap.add_argument('--db', default=os.path.join(H, 'oddsfeed.db'))
    ap.add_argument('--paper', action='store_true')
    ap.add_argument('--since', help='"YYYY-MM-DD HH:MM" (default: the first order in the files)')
    ap.add_argument('--selftest', action='store_true')
    ap.add_argument('--positions', action='store_true', help='only the open REAL positions')
    a = ap.parse_args()
    if a.selftest:
        return selftest()
    if a.positions:
        return positions(os.path.expanduser(a.real), os.path.expanduser(a.db))
    since = dt.datetime.strptime(a.since, '%Y-%m-%d %H:%M').timestamp() * 1000 if a.since else None
    if not a.paper:
        positions(os.path.expanduser(a.real), os.path.expanduser(a.db))      # what is open comes first (/realreport in Telegram)
        print()
    report(os.path.expanduser(a.real), os.path.expanduser(a.twin), os.path.expanduser(a.db), paper=a.paper, since=since)


if __name__ == '__main__':
    main()
