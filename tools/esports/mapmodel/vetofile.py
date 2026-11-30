"""Reads a veto file (a JSON list of matches with their veto steps) for mapbot.py. Reads a local file only: it fetches
nothing and starts nothing; whatever writes the file runs on its own.

One entry, as tools/esports/hltv/veto_check.py -o writes it:
    {"teams": ["A", "B"], "format": "bo3", "live": false, "start_unix_ms": 1796040000000, "real_veto": [
       "1. A removed Nuke", "2. B removed Train", "3. A picked Mirage", "4. B picked Dust2", "5. B removed Ancient",
       "6. A removed Anubis", "7. Inferno was left over"]}

Where it is looked for (first one that exists): $MAPBOT_VETO, ~/swifteye/mapbot/veto.json, <repository>/out.json
"""
import json
import os
import re

REPO = os.path.abspath(os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', '..', '..'))
MAX_AGE = 45 * 60            # a file older than this is not used at all (the writer looks 30 minutes ahead)
MAX_START_GAP = 2 * 3600     # the entry's own start may differ from Polymarket's by this much, else another match


def path(home):
    for f in (os.environ.get('MAPBOT_VETO'), os.path.join(home, 'veto.json'), os.path.join(REPO, 'out.json')):
        if f and os.path.exists(f):
            return f
    return None


def age(home, now):
    """Seconds since the veto file was written, None when there is none."""
    f = path(home)
    try:
        return now - os.path.getmtime(f) if f else None
    except OSError:
        return None


def veto_maps(steps, fmt, map_name):
    """Maps in playing order (picks, then the one left over), or None unless the veto is complete and every step reads."""
    g = re.search(r'(\d)', fmt or '')
    n = int(g.group(1)) if g else None
    if n not in (1, 3, 5):
        return None
    picks, left = [], None
    for s in steps or []:
        s = re.sub(r'^\s*\d+\.\s*', '', s).strip()
        m = re.search(r'^(.*?)\s+was\s+left\s+over\.?$', s, re.I)
        if m:
            left = map_name(m.group(1))
            if not left:
                return None
            continue
        m = re.search(r'^.+\s+(picked|removed|banned)\s+(\S+(?:\s\d)?)\.?$', s, re.I)
        if not m:
            return None                                   # a step we cannot read: do not guess the order
        if m.group(1).lower() == 'picked':
            mp = map_name(m.group(2))
            if not mp:
                return None
            picks.append(mp)
    maps = picks + ([left] if left else [])
    return maps if len(maps) == n and left and len(set(maps)) == n else None


def read(home, map_name, now, log=print):
    """[{team1, team2, maps, live, start, known_at}] for complete vetoes; live matches are kept even without one."""
    f = path(home)
    if not f:
        return []
    try:
        at = os.path.getmtime(f)
        if now - at > MAX_AGE:
            return []
        with open(f, encoding='utf-8') as h:
            j = json.load(h)
    except Exception as e:                                # half written, gone: the next pass reads it again
        log(f'veto file unreadable: {e}')
        return []
    out = []
    for r in j if isinstance(j, list) else []:
        if not isinstance(r, dict):
            continue
        t = [x for x in r.get('teams') or [] if isinstance(x, str) and x.strip()]
        if len(t) != 2:
            continue
        maps = veto_maps(r.get('real_veto'), r.get('format'), map_name)
        if not maps and not r.get('live'):
            continue
        ms = r.get('start_unix_ms')
        out.append({'team1': t[0], 'team2': t[1], 'maps': maps or [], 'live': bool(r.get('live')),
                    'start': ms / 1000 if ms else None, 'known_at': at})
    return out


def near(entries, start):
    """Entries that can be the match starting at `start` (live ones carry no start: only if it was due already)."""
    out = []
    for e in entries:
        if e['start'] is not None:
            if abs(e['start'] - start) <= MAX_START_GAP:
                out.append(e)
        elif e['known_at'] >= start - 1800:
            out.append(e)
    return out
