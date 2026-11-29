r"""CS2 team table: every VRS-ranked team, last 3 months, map by map.

    python tools/esports/teamtable/build.py            # fetch what is missing, write the table
    python tools/esports/teamtable/build.py --offline  # rebuild from the cache only

Sources (both open to a plain client):
  - Valve's GitHub repository: official global VRS standings (monthly) + rosters.
  - api.bo3.gg: matches, per-map scores, halves by side, round winners.

Resumable: every batch is cached under out/cache, a second run only fetches the rest.
Writes out/teams.json (everything), out/results.csv (one row per team per map played),
out/veto_profiles.csv (one row per team per map, recorded vetoes), out/vetoes.csv (every recorded veto
step), out/veto_profiles_recent.csv and out/vetoes_recovered.csv (recent ones, see recover.py).
"""
import argparse
import bisect
import collections
import csv
import datetime as dt
import gzip
import json
import pathlib
import re
import subprocess
import time
import unicodedata
import urllib.parse
import urllib.request

import recover
import veto

HERE = pathlib.Path(__file__).resolve().parent
OUT = HERE / "out"
CACHE = OUT / "cache"
VALVE = OUT / "valve"
VALVE_URL = "https://github.com/ValveSoftware/counter-strike_regional_standings.git"
API = "https://api.bo3.gg/api/v1/"
PAUSE = 0.4
BATCH = 40


# ---------------------------------------------------------------- fetching
def api(path, **params):
    url = API + path + "?" + urllib.parse.urlencode(params, safe="[],")
    err = None
    for i in range(5):
        try:
            req = urllib.request.Request(url, headers={"User-Agent": "cs-team-table/1.0",
                                                       "Accept-Encoding": "gzip"})
            with urllib.request.urlopen(req, timeout=90) as r:
                raw = r.read()
                if r.headers.get("Content-Encoding") == "gzip":
                    raw = gzip.decompress(raw)
            time.sleep(PAUSE)
            return json.loads(raw)
        except Exception as ex:  # network / 5xx: wait and retry
            err = ex
            time.sleep(4 * (i + 1))
    raise err


def pages(path, limit=100, **params):
    off = 0
    while True:
        r = api(path, **{"page[limit]": limit, "page[offset]": off}, **params)
        yield from r["results"]
        off += limit
        if off >= r["total"]["count"] or not r["results"]:
            return
        if off > 5000:
            raise SystemExit(f"{path}: more than 5000 rows, a filter was probably ignored: {params}")


def slim_match(m):
    games = []
    for z in m.get("games") or []:
        w, l = z.get("winner_team_clan") or {}, z.get("loser_team_clan") or {}
        games.append({"id": z["id"], "n": z["number"], "map": z["map_name"], "status": z["status"],
                      "state": z["state"], "begin": z["begin_at"],
                      "ws": z["winner_clan_score"], "ls": z["loser_clan_score"],
                      "wn": z["winner_clan_name"], "ln": z["loser_clan_name"],
                      "wid": w.get("team_id"), "lid": l.get("team_id")})
    return {"id": m["id"], "slug": m["slug"], "status": m["status"], "start": m["start_date"],
            "bo": m["bo_type"], "tier": m["tier"], "t1": m["team1_id"], "t2": m["team2_id"],
            "t1name": (m.get("team1") or {}).get("name"), "t2name": (m.get("team2") or {}).get("name"),
            "s1": m["team1_score"], "s2": m["team2_score"], "winner": m["winner_team_id"],
            "event": (m.get("tournament") or {}).get("name"), "games": games}


def fetch_matches(start, end, offline):
    """Finished matches, one cache file per day; the last 3 days are always refreshed."""
    out, day, today = [], start, dt.date.today()
    while day <= end:
        f = CACHE / "matches" / f"{day}.json"
        if not f.exists() or (not offline and (today - day).days <= 3):
            if offline:
                raise SystemExit(f"--offline but {f.name} is not cached")
            rows = [slim_match(m) for m in pages(
                "matches", **{"sort": "start_date", "with": "teams,games,tournament",
                              "filter[matches.discipline_id][eq]": 1,
                              "filter[matches.start_date][gt]": f"{day - dt.timedelta(1)}T23:59:59Z",
                              "filter[matches.start_date][lt]": f"{day + dt.timedelta(1)}T00:00:00Z"})]
            f.write_text(json.dumps(rows), encoding="utf-8")
            print(f"  {day}: {len(rows)} matches", flush=True)
        out += json.loads(f.read_text(encoding="utf-8"))
        day += dt.timedelta(1)
    return list({m["id"]: m for m in out}.values())


