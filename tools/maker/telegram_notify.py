"""Telegram messages for the resting-orders bot (tools/maker/paperbot.py). SEND ONLY: it never reads Telegram.

Why a separate program (24 Nov 2026): one Telegram bot can be READ by one program only. The PC's collector reads
the owner's bot (the commands), so on the Mac nothing may ask Telegram for messages: two readers cut each other off
and a command such as /realon could land on either machine. Sending needs no reading. This script only calls
sendMessage, with the token and the chat taken from a settings file it never prints.

It follows <data>/journal.jsonl (fills, closed trades, results, the line a minute) and sends
  - one message when it starts;
  - a digest every --every minutes when something filled or closed (wallet, fills, the closed trades);
  - "still running" every --quiet hours when nothing happened;
  - a picture of the profit since the start (chart.py; also kept as <data>/chart.png) every --chart-every hours when
    trades have closed since the last one; real money is drawn beside paper once the bot has a real journal;
  - at once, and again every hour while it lasts: the bot is not running, its error file has text, its status file
    is stale, or the status says REAL MONEY (this script is started for a paper bot).

usage: python -I -u tools/maker/telegram_notify.py --data ~/swifteye/maker --telegram ~/swifteye/telegram.full.json --label Mac
       add --dry to print the messages instead of sending them
State (how far the journal was read) is kept in <data>/notify_state.json, so a restart sends nothing twice.
"""
import argparse
import datetime as dt
import json
import os
import sys
import time
import urllib.request
import uuid

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
try:
    import chart as CH
except Exception as e:                                # no matplotlib here: text only
    CH = None
    print('no pictures:', repr(e)[:120], flush=True)


def send(tg, text, dry=False):
    """True when Telegram took the message. Nothing of the token or the address is ever printed."""
    if dry:
        print('--- would send ---\n' + text + '\n', flush=True)
        return True
    body = json.dumps({'chat_id': tg['chat_id'], 'text': text[:3900], 'disable_web_page_preview': True}).encode()
    req = urllib.request.Request('https://api.telegram.org/bot' + tg['token'] + '/sendMessage', data=body, headers={'Content-Type': 'application/json'})
    try:
        with urllib.request.urlopen(req, timeout=20) as r:
            return bool(json.loads(r.read().decode()).get('ok'))
    except Exception as e:
        print(f'{dt.datetime.now().strftime("%d %b %H:%M:%S")} send failed: {type(e).__name__} {getattr(e, "code", "")}', flush=True)
        return False


def send_photo(tg, path, caption, dry=False):
    """A picture to the same chat (multipart upload by hand: no extra package)."""
    if dry:
        print(f'--- would send the picture {path} ---\n{caption}\n', flush=True)
        return True
    b = uuid.uuid4().hex
    part = lambda name, val: f'--{b}\r\nContent-Disposition: form-data; name="{name}"\r\n\r\n{val}\r\n'.encode()
    body = part('chat_id', tg['chat_id']) + part('caption', caption[:1000]) + (
        f'--{b}\r\nContent-Disposition: form-data; name="photo"; filename="chart.png"\r\nContent-Type: image/png\r\n\r\n'.encode() + open(path, 'rb').read() + f'\r\n--{b}--\r\n'.encode())
    req = urllib.request.Request('https://api.telegram.org/bot' + tg['token'] + '/sendPhoto', data=body, headers={'Content-Type': 'multipart/form-data; boundary=' + b})
    try:
        with urllib.request.urlopen(req, timeout=40) as r:
            return bool(json.loads(r.read().decode()).get('ok'))
    except Exception as e:
        print(f'{dt.datetime.now().strftime("%d %b %H:%M:%S")} picture not sent: {type(e).__name__} {getattr(e, "code", "")}', flush=True)
        return False


def money(x):
    return f'{"+" if x >= 0 else "-"}${abs(x):.2f}'


def alive(pid_file):
    try:
        os.kill(int(open(pid_file).read().strip()), 0)
        return True
    except Exception:
        return False


