"""Veto profiles for build.py: exact picks and bans from bo3.gg plus what played maps alone show.

bo3.gg stopped filling vetoes after 2026-09-26; days without any are asked again on every online run,
so the profiles pick the feed up by themselves if it returns. Choice types: 1 pick, 2 ban, 3 left over.
"""
import collections
import csv
import datetime as dt
import json

POOL = ["Ancient", "Anubis", "Cache", "Dust2", "Inferno", "Mirage", "Nuke"]   # since late June 2026
POOL_START = dt.date(2026, 6, 20)
KIND = {1: "pick", 2: "ban", 3: "left over"}
PATTERN = {1: "2222223", 3: "2211223", 5: "2211113"}
MIN_N = 5           # fewer Bo3 vetoes than this: no "usual" verdicts
PERMA = 70.0        # first ban in at least this share of the vetoes = permanent ban


def fetch(api_pages, cache, end, offline):
    """[{id, date, bo, t1, t2, names, event, steps: [[team id or None, kind, map]]}] for the current pool."""
    folder = cache / "vetoes"
    folder.mkdir(parents=True, exist_ok=True)
    out, day, asked = {}, POOL_START, 0
    while day <= end:
        f = folder / f"{day}.json"
        rows = json.loads(f.read_text(encoding="utf-8")) if f.exists() else None
        if rows is None and offline:
            raise SystemExit(f"--offline but vetoes {f.name} is not cached")
        if not offline and not rows:
            asked += 1
            rows = []
            for m in api_pages("matches", **{
                    "sort": "start_date", "with": "match_maps,teams,tournament",
                    "filter[matches.discipline_id][eq]": 1, "filter[matches.status][eq]": "finished",
                    "filter[matches.start_date][gt]": f"{day - dt.timedelta(1)}T23:59:59Z",
                    "filter[matches.start_date][lt]": f"{day + dt.timedelta(1)}T00:00:00Z"}):
                v = sorted(m.get("match_maps") or [], key=lambda x: x["order"])
                if not v or any(not x["maps"] for x in v):
                    continue
                rows.append({"id": m["id"], "date": str(day), "bo": m["bo_type"],
                             "t1": m["team1_id"], "t2": m["team2_id"],
                             "names": [(m.get("team1") or {}).get("name"), (m.get("team2") or {}).get("name")],
                             "event": (m.get("tournament") or {}).get("name"),
                             "steps": [[x["team_id"], x["choice_type"], x["maps"]["name"]] for x in v]})
            f.write_text(json.dumps(rows), encoding="utf-8")
        out.update((r["id"], r) for r in rows)
        day += dt.timedelta(1)
    if asked:
        print(f"  asked {asked} days for vetoes", flush=True)
    return list(out.values())


def valid(v):
    """A full seven-map veto of the current pool in the standard order, by the two teams."""
    if sorted(s[2] for s in v["steps"]) != POOL:
        return False
    if "".join(str(s[1]) for s in v["steps"]) != PATTERN.get(v["bo"]):
        return False
    who = [s[0] for s in v["steps"][:-1]]
    if any(w not in (v["t1"], v["t2"]) for w in who):
        return False
    if v["bo"] == 3:    # A bans, B bans, A picks, B picks, then one ban each
        return who[0] != who[1] and who[2] != who[3] and who[4] != who[5]
    return True


def pct(a, b):
    return round(100 * a / b, 1) if b else None