def fetch_games(ids, offline):
    """Halves and pistol rounds per map; appended to one jsonl file as they arrive."""
    f = CACHE / "games.jsonl"
    have = {}
    if f.exists():
        for line in f.read_text(encoding="utf-8").splitlines():
            g = json.loads(line)
            have[g["id"]] = g
    todo = [i for i in ids if i not in have]
    if offline:
        return have
    for k in range(0, len(todo), BATCH):
        chunk = todo[k:k + BATCH]
        r = api("games", **{"page[limit]": BATCH, "with": "game_side_results,game_rounds",
                            "filter[games.id][in]": ",".join(map(str, chunk))})
        got = {z["id"]: z for z in r["results"]}
        with f.open("a", encoding="utf-8") as fh:
            for i in chunk:
                z = got.get(i)
                g = {"id": i, "halves": [], "pistols": []}
                if z:
                    g["halves"] = [{"o": h["order"], "ot": h["overtime"],
                                    "wn": h["winner_clan_name"], "ws": h["winner_clan_side"],
                                    "w": h["winner_clan_score"], "ln": h["loser_clan_name"],
                                    "l": h["loser_clan_score"]}
                                   for h in sorted(z.get("game_side_results") or [],
                                                   key=lambda h: h["order"])]
                    g["pistols"] = [{"r": x["round_number"], "wn": x["winner_clan_name"],
                                     "ws": x["winner_clan_side"]}
                                    for x in z.get("game_rounds") or []
                                    if x["round_number"] in (1, 13)]
                have[i] = g
                fh.write(json.dumps(g) + "\n")
        print(f"  games {min(k + BATCH, len(todo))}/{len(todo)}", flush=True)
    return have


# ---------------------------------------------------------------- VRS
def key(name):
    s = unicodedata.normalize("NFKD", name or "").encode("ascii", "ignore").decode().lower()
    s = re.sub(r"\b(team|esports?|gaming|e-sports|clan|cs2?)\b", "", s)
    return re.sub(r"[^a-z0-9]", "", s) or re.sub(r"\s", "", (name or "").lower())


def git(*a):
    return subprocess.run(["git", "-C", str(VALVE), *a], check=True, capture_output=True,
                          encoding="utf-8").stdout


def standings(offline):
    """[(date, [{rank, points, name, roster}])], oldest first."""
    if not VALVE.exists():
        if offline:
            raise SystemExit("--offline but Valve's repository is not cloned")
        subprocess.run(["git", "clone", "-q", "--filter=blob:none", "--no-checkout", VALVE_URL,
                        str(VALVE)], check=True)
    elif not offline:
        git("fetch", "-q", "origin")
    ref = "origin/HEAD"
    out = []
    for p in git("ls-tree", "-r", "--name-only", ref, "live").split():
        m = re.search(r"standings_global_(\d{4})_(\d\d)_(\d\d)\.md$", p)
        if not m:
            continue
        date = dt.date(*map(int, m.groups()))
        if date < dt.date.today() - dt.timedelta(200):
            continue
        rows = []
        for line in git("show", f"{ref}:{p}").splitlines():
            c = [x.strip() for x in line.split("|")]
            if len(c) > 4 and c[1].isdigit():
                rows.append({"rank": int(c[1]), "points": int(c[2]), "name": c[3],
                             "roster": [x.strip() for x in c[4].split(",")]})
        out.append((date, rows))
    return sorted(out, key=lambda x: x[0])


