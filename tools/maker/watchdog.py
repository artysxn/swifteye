"""The real-money watchdog (26 Nov 2026, owner: "Yes, it can send the fault messages").

Runs on its own (launchd com.swifteye.watchdog), independent of any chat session, and SENDS ONLY (never reads Telegram).
Every 10 s it looks at the collector's order keeper (/maker), the real bot's status and the collector's log, and sends ONE
short Telegram line for a FAULT, at most once every 10 minutes for the same fault:

  while Real is on   the bot is not running / its real status file has not been written for 60 s / the bot and the keeper
                     disagree on the shares for 60 s / the keeper pulled every order for silence / order placements keep
                     failing (5+ in 2 minutes) / the collector does not answer for 30 s / the account is within $3 of the
                     loss stop
  Real goes off      for any reason other than the owner's /realoff ("switched off by hand") or the planned end of a timed
                     run: a guard (loss, kill switch) or a collector restart
  a real bot         that had to start on paper because Real was off ("REAL WAS ASKED FOR BUT ...")

Nothing else: trades and run status come from telegram_notify.py --real-only. Its own lines go to <data>/watchdog.log.
  python -I -u tools/maker/watchdog.py --data ~/swifteye/maker_freal --telegram ~/swifteye/telegram.full.json [--dry] [--once]
"""
import argparse, datetime as dt, json, os, re, subprocess, sys, time, urllib.request

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from telegram_notify import send  # noqa: E402  (send only; prints nothing of the token)

ANSI = re.compile(r'\x1b\[[0-9;]*m')
REPEAT_S = 600


def now_s():
    return time.time()