def profile(tid, vetoes, recent):
    """vetoes: the team's valid vetoes. recent: [(date, [maps in order])] Bo3s without veto data."""
    b3 = [v for v in vetoes if v["bo"] == 3]
    b1 = [v for v in vetoes if v["bo"] == 1]
    C = {m: collections.Counter() for m in POOL}
    for v in b3:
        gone, turn = set(), 0
        for who, kind, mp in v["steps"]:
            if who == tid:
                slot = ("first_ban", "pick", "second_ban")[turn]
                turn += 1
                for m in POOL:
                    C[m][slot + "_chance"] += m not in gone
                C[mp][slot] += 1
            elif who is not None:
                C[mp][{1: "opp_pick", 2: "opp_ban"}[kind]] += 1
            else:
                C[mp]["left_over"] += 1
            gone.add(mp)
    for v in b1:
        first = True
        for who, kind, mp in v["steps"]:
            if who == tid:
                C[mp]["bo1_ban"] += 1
                C[mp]["bo1_first_ban"] += first
                first = False
            elif kind == 3:
                C[mp]["bo1_left_over"] += 1
    for _, maps in recent:
        for i, mp in enumerate(maps[:3]):
            if mp in C:
                C[mp]["r_decider" if i == 2 else "r_pick_any"] += 1
    n, n1, nr = len(b3), len(b1), len(recent)
    rows = []
    for m in POOL:
        c = C[m]
        rows.append({
            "map": m,
            "first_ban": c["first_ban"], "first_ban_pct": pct(c["first_ban"], c["first_ban_chance"]),
            "pick": c["pick"], "pick_pct": pct(c["pick"], c["pick_chance"]),
            "second_ban": c["second_ban"], "second_ban_pct": pct(c["second_ban"], c["second_ban_chance"]),
            "left_over_third": c["left_over"], "left_over_third_pct": pct(c["left_over"], n),
            "opponent_pick": c["opp_pick"], "opponent_ban": c["opp_ban"],
            "bo1_ban": c["bo1_ban"], "bo1_first_ban": c["bo1_first_ban"],
            "bo1_left_over": c["bo1_left_over"],
            "recent_played_as_map_1_or_2": c["r_pick_any"], "recent_played_as_third": c["r_decider"]})

    def top(field, k):
        got = sorted((r for r in rows if r[field]), key=lambda r: (-r[field], r["map"]))
        return [f"{r['map']} {r[field]}/{n}" for r in got[:k]]

    usual = {}
    if n >= MIN_N:
        perma = [r["map"] for r in rows if (r["first_ban_pct"] or 0) >= PERMA]
        usual = {"permanent_ban": perma[0] if perma else None, "first_ban": top("first_ban", 2),
                 "pick": top("pick", 3), "second_ban": top("second_ban", 2),
                 "third_map": top("left_over_third", 2)}
    played = {m: C[m]["r_pick_any"] + C[m]["r_decider"] for m in POOL}
    if usual.get("permanent_ban"):      # 0 = still never played; 3+ = the ban has probably changed
        usual["permanent_ban_played_without_veto_data"] = played[usual["permanent_ban"]]
    return {"bo3_vetoes": n, "bo1_vetoes": n1, "bo5_vetoes": len(vetoes) - n - n1,
            "from": min((v["date"] for v in vetoes), default=None),
            "to": max((v["date"] for v in vetoes), default=None),
            "bans_first_pct": pct(sum(v["steps"][0][0] == tid for v in b3), n),
            "usual": usual,
            "recent_bo3_without_veto_data": nr,
            "recent_never_played": [m for m in POOL if not played[m]] if nr >= 8 else None,
            "maps": rows}


def period(tid, recorded, recovered):
    """One stretch of time from recorded vetoes plus recovered ones ([(match, steps, sides known)]).
    First bans of recovered vetoes are expected values: each counts with its probability."""
    C = {m: collections.Counter() for m in POOL}
    rec = [v for v in recorded if v["bo"] == 3]
    n, nr, first_q = len(rec) + len(recovered), len(recovered), 0.0
    for v in rec:
        turn = 0
        for who, kind, mp in v["steps"]:
            if who == tid:
                C[mp][("first_ban", "pick", "second_ban")[turn]] += 1
                turn += 1
            elif kind == 1:
                C[mp]["opponent_pick"] += 1
    for m, steps, sides, prob in recovered:
        for (slot, team, mp), q in prob.items():
            if team == tid and slot == "first":
                C[mp]["first_ban"] += q
            elif slot == "pick":
                C[mp]["pick" if team == tid else "opponent_pick"] += q
        first_q += max(q for (slot, team, mp), q in prob.items() if slot == "first" and team == tid)
    third = 0
    for who, _, mp in [(0, 0, v["third"]) for v in rec if v.get("third")] + [
            (0, 0, steps[6][2]) for _, steps, _, _ in recovered if steps[6][3] == 1.0]:
        C[mp]["third_map_played"] += 1
        third += 1
    rows = [{"map": m, **{k: round(C[m][k], 1) for k in ("first_ban", "pick", "opponent_pick")},
             "first_ban_pct": pct(C[m]["first_ban"], n), "pick_pct": pct(C[m]["pick"], n),
             "third_map_played": C[m]["third_map_played"], "third_map_pct": pct(C[m]["third_map_played"], third)}
            for m in POOL]

    def top(field, k):
        got = sorted((r for r in rows if r[field] >= 0.5), key=lambda r: (-r[field], r["map"]))
        return [f"{r['map']} {r[field]:g}" for r in got[:k]]

    usual = {}
    if n >= MIN_N:
        perma = [r["map"] for r in rows if (r["first_ban_pct"] or 0) >= PERMA]
        usual = {"permanent_ban": perma[0] if perma else None, "first_ban": top("first_ban", 2),
                 "pick": top("pick", 3), "third_map": top("third_map_played", 2)}
    return {"bo3": n, "recorded": len(rec), "recovered": nr,
            "recovered_with_starting_sides": sum(x[2] for x in recovered),
            "third_maps_played": third,
            "first_ban_confidence": pct(first_q, nr), "usual": usual, "maps": rows}