def real_only(a, tg):
    """--real-only FOLDER (26 Nov 2026, owner: "I only want a message when a trade goes through, and i want a chart
    showing progress throughout the time it's on. Little text, more depth per letter in the messages"): nothing but ONE
    picture per REAL trade of the real bot (an entry filled, an exit filled, a holding paid at the result), each showing
    the real profit since Real went on against the paper copy's (--twin), with every real fill marked."""
    import sqlite3
    real = os.path.expanduser(a.real_only)
    twin = os.path.expanduser(a.twin) if a.twin else None
    jp, sp = os.path.join(real, 'real_journal.jsonl'), os.path.join(real, 'notify_real_state.json')
    st = json.load(open(sp)) if os.path.exists(sp) else {'offset': os.path.getsize(jp) if os.path.exists(jp) else 0, 't0': None}
    db = os.path.join(os.path.dirname(real), 'oddsfeed.db')

    def keeper():
        try:
            return json.load(urllib.request.urlopen(a.api.rstrip('/') + '/maker', timeout=5))
        except Exception:
            return {}

    def placed_ms(order_id):
        try:
            c = sqlite3.connect('file:' + db + '?mode=ro', uri=True, timeout=5)
            r = c.execute("SELECT ts_ms FROM bot_orders WHERE bot = 'maker' AND json_extract(data, '$.what') = 'place' AND json_extract(data, '$.order_id') = ? LIMIT 1", (order_id,)).fetchone()
            c.close()
            return r[0] if r else None
        except Exception:
            return None

    def twin_filled(j):
        if not twin:
            return None
        t = int(j.get('venue_ts') or j['t'])
        try:
            for line in open(os.path.join(twin, 'journal.jsonl'), encoding='utf-8', errors='replace'):
                if '"fill"' not in line or f'"g": {j["g"]},' not in line:
                    continue
                f = json.loads(line)
                if f.get('what') == j.get('what') and f.get('side') == j.get('side') and abs(float(f.get('price', -1)) - float(j['price'])) < 1e-6 \
                        and abs(int((f.get('trade') or {}).get('ts', f['t'])) - t) <= 15_000:
                    return True
        except Exception:
            return None
        return False

    def picture(t0, events):
        R = CH.read(jp, since=t0)
        if not R:
            return None
        now = int(time.time() * 1000)
        R['t0'], R['t1'] = t0, max(now, R['t1'])
        series = [('Real', CH.COLOURS[0], R)]
        if twin:
            T = CH.read(os.path.join(twin, 'journal.jsonl'), since=t0)
            if T:
                T['t0'], T['t1'] = t0, R['t1']
                series.append(('Paper copy', CH.COLOURS[1], T))
        marks = []
        for line in open(jp, encoding='utf-8', errors='replace'):
            if '"fill"' in line:
                f = json.loads(line)
                if f.get('real') and f['t'] >= t0:
                    v_ = f.get('venue') or {}
                    marks.append((int(f.get('venue_ts') or f['t']), f'{"B" if (v_.get("side") or f["side"]).upper() == "BUY" else "S"} {float(v_.get("price", f["price"])) * 100:.0f}c'))
        out = os.path.join(real, 'chart_real.png')
        CH._plot(series, f'Real test · since {dt.datetime.fromtimestamp(t0 / 1000).strftime("%d %b %H:%M")}', [], out,
                 note='Profit of closed trades since Real went on ($) · B / S = real fills', marks=marks[-12:])
        return out, R, series[1][2] if len(series) > 1 else None

    def hm(ms):
        m = int(max(ms, 0) // 60000)
        return f'{m // 60}h{m % 60:02d}m'

    def run_status(k, final=False):
        """26 Nov 2026 (owner: "Make it send notifications every 5 min as a run status update"): one picture + three lines."""
        t0 = int(st.get('t0') or 0)
        if not t0:
            return
        now = int(time.time() * 1000)
        end = None
        try:
            r = json.load(open(os.path.join(real, 'run.json')))
            if int(r.get('armed_ms', -1)) == t0:
                end = int(r['ends_ms'])
        except Exception:
            pass
        R = CH.read(jp, since=t0) if CH else None
        closed = R['profit'] if R else 0.0
        fills = sum(1 for line in open(jp, encoding='utf-8', errors='replace') if '"fill"' in line and '"real": true' in line and json.loads(line)['t'] >= t0)
        o = CH.open_shares(os.path.join(real, 'real_status.txt')) if CH else None
        open_pl = (o[2] - o[0]) if o and o[0] > 0.005 else 0.0
        P = CH.read(os.path.join(twin, 'journal.jsonl'), since=t0) if (CH and twin) else None
        paper = (P['profit'] if P else 0.0) if twin else None   # closed trades entered since the run began (its open shares may predate the run)
        acc = k.get('account') or {}
        acc_d = (acc['worth_now'] - acc['worth_at_arming']) if acc.get('worth_now') is not None and acc.get('worth_at_arming') is not None else None
        resting = sum(1 for x in (k.get('orders') or []) if x.get('real'))
        when = f'{dt.datetime.fromtimestamp(t0 / 1000).strftime("%H:%M")}' + (f' → {dt.datetime.fromtimestamp(end / 1000).strftime("%H:%M")}' if end else '')
        head = (f'🏁 run ended · {when} · {hm(now - t0)}' if final else
                f'⏱ {when} · {hm(now - t0)} in' + (f', {hm(end - now)} left' if end else ''))
        line2 = f'💵 real {money(closed + open_pl)} (closed {money(closed)}, open {money(open_pl)}) · {fills} fills · {resting} up'
        line3 = ' · '.join(x for x in ((f'📝 paper copy closed {money(paper)}' if paper is not None else ''), (f'account {money(acc_d)}' if acc_d is not None else '')) if x)
        cap_text = '\n'.join(x for x in (head, line2, line3) if x)
        pic = picture(t0, []) if CH else None
        if pic:
            send_photo(tg, pic[0], cap_text, a.dry)
        else:
            send(tg, cap_text, a.dry)

    print(f'{dt.datetime.now().strftime("%d %b %H:%M:%S")} real-only: one picture per real trade of {real}, and a run status every {a.status_every:g} min while Real is on', flush=True)
    while True:
        try:
            k = keeper()
            if k.get('real') and k.get('armed_ms'):
                st['t0'] = int(k['armed_ms'])
            if k.get('real') is True:
                if not st.get('was_real'):
                    st['was_real'], st['last_status'] = True, time.time()        # the first status 5 minutes into a run
                elif a.status_every > 0 and time.time() - st.get('last_status', 0) >= a.status_every * 60:
                    st['last_status'] = time.time()
                    run_status(k)
            elif k.get('real') is False and st.get('was_real'):
                st['was_real'] = False
                run_status(k, final=True)
            size = os.path.getsize(jp) if os.path.exists(jp) else 0
            if size < st['offset']:
                st['offset'] = 0
            if size > st['offset']:
                with open(jp, 'rb') as fh:
                    fh.seek(st['offset'])
                    chunk = fh.read(size - st['offset'])
                cut = chunk.rfind(b'\n') + 1                  # whole lines only
                st['offset'] += cut
                lines = [json.loads(x) for x in chunk[:cut].decode('utf-8', 'replace').splitlines() if x.strip().startswith('{')]
                closes = []
                for j in lines:
                    kind = j.get('kind')
                    if kind == 'close':
                        closes.append(j)
                        continue
                    if not ((kind == 'fill' and j.get('real')) or kind == 'result'):
                        continue
                    t0 = st.get('t0') or j['t']
                    mine = [c for c in closes if c.get('g') == j.get('g')]
                    closes = [c for c in closes if c.get('g') != j.get('g')]
                    pic = picture(t0, lines)
                    upto = lambda R: sum(v2 - v1 for (t_, v2), v1 in zip(R['steps'], [0.0] + [v for _, v in R['steps']][:-1]) if t_ <= j['t'] + 1000)
                    real_usd = upto(pic[1]) if pic else 0.0                       # as of THIS trade, even when lines come in a batch
                    paper = upto(pic[2]) if pic and pic[2] else None
                    title = str(j.get('title') or j.get('g'))[:38]
                    full = str(j.get('title') or '')
                    teams = full.split(' v ', 1) if ' v ' in full else [full, full]
                    vv = j.get('venue') or {}
                    home_tok = vv.get('price') is not None and abs(float(vv['price']) - float(j['price'])) < 1e-6   # the token traded is home when its price equals the home-terms price
                    who = (teams[0] if home_tok else teams[1]).strip()[:28]
                    if kind == 'fill':
                        pm = placed_ms(j.get('order_id'))
                        rest = f'rested {(int(j.get("venue_ts") or j["t"]) - pm) / 1000:.1f} s' if pm else ''
                        tw = twin_filled(j)
                        vside = (vv.get('side') or ('BUY' if j['side'] == 'buy' else 'SELL')).upper()
                        vpx = float(vv['price']) if vv.get('price') is not None else float(j['price'])
                        head = f'{"🟢 BOUGHT" if vside == "BUY" else "🔴 SOLD"} {float(j["shares"]):g} {who} @ {vpx * 100:.0f}c · {j.get("what")}\n{title}'
                        mid = ' · '.join(x for x in (rest, {True: 'paper copy filled too', False: 'paper copy did NOT fill', None: ''}[tw]) if x)
                    else:
                        head = f'🏁 RESULT · {title} · home {"won" if j.get("home_won") else "lost"}'
                        mid = ''
                    if mine:
                        pnl = sum(float(c.get('pnl') or 0) for c in mine)
                        held = max(int(c.get('held_s') or 0) for c in mine)
                        mid = (mid + ' · ' if mid else '') + f'trade {money(pnl)} (held {held // 60} m {held % 60} s)'
                    capped = kind == 'fill' and j.get('what') == 'entry' and any(x.get('kind') == 'real_cap' and 0 <= x['t'] - j['t'] <= 10_000 for x in lines)
                    foot = f'real {money(real_usd)} · cash ${float(j.get("cash", 0)):.2f}' + (f' · paper copy {money(paper)}' if paper is not None else '') + (' · cap reached: no more entries' if capped else '')
                    cap_text = '\n'.join(x for x in (head, mid, foot) if x)
                    if pic and CH:
                        send_photo(tg, pic[0], cap_text, a.dry)
                    else:
                        send(tg, cap_text, a.dry)
                json.dump(st, open(sp + '.tmp', 'w'))
                os.replace(sp + '.tmp', sp)
        except Exception as e:
            print(f'{dt.datetime.now().strftime("%d %b %H:%M:%S")} real-only pass failed: {repr(e)[:200]}', flush=True)
        time.sleep(2)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--data', required=True)
    ap.add_argument('--telegram', required=True, help='a json file with "token" and "chat_id"')
    ap.add_argument('--label', default='Mac')
    ap.add_argument('--every', type=float, default=30, help='minutes between digests')
    ap.add_argument('--quiet', type=float, default=6, help='hours between "still running" messages when nothing happens')
    ap.add_argument('--chart-every', type=float, default=3, help='hours between pictures (sent only when trades closed since the last one)')
    ap.add_argument('--compare', action='append', default=[], help='NAME=FOLDER of another bot on the same feed (duo.py): one line about it in every digest, and the picture shows both')
    ap.add_argument('--name', default='A · as built', help='what the first bot is called beside the others')
    ap.add_argument('--dry', action='store_true')
    ap.add_argument('--real-only', help='FOLDER of the real bot: send NOTHING but one picture per real trade (see real_only)')
    ap.add_argument('--twin', help='with --real-only: the paper copy drawn beside the real line')
    ap.add_argument('--api', default='http://127.0.0.1:8787')
    ap.add_argument('--status-every', type=float, default=5, help='with --real-only: minutes between run status pictures while Real is on (0 = none)')
    a = ap.parse_args()
    data = os.path.expanduser(a.data)
    tg = json.load(open(os.path.expanduser(a.telegram)))
    open(os.path.join(os.path.expanduser(a.data), 'notify.pid'), 'w').write(str(os.getpid()))
    assert a.dry or (tg.get('token') and tg.get('chat_id')), 'the settings file has no token or no linked chat'
    if a.real_only:
        return real_only(a, tg)
    jpath, spath = os.path.join(data, 'journal.jsonl'), os.path.join(data, 'notify_state.json')
    others = [tuple(x.split('=', 1)) for x in a.compare]
    bots = [(a.name, data)] + [(n, os.path.expanduser(f)) for n, f in others]
    head = f'{a.label} · resting-orders PAPER bot' + ('s' if others else '')

    def versus():
        """One line a bot, counted from the moment the youngest began (chart.compare_numbers)."""
        if not (others and CH):
            return []
        try:
            since, R = CH.compare_numbers(bots)
            if not R:
                return []
            return [f'Side by side since {dt.datetime.fromtimestamp(since / 1000).strftime("%d %b %H:%M")} (trades entered from then on):'] + [
                f' {n}: {money(r["profit"])}, {r["closed"]} closed, {r["won"]} won' + (f', {r["stops"]} stops' if r['stops'] else '') for n, r in R]
        except Exception as e:
            return [f'(side by side not available: {repr(e)[:80]})']

    def picture():
        """-> (path, caption, mark): both bots on one scale when there is a second one."""
        if others:
            since, R = CH.compare_numbers(bots)
            path, cap = CH.compare(bots, os.path.join(data, 'chart_compare.png'), label=a.label)
            CH.draw(data, label=a.label)                   # the first bot's own picture stays current on disk
            return path, cap, [[n, r['closed']] for n, r in R]
        S = CH.summary(data)
        path, cap = CH.draw(data, label=a.label)
        return path, cap, [[k, r['closed']] for k, r in sorted(S.items())]
    st = json.load(open(spath)) if os.path.exists(spath) else None
    first = st is None
    if first:
        st = {'offset': os.path.getsize(jpath) if os.path.exists(jpath) else 0, 'last_digest': time.time(), 'last_msg': 0, 'alerts': {}}

    def save():
        json.dump(st, open(spath + '.tmp', 'w'))
        os.replace(spath + '.tmp', spath)

    def status_lines():
        try:
            return open(os.path.join(data, 'status.txt'), encoding='utf-8').read().splitlines()
        except Exception:
            return []

    def pick(lines, start):
        return next((l.strip() for l in lines if l.strip().startswith(start)), '')

    fills, closes, results, minute = [], [], 0, None
    L = status_lines()
    hello = [head + (' · reporter started' if not first else ' · started'), pick(L, 'wallet:') or 'wallet: not written yet', pick(L, 'now:'),
             f'A digest comes every {a.every:g} min when something fills or closes; "still running" every {a.quiet:g} h otherwise.',
             'No order leaves this machine. This reporter only sends: your commands still go to the PC.']
    if first:                                         # a restart of this reporter says nothing
        send(tg, '\n'.join(x for x in hello if x), a.dry)
        st['last_msg'] = time.time()
    save()
    while True:
        # ---- new journal lines (whole lines only)
        try:
            size = os.path.getsize(jpath)
            if size < st['offset']:
                st['offset'] = 0                          # the journal was replaced
            if size > st['offset']:
                with open(jpath, 'rb') as fh:
                    fh.seek(st['offset'])
                    chunk = fh.read()
                cut = chunk.rfind(b'\n') + 1
                for line in chunk[:cut].decode('utf-8', 'replace').splitlines():
                    try:
                        j = json.loads(line)
                    except Exception:
                        continue
                    k = j.get('kind')
                    if k == 'fill': fills.append(j)
                    elif k == 'close': closes.append(j)
                    elif k == 'result': results += 1
                    elif k == 'minute': minute = j
                st['offset'] += cut
        except FileNotFoundError:
            pass
        now = time.time()
        # ---- the digest
        if (fills or closes or results) and now - st['last_digest'] >= a.every * 60:
            pnl = sum(c.get('pnl') or 0 for c in closes)
            n_in, n_out = sum(1 for f in fills if f.get('what') == 'entry'), sum(1 for f in fills if f.get('what') == 'exit')
            mins = max(1, round((now - st['last_digest']) / 60))
            T = [f'{head} · {dt.datetime.now().strftime("%H:%M")}',
                 f'Last {mins} min: {len(fills)} fills (entries {n_in}, exits {n_out}), trades closed {len(closes)} for {money(pnl)}' + (f', {results} games decided' if results else '')]
            if minute:
                T.append(f'Wallet ${minute["cash"] + minute["held"]:.2f} = cash ${minute["cash"]:.2f} + shares ${minute["held"]:.2f} · since start: {minute["closed"]} closed, {money(minute["pnl"])}')
                T.append(f'Watching {minute["games"]} games, {minute["resting"]} orders would be resting')
            if closes:
                T.append('Closed:')
                for c in sorted(closes, key=lambda c: -abs(c.get('pnl') or 0))[:12]:
                    held = c.get('held_s') or 0
                    # prices are kept as the home side's; shown as the price of the side that was held
                    home = (c.get('side') or 1) > 0
                    pi, po = [(x if home else 1 - x) * 100 for x in (c.get('p_in') or 0, c.get('p_out') or 0)]
                    T.append(f' {money(c.get("pnl") or 0)}  {(c.get("title") or "?")[:38]}  {c.get("shares", 0):g} sh of the {"home" if home else "away"} side, {pi:.0f}c -> {po:.0f}c, {held // 60} min' + (f' ({c.get("how")})' if c.get('how') not in (None, 'exit') else ''))
                if len(closes) > 12:
                    T.append(f' ... and {len(closes) - 12} smaller ones')
            T += versus()
            if send(tg, '\n'.join(T), a.dry):
                fills, closes, results = [], [], 0
                st['last_digest'] = st['last_msg'] = now
                save()
                if CH:                                 # keep the pictures on disk current
                    try: picture()
                    except Exception as e: print('chart:', repr(e)[:160], flush=True)
        # ---- quiet for a long time
        elif now - st['last_msg'] >= a.quiet * 3600:
            L = status_lines()
            if send(tg, '\n'.join(x for x in (f'{head} · still running, nothing filled or closed for {(now - st["last_msg"]) / 3600:.0f} h', pick(L, 'wallet:'), pick(L, 'now:')) if x), a.dry):
                st['last_msg'] = now
                save()
        # ---- the picture: when trades closed since the last one, at most every --chart-every hours
        if CH and now - st.get('last_chart', 0) >= a.chart_every * 3600 and now - st.get('chart_tried', 0) >= 600:
            try:
                st['chart_tried'] = now                 # drawn at most every 10 minutes while waiting for a trade to close
                path, cap, mark = picture()
                if any(n for _, n in mark) and mark != st.get('chart_mark'):
                    if path and send_photo(tg, path, f'{head} · {dt.datetime.now().strftime("%d %b %H:%M")}\n{cap}', a.dry):
                        st['last_chart'], st['chart_mark'], st['last_msg'] = now, mark, now
                    save()
            except Exception as e:
                st['chart_tried'] = now
                print('chart:', repr(e)[:160], flush=True)
        # ---- trouble: told at once, and again every hour while it lasts
        trouble = {}
        if not alive(os.path.join(data, 'bot.pid')):
            trouble['down'] = 'the bot is NOT running (its process is gone)'
        try:
            err = open(os.path.join(data, 'bot.err'), encoding='utf-8', errors='replace').read().strip()
        except Exception:
            err = ''
        # Known harmless: when the bot is stopped or restarted, Python's multiprocessing reports the shared-memory
        # handles its workers left behind ("resource_tracker ... leaked semaphore"). Not an error of the running bot.
        real_err = '\n'.join(l for l in err.splitlines() if l.strip() and 'resource_tracker' not in l and 'leaked' not in l
                              and not l.strip().startswith('warnings.warn(') and not l.strip().startswith("n: {'/mp-"))
        if real_err:
            trouble['err'] = 'the bot wrote an error:\n' + real_err[-500:]
        try:
            age = now - os.path.getmtime(os.path.join(data, 'status.txt'))
            if age > 300 and 'down' not in trouble:
                trouble['stale'] = f'the bot has not written its status for {age / 60:.0f} min'
        except Exception:
            pass
        for n, f in bots[1:]:
            try:
                age = now - os.path.getmtime(os.path.join(f, 'status.txt'))
                if age > 300 and 'down' not in trouble:
                    trouble['stale ' + n] = f'{n} has not written its status for {age / 60:.0f} min'
            except Exception:
                trouble['missing ' + n] = f'{n} has no status file in {f}'
        L = status_lines()
        if L and 'REAL MONEY' in L[0] or any('REAL: these orders are on Polymarket' in l for l in L):
            trouble['real'] = 'the status says REAL MONEY. This reporter was started for a paper bot: look at it now.'
        if any('trade stream: NOT connected' in l for l in L) and 'down' not in trouble:
            trouble['stream'] = "Polymarket's trade stream is NOT connected: no paper fill can be counted"
        for key, text in trouble.items():
            if key == 'stream' and now - st['alerts'].get('stream_seen', now) < 300:
                continue                                   # a short drop of the stream mends itself
            if now - st['alerts'].get(key, 0) >= 3600 and send(tg, f'{head} · PROBLEM\n{text}', a.dry):
                st['alerts'][key] = st['last_msg'] = now
                save()
        if 'stream' in trouble:
            st['alerts'].setdefault('stream_seen', now)
        else:
            st['alerts'].pop('stream_seen', None)
        for key in [k for k in st['alerts'] if k not in trouble and k != 'stream_seen']:
            if send(tg, f'{head} · back to normal ({key})', a.dry):
                del st['alerts'][key]
                save()
        time.sleep(20)


if __name__ == '__main__':
    main()