def valve_matches(date):
    """{rank: [[date, opponent, won]]} from the detail pages of one Valve snapshot."""
    f = CACHE / f"valve_matches_{date}.json"
    if not f.exists():
        d = f"live/{date.year}/details/{date:%Y_%m_%d}"
        git("checkout", "-q", "origin/HEAD", "--", d)   # fetches the whole folder in one go
        out = {}
        for p in (VALVE / d).glob("*.md"):
            rows = []
            for line in p.read_text(encoding="utf-8").splitlines():
                c = [x.strip() for x in line.split("|")]
                if len(c) > 6 and re.fullmatch(r"\d{4}-\d\d-\d\d", c[3]) and c[5] in ("W", "L"):
                    rows.append([c[3], c[4], c[5] == "W"])
            out[int(p.name[:4])] = sorted(rows)
        f.write_text(json.dumps(out), encoding="utf-8")
    return {int(k): v for k, v in json.loads(f.read_text(encoding="utf-8")).items()}


def learn_renames(latest, vm, matches, ids, alias, start):
    """Opponents Valve lists under another name than bo3: both lists show one unexplained match of the
    same team on the same day with the same result. Accepted on 2+ such matches, twice the runner-up."""
    games = collections.defaultdict(list)
    for m in matches:
        if m["status"] == "finished" and m["winner"]:
            day = dt.date.fromisoformat(m["start"][:10])
            games[m["t1"]].append((day, m["winner"] == m["t1"], m["t2"], key(m["t2name"])))
            games[m["t2"]].append((day, m["winner"] == m["t2"], m["t1"], key(m["t1name"])))
    votes = collections.defaultdict(collections.Counter)
    for r in latest:
        pool, left = list(games.get(ids.get(r["rank"]), [])), []
        for day, opp, won in (x for x in vm.get(r["rank"], []) if x[0] >= str(start)):
            D, k = dt.date.fromisoformat(day), key(opp)
            hit = next((g for g in pool if g[1] == won and abs((g[0] - D).days) <= 1
                        and (g[3] == k or alias.get(k) == g[2])), None)
            if hit:
                pool.remove(hit)
            else:
                left.append((D, k, won))
        for D, k, won in left:
            c = {g[2] for g in pool if g[1] == won and g[0] == D}
            if len(c) == 1:
                votes[k][c.pop()] += 1
    out = {}
    for k, c in votes.items():
        best = c.most_common(2)
        if best[0][1] >= 2 and (len(best) == 1 or best[0][1] >= 2 * best[1][1]):
            out[k] = best[0][0]
    return out


def identify(latest, vm, matches, ranked, start, renames):
    """Valve roster -> bo3 team by match history (date +-1, opponent, result); by name alone only when
    the history says nothing. Returns ({rank: bo3 id}, {rank: how}, {name key: id})."""
    hist = collections.defaultdict(list)     # (day, won) -> [(team, opponent id, opponent key)]
    ids_by_name = collections.defaultdict(set)
    for m in matches:
        ids_by_name[key(m["t1name"])].add(m["t1"])
        ids_by_name[key(m["t2name"])].add(m["t2"])
        if m["status"] == "finished" and m["winner"]:
            day = dt.date.fromisoformat(m["start"][:10])
            hist[day, m["winner"] == m["t1"]].append((m["t1"], m["t2"], key(m["t2name"])))
            hist[day, m["winner"] == m["t2"]].append((m["t2"], m["t1"], key(m["t1name"])))
    for t in ranked:
        ids_by_name[key(t["name"])].add(t["id"])
    alias = dict(renames)
    ids, how = {}, {}
    for _ in range(3):      # each pass knows more opponents by id
        ids, how = {}, {}
        for r in latest:
            rows = [x for x in vm.get(r["rank"], []) if x[0] > str(start)]
            score = collections.Counter()
            for day, opp, won in rows:
                day, k, hits = dt.date.fromisoformat(day), key(opp), set()
                for off in (-1, 0, 1):
                    for tid, oid, okey in hist[day + dt.timedelta(off), won]:
                        if okey == k or alias.get(k) == oid:
                            hits.add(tid)
                score.update(sorted(hits))
            named = ids_by_name[key(r["name"])] | ({renames[key(r["name"])]} if key(r["name"]) in renames else set())
            best = score.most_common(2)
            clear = best and best[0][1] >= max(3, 0.4 * len(rows)) and (
                len(best) == 1 or best[0][1] >= 2 * best[1][1])
            if best and (best[0][0] in named or clear):
                ids[r["rank"]], how[r["rank"]] = best[0][0], f"matches {best[0][1]}/{len(rows)}"
            elif any(t in score for t in named):
                t = max(sorted(named), key=lambda t: score[t])
                ids[r["rank"]], how[r["rank"]] = t, f"name, matches {score[t]}/{len(rows)}"
            elif len(named) == 1:
                ids[r["rank"]], how[r["rank"]] = next(iter(named)), f"name only, matches 0/{len(rows)}"
        alias = dict(renames)
        for r in latest:
            if r["rank"] in ids:
                alias.setdefault(key(r["name"]), ids[r["rank"]])
    return ids, how, alias


