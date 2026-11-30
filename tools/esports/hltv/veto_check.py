r"""HLTV veto check.

Finds matches on https://www.hltv.org/matches that are either
  - live but still 0-0 (series), or
  - starting within the next 30 minutes,
then opens each match page and extracts the REAL veto (the Simulated veto
is ignored). Prints a summary and a JSON array (or writes it to -o FILE).

Usage: .venv\Scripts\python.exe tools/esports/hltv/veto_check.py [-o out.json] [--no-fetch]

Uses camoufox headless (plain requests get 403 from Cloudflare).
"""
import argparse, json, pathlib, re, sys, time

BASE = "https://www.hltv.org"
WINDOW_S = 30 * 60


def page_text(url, sleep_s=4.0):
    """Render a page with camoufox and return its HTML."""
    from camoufox.sync_api import Camoufox
    with Camoufox(headless=True) as b:
        p = b.new_page()
        p.goto(url, wait_until="domcontentloaded", timeout=60000)
        for _ in range(30):  # wait out a Cloudflare challenge
            if "just a moment" not in p.title().lower():
                break
            time.sleep(1)
        time.sleep(sleep_s)  # let JS finish
        html = p.content()
        b.close()
    return html


def _attr(seg, name):
    m = re.search(name + r'="([^"]*)"', seg)
    return m.group(1) if m else None


def row_blocks(html):
    """One dict per match row on /matches (deduped by match id)."""
    out, seen = {}, set()
    for m in re.finditer(r'<div class="match-wrapper[^"]*"', html):
        seg = html[m.start():m.start() + 12000]
        mid = _attr(seg, "data-match-id")
        if not mid or mid in seen:
            continue
        seen.add(mid)
        r = {
            "id": mid,
            "live": _attr(seg, "live") == "true",
            "event": _attr(seg, "data-event-headline") or "",
            "teams": re.findall(r'class="match-teamname text-ellipsis">([^<]*)<',
                                seg[:seg.find('match-fixtures-placeholder')])[:2],
            "format": (re.search(r'<div class="match-meta">([^<]*)</div>', seg) or [None, ""])[1],
            "url": None,
        }
        a = re.search(r'href="(/matches/' + mid + r'/[^"]+)"', seg)
        r["url"] = BASE + a.group(1) if a else f"{BASE}/matches/{mid}"
        if r["live"]:
            t1, t2 = _attr(seg, "data-team1-id"), _attr(seg, "data-team2-id")
            for team, slot in ((t1, "t1"), (t2, "t2")):
                ms = re.search(r'data-livescore-current-map-score="(\d+)" data-livescore-team="' + team, seg)
                won = re.search(r'data-livescore-maps-won-for="[^"]*" data-livescore-team="' + team + r'"[^>]*>(\d+)<', seg)
                r[slot + "_map_score"] = int(ms.group(1)) if ms else None
                r[slot + "_maps_won"] = int(won.group(1)) if won else None
        else:
            t = re.search(r'class="match-time"[^>]*data-unix="(\d+)"', seg)
            r["start_unix_ms"] = int(t.group(1)) if t else None
            r["start"] = (re.search(r'class="match-time"[^>]*>([^<]*)<', seg) or [None, ""])[1]
        out[mid] = r
    return list(out.values())


def veto_lines(html):
    """Numbered steps of the REAL veto box; None if the box is not on the page."""
    i = html.find('standard-box veto-box real-veto-only')
    if i < 0:
        return None
    j = html.find('class="padding"', i)
    if j < 0:
        return []
    seg = html[j:j + 4000]
    k = seg.find('simulated-veto-title')  # end of the real box
    if k > 0:
        seg = seg[:k]
    lines = re.findall(r'>(\d+\..*?)\s*</div>', seg)
    return [re.sub(r'\s+', ' ', x).strip() for x in lines]


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("-o", "--out", help="also write the results as JSON to this file")
    ap.add_argument("--no-fetch", action="store_true",
                    help="do not open the match pages (report the candidate list only)")
    args = ap.parse_args()

    now_ms = int(time.time() * 1000)
    rows = row_blocks(page_text(BASE + "/matches"))

    picks = []
    for r in rows:
        if r["live"]:
            if r.get("t1_maps_won") == 0 and r.get("t2_maps_won") == 0:
                picks.append({**r, "why": "live 0-0"})
        elif r.get("start_unix_ms") and 0 <= r["start_unix_ms"] - now_ms <= WINDOW_S * 1000:
            picks.append({**r, "why": f"upcoming in {(r['start_unix_ms'] - now_ms) // 60000} min"})

    print(f"{len(rows)} rows on /matches; {len(picks)} candidates")
    for r in picks:
        if args.no_fetch:
            print(f"  [{r['why']}] {r['teams'][0] if r['teams'] else '?'} vs {r['teams'][1] if len(r['teams']) > 1 else '?'} ({r['event']}) {r['url']}")
            continue
        html = page_text(r["url"], sleep_s=6)
        steps = veto_lines(html)
        r["real_veto"] = steps
        done = bool(steps) and any(re.search(r'\b(left over|left|remained|last map|was picked)\b', s.lower()) for s in steps)
        r["veto_done"] = done
        team = r["teams"][0] if r["teams"] else "?"
        vs = f" vs {r['teams'][1]}" if len(r["teams"]) > 1 else ""
        print(f"  [{r['why']}] {team}{vs} ({r['event']})  veto {'DONE' if done else ('in progress' if steps else 'not started')}")
        if steps:
            for s in steps:
                print(f"      {s}")

    if args.out:
        pathlib.Path(args.out).write_text(json.dumps(picks, indent=2, ensure_ascii=False), encoding="utf-8")
        print(f"JSON written to {args.out}")


if __name__ == "__main__":
    main()