def write_csv(out, table, vetoes, recovered):
    cols = ["team", "team_vrs_now", "bo3_vetoes", "veto_from", "veto_to"] + list(table[0]["veto"]["maps"][0])
    with (out / "veto_profiles.csv").open("w", newline="", encoding="utf-8-sig") as fh:
        w = csv.DictWriter(fh, cols)
        w.writeheader()
        for t in table:
            v = t["veto"]
            if v["bo3_vetoes"] + v["bo1_vetoes"] + v["recent_bo3_without_veto_data"] == 0:
                continue
            for r in v["maps"]:
                w.writerow({"team": t["name"], "team_vrs_now": t["vrs_rank"], "bo3_vetoes": v["bo3_vetoes"],
                            "veto_from": v["from"], "veto_to": v["to"], **r})
    with (out / "veto_profiles_recent.csv").open("w", newline="", encoding="utf-8-sig") as fh:
        w = csv.writer(fh)
        fields = list(table[0]["veto"]["last_3_months"]["maps"][0])
        w.writerow(["team", "team_vrs_now", "period", "bo3", "recorded", "recovered", "third_maps_played",
                    "first_ban_confidence"] + fields)
        for t in table:
            for per in ("last_3_months", "since_2026-09-27"):
                p = t["veto"][per]
                if p["bo3"]:
                    for r in p["maps"]:
                        w.writerow([t["name"], t["vrs_rank"], per, p["bo3"], p["recorded"], p["recovered"],
                                    p["third_maps_played"], p["first_ban_confidence"]] + [r[f] for f in fields])
    with (out / "vetoes_recovered.csv").open("w", newline="", encoding="utf-8-sig") as fh:
        w = csv.writer(fh)
        w.writerow(["date", "match_id", "event", "team1", "team2", "team", "action", "map", "probability",
                    "starting_sides_known"])
        for m, steps, sides, _ in sorted(recovered, key=lambda x: (x[0]["start"], x[0]["id"])):
            nm = {m["t1"]: m["t1name"], m["t2"]: m["t2name"]}
            for i, (who, kind, mp, q) in enumerate(steps):
                act = {0: "first ban", 1: "first ban", 2: "pick", 3: "pick"}.get(i)
                if i == 6 and q == 1.0:
                    act = "third map played"
                if act:     # second bans and unplayed third maps are not reliable enough to list
                    w.writerow([m["start"][:10], m["id"], m["event"], m["t1name"], m["t2name"],
                                nm.get(who, ""), act, mp, round(q, 3), sides])
    with (out / "vetoes.csv").open("w", newline="", encoding="utf-8-sig") as fh:
        w = csv.writer(fh)
        w.writerow(["date", "match_id", "event", "bo", "team1", "team2", "step", "team", "action", "map"])
        for v in sorted(vetoes, key=lambda v: (v["date"], v["id"])):
            nm = {v["t1"]: v["names"][0], v["t2"]: v["names"][1]}
            for i, (who, kind, mp) in enumerate(v["steps"], 1):
                w.writerow([v["date"], v["id"], v["event"], v["bo"], *v["names"], i, nm.get(who, ""),
                            KIND.get(kind, kind), mp])