def fetch_bo3_ranked(offline):
    f = CACHE / "bo3_teams.json"
    if not offline:
        rows, off = [], 0   # total.count is wrong for this query and unranked teams sort last
        while off < 2000:
            got = api("teams", sort="rank", **{"page[limit]": 100, "page[offset]": off,
                                               "filter[teams.discipline_id][eq]": 1,
                                               "filter[teams.rank][gt]": 0})["results"]
            rows += [{"id": t["id"], "name": t["name"], "slug": t["slug"], "rank": t["rank"]}
                     for t in got if t["rank"]]
            off += 100
            if not got or not got[-1]["rank"]:
                break
        f.write_text(json.dumps(rows), encoding="utf-8")
    return json.loads(f.read_text(encoding="utf-8"))


# ---------------------------------------------------------------- table
def pct(a, b):
    return round(100 * a / b, 1) if b else None


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--end", default=str(dt.date.today()))
    ap.add_argument("--start", help="default: three months before --end")
    ap.add_argument("--offline", action="store_true")
    a = ap.parse_args()
    end = dt.date.fromisoformat(a.end)
    if a.start:
        start = dt.date.fromisoformat(a.start)
    else:
        y, mo = (end.year, end.month - 3) if end.month > 3 else (end.year - 1, end.month + 9)
        start = dt.date(y, mo, min(end.day, 28) if mo == 2 else min(end.day, 30))
    (CACHE / "matches").mkdir(parents=True, exist_ok=True)

    vrs = standings(a.offline)
    dates = [d for d, _ in vrs]
    latest_date, latest = vrs[-1]
    print(f"VRS snapshots: {', '.join(map(str, dates))}; latest has {len(latest)} teams")

    # --- join Valve's rosters to bo3 teams
    ranked = fetch_bo3_ranked(a.offline)
    matches = fetch_matches(start, end, a.offline)
    vm = valve_matches(latest_date)
    renames = {}
    for _ in range(4):
        ids, how, alias = identify(latest, vm, matches, ranked, start, renames)
        new = {k: v for k, v in learn_renames(latest, vm, matches, ids, alias, start).items()
               if k not in renames}
        if not new:
            break
        renames.update(new)
    bo3_name = {m[x]: m[x + "name"] for m in matches for x in ("t1", "t2")}
    print("renamed on bo3.gg:", ", ".join(f"{k} = {bo3_name.get(v)}" for k, v in sorted(renames.items())))
    teams, used = [], {}
    for r in latest:
        tid = ids.get(r["rank"])
        second = tid is not None and tid in used      # Valve ranks two rosters of one club
        teams.append({**r, "id": None if second else tid, "club": tid, "second": second,
                      "how": how.get(r["rank"], "not found")})
        if tid is not None and not second:
            used[tid] = r["rank"]
    current = {t["id"]: t for t in teams if t["id"]}
    print(f"VRS rosters: {len(latest)}; on bo3.gg {len(current)}; second rosters of a club "
          f"{sum(t['second'] for t in teams)}; not found {sum(t['club'] is None for t in teams)}")

    # --- rank on a given day = newest Valve snapshot dated before that day
    snap_by_key = []
    for _, rows in vrs:
        d = collections.defaultdict(list)
        for r in rows:
            d[key(r["name"])].append(r)
        snap_by_key.append(d)

    def rank_at(tid, name, day):
        i = bisect.bisect_left(dates, day) - 1
        if i < 0:
            return None, None
        cur = current.get(tid)
        for nm in ([cur["name"]] if cur else []) + [name]:
            rows = snap_by_key[i].get(key(nm)) or []
            if len(rows) > 1 and cur:   # several rosters: the one sharing most players
                rows = sorted(rows, key=lambda r: (-len(set(r["roster"]) & set(cur["roster"])), r["rank"]))
            if rows:
                return rows[0]["rank"], str(dates[i])
        return None, str(dates[i])

    # --- maps played
    def is_map(g):
        return (g["status"] == "finished" and g["ws"] is not None and g["ls"] is not None
                and g["ws"] >= 13 and g["ws"] > g["ls"])

    finished = [m for m in matches if m["status"] == "finished"
                and (m["t1"] in current or m["t2"] in current)]
    ids = [g["id"] for m in finished for g in m["games"] if is_map(g)]
    print(f"finished matches with a VRS team: {len(finished)}; maps: {len(ids)}")
    detail = fetch_games(ids, a.offline)

    recs = collections.defaultdict(list)    # team id -> map rows
    results = collections.defaultdict(list)  # team id -> match rows
    stat = collections.Counter()
    for m in finished:
        day = dt.date.fromisoformat(m["start"][:10])
        names = {m["t1"]: m["t1name"], m["t2"]: m["t2name"]}
        info = {t: rank_at(t, names[t], day) for t in names}
        for tid, opp in ((m["t1"], m["t2"]), (m["t2"], m["t1"])):
            if tid not in current or m["winner"] is None:
                continue
            s, o = (m["s1"], m["s2"]) if tid == m["t1"] else (m["s2"], m["s1"])
            results[tid].append({
                "date": str(day), "opponent": names[opp], "opponent_id": opp,
                "result": "win" if m["winner"] == tid else "loss", "score": f"{s}-{o}", "bo": m["bo"],
                "event": m["event"], "own_vrs": info[tid][0], "opponent_vrs": info[opp][0],
                "vrs_snapshot": info[tid][1], "match_id": m["id"], "slug": m["slug"], "source": "bo3"})
        for g in m["games"]:
            if not is_map(g):
                continue
            stat["maps"] += 1
            # winner's team id: from the game, else from the clan name
            wid = g["wid"] if g["wid"] in names else None
            lid = g["lid"] if g["lid"] in names else None
            if wid is None and lid is not None:
                wid = m["t1"] if lid == m["t2"] else m["t2"]
            if wid is None:
                nk = {key(v): k for k, v in names.items()}
                wid = nk.get(key(g["wn"]))
                if wid is None and nk.get(key(g["ln"])) is not None:
                    wid = m["t1"] if nk[key(g["ln"])] == m["t2"] else m["t2"]
            if wid is None:
                stat["side unknown, skipped"] += 1
                continue
            lid = m["t1"] if wid == m["t2"] else m["t2"]
            d = detail.get(g["id"]) or {"halves": [], "pistols": []}
            halves = d["halves"]
            # the halves must add up to the final score, otherwise they are not used
            won = {wid: 0, lid: 0}
            per = []
            for h in halves:
                a_id = wid if h["wn"] == g["wn"] else lid
                b_id = lid if a_id == wid else wid
                won[a_id] += h["w"]
                won[b_id] += h["l"]
                per.append({a_id: (h["ws"], h["w"], h["l"]),
                            b_id: ("T" if h["ws"] == "CT" else "CT", h["l"], h["w"]), "ot": h["ot"]})
            ok = bool(per) and won[wid] == g["ws"] and won[lid] == g["ls"]
            stat["halves ok" if ok else ("halves missing" if not per else "halves do not add up")] += 1
            reg = [p for p in per if not p["ot"]][:2] if ok else []
            for tid, opp in ((wid, lid), (lid, wid)):
                if tid not in current:
                    continue
                side = {"CT": [0, 0], "T": [0, 0]}
                pist = {"CT": [0, 0], "T": [0, 0]}
                for p in per if ok else []:
                    sd, w, l = p[tid]
                    side[sd][0] += w
                    side[sd][1] += w + l
                if len(reg) == 2:
                    for p in d["pistols"]:
                        sd = reg[0 if p["r"] == 1 else 1][tid][0]
                        pist[sd][1] += 1
                        pist[sd][0] += p["ws"] == sd
                us, them = (g["ws"], g["ls"]) if tid == wid else (g["ls"], g["ws"])
                recs[tid].append({
                    "date": str(day), "map": (g["map"] or "?").replace("de_", "").capitalize(),
                    "opponent": names[opp], "opponent_id": opp, "event": m["event"],
                    "result": "win" if tid == wid else "loss", "score": f"{us}-{them}",
                    "first_half": f"{reg[0][tid][1]}-{reg[0][tid][2]}" if len(reg) == 2 else None,
                    "second_half": f"{reg[1][tid][1]}-{reg[1][tid][2]}" if len(reg) == 2 else None,
                    "first_half_side": reg[0][tid][0] if len(reg) == 2 else None,
                    "overtime": us + them > 24, "own_vrs": info[tid][0],
                    "opponent_vrs": info[opp][0], "vrs_snapshot": info[tid][1],
                    "match_id": m["id"], "game_id": g["id"], "_side": side, "_pist": pist,
                    "_r": (us, us + them)})

    # --- results Valve counts but bo3.gg does not have: add them (win/loss only);
    #     a club's second roster takes over the matches Valve lists under it
    valve_only, moved = collections.Counter(), collections.defaultdict(set)
    final, guessed = {}, 0
    for t in teams:
        pool = results.get(t["club"], [])
        mine = [] if t["second"] else list(pool)
        taken, left = set(), []
        rows = [(dt.date.fromisoformat(x[0]), x[1], x[2]) for x in vm.get(t["rank"], []) if x[0] >= str(start)]
        for sure in (True, False):
            for D, opp, won in rows if sure else left[:]:
                k = key(opp)
                cand = [i for i, r in enumerate(pool) if i not in taken
                        and (r["result"] == "win") == won
                        and abs((dt.date.fromisoformat(r["date"]) - D).days) <= 1
                        and (not sure or key(r["opponent"]) == k or alias.get(k) == r["opponent_id"])]
                if not cand:
                    if sure:
                        left.append((D, opp, won))
                    continue
                i = min(cand, key=lambda i: abs((dt.date.fromisoformat(pool[i]["date"]) - D).days))
                taken.add(i)
                if not sure:
                    # the same match under an unknown opponent name: never count it twice
                    left.remove((D, opp, won))
                    guessed += 1
                if t["second"]:
                    mine.append(pool[i])
                    moved[t["club"]].add(pool[i]["match_id"])
        for D, opp, won in left:
            day, k = str(D), key(opp)
            valve_only[t["rank"]] += 1
            own, snap = rank_at(None, t["name"], D)
            mine.append({"date": day, "opponent": opp, "opponent_id": alias.get(k),
                         "result": "win" if won else "loss", "score": None, "bo": None, "event": None,
                         "own_vrs": own, "opponent_vrs": rank_at(alias.get(k), opp, D)[0],
                         "vrs_snapshot": snap, "match_id": None, "slug": None, "source": "valve"})
        final[t["rank"]] = mine
    for t in teams:      # matches that went to the second roster leave the first
        if t["id"] in moved:
            final[t["rank"]] = [r for r in final[t["rank"]] if r["match_id"] not in moved[t["id"]]]

    # --- upcoming
    upcoming = collections.defaultdict(list)
    if not a.offline:
        rows = [slim_match(m) for m in pages("matches", **{
            "sort": "start_date", "with": "teams,tournament", "filter[matches.discipline_id][eq]": 1,
            "filter[matches.status][in]": "upcoming"})]
        (CACHE / "upcoming.json").write_text(json.dumps(rows), encoding="utf-8")
    for m in json.loads((CACHE / "upcoming.json").read_text(encoding="utf-8")):
        for tid, on in ((m["t1"], m["t2name"]), (m["t2"], m["t1name"])):
            if tid in current:
                upcoming[tid].append({"start": m["start"], "opponent": on, "event": m["event"], "bo": m["bo"]})

    def sums(rs):
        side = {s: [sum(r["_side"][s][i] for r in rs) for i in (0, 1)] for s in ("CT", "T")}
        pist = {s: [sum(r["_pist"][s][i] for r in rs) for i in (0, 1)] for s in ("CT", "T")}
        return {"maps": len(rs), "wins": sum(r["result"] == "win" for r in rs),
                "win_pct": pct(sum(r["result"] == "win" for r in rs), len(rs)),
                "round_win_pct": pct(sum(r["_r"][0] for r in rs), sum(r["_r"][1] for r in rs)),
                "ct_round_win_pct": pct(*side["CT"]), "t_round_win_pct": pct(*side["T"]),
                "ct_pistol_win_pct": pct(*pist["CT"]), "t_pistol_win_pct": pct(*pist["T"]),
                "maps_with_halves": sum(r["first_half"] is not None for r in rs)}

    # --- vetoes (all of the current map pool, so further back than the results window)
    all_v = veto.fetch(pages, CACHE, end, a.offline)
    good = [v for v in all_v if veto.valid(v)]
    has_veto = {v["id"] for v in all_v}
    by_team = collections.defaultdict(list)
    for v in good:
        by_team[v["t1"]].append(v)
        by_team[v["t2"]].append(v)
    no_veto = collections.defaultdict(list)     # Bo3s of the window known only by the maps played
    for m in finished:
        if m["bo"] == 3 and m["id"] not in has_veto:
            mp = [(g["map"] or "").replace("de_", "").capitalize()
                  for g in sorted(m["games"], key=lambda g: g["n"]) if is_map(g)]
            if len(mp) in (2, 3):
                for tid in (m["t1"], m["t2"]):
                    no_veto[tid].append((m["id"], m["start"][:10], mp))
    # vetoes nobody recorded: picks and first bans recovered from the maps and starting sides
    by_id = {m["id"]: m for m in matches}
    targets = {i: (by_id[i], mp) for rows in no_veto.values() for i, _, mp in rows
               if set(mp) <= set(veto.POOL) and len(set(mp)) == len(mp)}
    rec_v = recover.recover(good, list(targets.values()), by_id, detail)
    rec_by_id = {x[0]["id"]: x for x in rec_v}
    for v in good:
        m = by_id.get(v["id"])
        if m and v["bo"] == 3 and len([g for g in m["games"] if is_map(g)]) == 3:
            v["third"] = v["steps"][6][2]
    print(f"Bo3s without a recorded veto {len({i for r in no_veto.values() for i, _, _ in r})}, recovered "
          f"{len(rec_v)} (starting sides known {sum(x[2] for x in rec_v)})")
    print(f"vetoes since {veto.POOL_START}: {len(all_v)}, complete and consistent {len(good)}, "
          f"last {max((v['date'] for v in good), default=None)}")

    def veto_of(t, own):
        c = t["club"]
        mine = [v for v in by_team.get(c, [])
                if (v["id"] in own if t["second"] else v["id"] not in moved.get(c, ()))]
        gone = [(i, d, mp) for i, d, mp in no_veto.get(c, []) if i in own]
        rec = [rec_by_id[i] for i, _, _ in gone if i in rec_by_id]
        doc = veto.profile(c, mine, [(d, mp) for _, d, mp in gone])
        doc["last_3_months"] = veto.period(c, [v for v in mine if v["date"] >= str(start)], rec)
        doc["since_2026-09-27"] = veto.period(c, [v for v in mine if v["date"] >= "2026-09-27"],
                                              [x for x in rec if x[0]["start"][:10] >= "2026-09-27"])
        return doc

    table = []
    for t in teams:
        tid = t["id"]
        own = {r["match_id"] for r in final[t["rank"]]}
        rs = sorted((r for r in recs.get(t["club"], []) if r["match_id"] in own), key=lambda r: (r["date"], r["game_id"]), reverse=True)
        maps = []
        for name in {r["map"] for r in rs}:
            mr = [r for r in rs if r["map"] == name]
            maps.append({"map": name, **sums(mr),
                         "matches": [{k: v for k, v in r.items() if k[0] != "_"} for r in mr]})
        maps.sort(key=lambda x: (-(x["win_pct"] or 0), -x["maps"], x["map"]))
        res = sorted(final[t["rank"]], key=lambda r: r["date"], reverse=True)
        have_maps = {r["match_id"] for r in rs}
        beaten = [r["opponent_vrs"] for r in res if r["result"] == "win" and r["opponent_vrs"]]
        table.append({"vrs_rank": t["rank"], "vrs_points": t["points"], "name": t["name"],
                      "roster": t["roster"], "bo3_id": t["club"], "second_roster_of_club": t["second"],
                      "identified_by": t["how"],
                      "matches_without_maps": sum(r["match_id"] not in have_maps for r in res),
                      "matches_played": len(res), "matches_won": sum(r["result"] == "win" for r in res),
                      "best_rank_beaten": min(beaten, default=None),
                      "median_rank_beaten": sorted(beaten)[len(beaten) // 2] if beaten else None,
                      "totals": sums(rs),
                      "veto": veto_of(t, own),
                      "upcoming": sorted(upcoming.get(tid, []), key=lambda u: u["start"]),
                      "results": res, "maps": maps})
    doc = {"generated": dt.datetime.now().isoformat(timespec="seconds"),
           "window": [str(start), str(end)], "vrs_snapshots": [str(d) for d in dates],
           "current_vrs_date": str(latest_date), "sources": [VALVE_URL, API],
           "notes": ["own_vrs / opponent_vrs = Valve's newest official standings dated before the match "
                     "(Valve publishes monthly); null = not ranked in it",
                     "halves are written from the team's own point of view",
                     "side and pistol percentages use only maps whose halves add up to the score; "
                     "overtime rounds count towards the sides",
                     "veto.last_3_months / since_2026-09-27: recorded vetoes plus recovered ones. Recovered = "
                     "picks from the starting sides (right in about 99% of hidden recorded vetoes), first bans "
                     "from habits (about 76%, top-100 games 84%) counted with their probability; third maps "
                     "only when played; second bans are not recovered (47%)",
                     "veto: exact picks and bans cover the current map pool up to bo3.gg's last recorded veto "
                     "(see veto.to); *_pct = share of the turns on which the map was still available; the "
                     "recent_* fields count the Bo3s of the window without veto data from the maps played (maps 1 and 2 were picked by "
                     "either team, map 3 is the leftover), recent_never_played needs 8+ such Bo3s",
                     "results with source 'valve' come from Valve's match list (win/loss only, no maps)"],
           "teams": table}
    (OUT / "teams.json").write_text(json.dumps(doc, indent=1, ensure_ascii=False), encoding="utf-8")
    cols = ["team", "team_vrs_now", "date", "map", "opponent", "result", "score", "first_half", "second_half",
            "first_half_side", "overtime", "own_vrs", "opponent_vrs", "vrs_snapshot", "event", "match_id", "game_id"]
    with (OUT / "results.csv").open("w", newline="", encoding="utf-8-sig") as fh:
        w = csv.DictWriter(fh, cols, extrasaction="ignore")
        w.writeheader()
        for t in table:
            for mp in t["maps"]:
                for r in mp["matches"]:
                    w.writerow({"team": t["name"], "team_vrs_now": t["vrs_rank"], **r})
    veto.write_csv(OUT, table, all_v, rec_v)
    print(f"window {start} .. {end}")
    print("map coverage:", dict(stat))
    print(f"teams in table {len(table)}, with at least one map {sum(bool(t['maps']) for t in table)}")
    print(f"results: {sum(len(t['results']) for t in table)} "
          f"(of which only in Valve's list {sum(valve_only.values())}; "
          f"{guessed} Valve rows paired by day and result alone); "
          f"map rows {sum(t['totals']['maps'] for t in table)}; "
          f"teams without any result {sum(not t['results'] for t in table)}")
    for t in teams:
        if t["how"] == "not found":
            print(f"  not on bo3.gg: #{t['rank']} {t['name']}")


if __name__ == "__main__":
    main()