class Watch:
    def __init__(self, a, tg):
        self.a, self.tg = a, tg
        self.data = os.path.expanduser(a.data)
        self.log_path = os.path.expanduser(a.collector_log)
        self.sent = {}                      # fault -> last time sent
        self.since = {}                     # condition -> first time seen (for "for 60 s" faults)
        self.was_real = None
        self.collector_down_since = None
        self.counts0 = None
        self.log_pos = os.path.getsize(self.log_path) if os.path.exists(self.log_path) else 0
        self.journal_pos = os.path.getsize(os.path.join(self.data, 'journal.jsonl')) if os.path.exists(os.path.join(self.data, 'journal.jsonl')) else 0
        self.armed_ms = None

    def note(self, text):
        line = f'{dt.datetime.now().strftime("%d %b %H:%M:%S")} {text}'
        print(line, flush=True)
        try:
            with open(os.path.join(self.data, 'watchdog.log'), 'a', encoding='utf-8') as fh:
                fh.write(line + '\n')
        except Exception:
            pass

    def fault(self, key, text):
        """One line to Telegram, at most once every REPEAT_S for the same key."""
        t = now_s()
        if t - self.sent.get(key, 0) < REPEAT_S:
            return False
        self.sent[key] = t
        self.note('FAULT ' + text)
        send(self.tg, '⚠️ ' + text, self.a.dry)
        return True

    def held(self, key, cond, secs):
        """True once `cond` has held for `secs` seconds in a row."""
        if not cond:
            self.since.pop(key, None)
            return False
        self.since.setdefault(key, now_s())
        return now_s() - self.since[key] >= secs

    def keeper(self):
        try:
            return json.load(urllib.request.urlopen(self.a.api.rstrip('/') + '/maker', timeout=5))
        except Exception:
            return None

    def new_log_lines(self):
        if not os.path.exists(self.log_path):
            return []
        size = os.path.getsize(self.log_path)
        if size < self.log_pos:
            self.log_pos = 0
        if size == self.log_pos:
            return []
        with open(self.log_path, 'rb') as fh:
            fh.seek(self.log_pos)
            data = fh.read(size - self.log_pos)
        cut = data.rfind(b'\n') + 1
        self.log_pos += cut
        return [ANSI.sub('', l) for l in data[:cut].decode('utf-8', 'replace').splitlines()]

    def new_journal(self):
        p = os.path.join(self.data, 'journal.jsonl')
        if not os.path.exists(p):
            return []
        size = os.path.getsize(p)
        if size < self.journal_pos:
            self.journal_pos = 0
        if size == self.journal_pos:
            return []
        with open(p, 'rb') as fh:
            fh.seek(self.journal_pos)
            data = fh.read(size - self.journal_pos)
        cut = data.rfind(b'\n') + 1
        self.journal_pos += cut
        out = []
        for l in data[:cut].decode('utf-8', 'replace').splitlines():
            try:
                out.append(json.loads(l))
            except Exception:
                pass
        return out

    def step(self):
        k = self.keeper()
        lines = self.new_log_lines()
        # ---- the collector itself
        if k is None:
            if self.collector_down_since is None:
                self.collector_down_since = now_s()
            if self.was_real and now_s() - self.collector_down_since >= 30:
                self.fault('collector', 'Real run: the collector has not answered for 30 s (Polymarket cancels every order after 10 s without its heartbeat).')
            return
        self.collector_down_since = None
        real = bool(k.get('real'))
        # ---- Real switched off: why?
        offs = [l for l in lines if 'real money switched OFF' in l]
        ended = any('real run ended by itself' in l for l in lines)
        if self.was_real and not real:
            why = re.search(r'switched OFF \((.*)\)', offs[-1]).group(1) if offs and re.search(r'switched OFF \((.*)\)', offs[-1]) else ''
            if ended or why == 'switched off by hand':
                self.note(f'Real off ({"the timed run ended" if ended else "by hand"}): no message')
            elif why:
                self.fault('off', f'Real money switched OFF by the keeper: {why}.')
            else:
                self.fault('off', 'Real money is OFF without a switch-off line: most likely the collector restarted (Real is always off after a start).')
        if real and not self.was_real:
            self.armed_ms, self.counts0 = k.get('armed_ms'), dict(k.get('counts') or {})
            self.note('Real is ON: watching')
        self.was_real = real
        if real and self.counts0 is None:
            self.counts0 = dict(k.get('counts') or {})
        # ---- a real bot that had to start on paper
        for j in self.new_journal():
            if j.get('kind') == 'fell_back_to_paper':
                self.fault('fell_back', f'The real bot started on PAPER: {j.get("why", "?")}. /realon arms it again.')
        if not real:
            self.since.clear()
            return
        # ---- while Real is on
        bot_up = subprocess.run(['pgrep', '-f', r'tools/maker/duo\.py --db'], capture_output=True, text=True).stdout.strip() != ''
        rs = os.path.join(self.data, 'real_status.txt')
        age = now_s() - os.path.getmtime(rs) if os.path.exists(rs) else 1e9
        if self.held('bot', not bot_up or age > 60, 15 if not bot_up else 0):
            self.fault('bot', 'Real run: the bot is not running.' if not bot_up else f'Real run: the bot has not written its real status for {age:.0f} s.')
        status = open(rs, encoding='utf-8', errors='replace').read() if os.path.exists(rs) else ''
        if self.held('books', 'DISAGREE' in status, 60):
            self.fault('books', 'Real run: the bot and the keeper DISAGREE on the shares held (for 60 s).')
        c = k.get('counts') or {}
        c0 = self.counts0 or {}
        if c.get('pulled: the bot went silent', 0) > c0.get('pulled: the bot went silent', 0):
            self.fault('silent', 'Real run: the keeper pulled every order (the bot went silent).')
            self.counts0['pulled: the bot went silent'] = c.get('pulled: the bot went silent', 0)
        fails = c.get('placements failed', 0) - c0.get('placements failed', 0)
        hist = self.__dict__.setdefault('fail_hist', [])
        hist.append((now_s(), fails))
        while hist and now_s() - hist[0][0] > 120:
            hist.pop(0)
        if hist and fails - hist[0][1] >= 5:
            self.fault('placements', f'Real run: {fails - hist[0][1]} order placements failed in 2 minutes (last: {(k.get("last_error") or "")[:120]}).')
        acc, lim = k.get('account') or {}, (k.get('limits') or {}).get('max_loss_usd')
        if acc.get('worth_now') is not None and acc.get('worth_at_arming') is not None and lim:
            down = acc['worth_at_arming'] - acc['worth_now']
            if down >= lim - 3:
                self.fault('loss', f'Real run: the account is ${down:.2f} down since Real went on; the loss stop is at ${lim:.0f}.')

    def run(self):
        self.note(f'watchdog started (faults only{", dry" if self.a.dry else ""})')
        while True:
            try:
                self.step()
            except Exception as e:
                self.note(f'watchdog pass failed: {repr(e)[:200]}')
            if self.a.once:
                return
            time.sleep(10)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--data', default='~/swifteye/maker_freal')
    ap.add_argument('--telegram', required=True)
    ap.add_argument('--api', default='http://127.0.0.1:8787')
    ap.add_argument('--collector-log', default='~/swifteye/logs/oddsfeed.log')
    ap.add_argument('--dry', action='store_true')
    ap.add_argument('--once', action='store_true')
    a = ap.parse_args()
    tg = json.load(open(os.path.expanduser(a.telegram)))
    assert a.dry or (tg.get('token') and tg.get('chat_id')), 'the settings file has no token or no linked chat'
    Watch(a, tg).run()


if __name__ == '__main__':
    main()
