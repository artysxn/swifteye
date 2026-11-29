"""Vetoes bo3.gg did not record, recovered from what was played.

Picks: the opponent of the picker chooses the starting side and nearly always takes CT, so the team that
starts T on map 1 or 2 is the picker (plus each team's pick habits). Both maps are solved together.
Bans: the four or five maps not played are spread over the ban turns by each team's habits, which are
learned from recorded vetoes and re-learned from the recovered matches themselves (EM). Every step carries
its own probability. `python recover.py` hides September's recorded vetoes and scores itself on them.
"""
import collections
import itertools
import math

from veto import POOL

PRIOR = 2.0      # weight of the all-teams habits inside one team's habits
OLD = 0.5        # weight of a recorded veto next to a recovered, more recent one
ROUNDS = 4


class Habits:
    def __init__(self):
        self.c = {s: collections.defaultdict(collections.Counter) for s in ("first", "pick", "second")}
        self.side = collections.defaultdict(lambda: [0.0, 0.0])     # map -> [picker started CT, all]

    def add(self, v, w=1.0):
        turn = collections.Counter()
        for who, kind, mp in v["steps"]:
            if who is not None:
                self.c[("first", "pick", "second")[turn[who]]][who][mp] += w
                turn[who] += 1

    def freeze(self):
        self.g = {}
        for s, d in self.c.items():
            tot = collections.Counter()
            for x in d.values():
                tot.update(x)
            n = sum(tot.values()) or 1
            self.g[s] = {m: (tot[m] + 1) / (n + len(POOL)) for m in POOL}
        self.n = {s: {t: sum(x.values()) for t, x in d.items()} for s, d in self.c.items()}

    def p(self, slot, team, mp):
        return (self.c[slot][team][mp] + PRIOR * self.g[slot][mp]) / (self.n[slot].get(team, 0) + PRIOR)

    def ct(self, mp):
        a, b = self.side[mp]
        return (a + 1) / (b + 10)


def starts(m, i, detail):
    """{team id: side it started map i on}, {} when unknown."""
    g = sorted(m["games"], key=lambda g: g["n"])
    if len(g) <= i:
        return {}
    g = g[i]
    d = detail.get(g["id"])
    if not d or not d["halves"] or g["wid"] not in (m["t1"], m["t2"]):
        return {}
    h = d["halves"][0]
    other = {m["t1"]: m["t2"], m["t2"]: m["t1"]}
    a = g["wid"] if h["wn"] == g["wn"] else other[g["wid"]]
    return {a: h["ws"], other[a]: "T" if h["ws"] == "CT" else "CT"}


def learn_sides(h, vetoes, matches, detail):
    for v in vetoes:
        m = matches.get(v["id"])
        if m is None or v["bo"] != 3:
            continue
        for i in (0, 1):
            who, _, mp = v["steps"][2 + i]
            s = starts(m, i, detail).get(who)
            if s:
                h.side[mp][1] += 1
                h.side[mp][0] += s == "CT"


def solve(h, m, maps, detail, cannot=frozenset()):
    """maps: the 2 or 3 maps in played order. -> (steps with probability, all weighted steps)."""
    t1, t2 = m["t1"], m["t2"]
    sides = [starts(m, i, detail) for i in (0, 1)]
    rest = [x for x in POOL if x not in maps]
    left_known = maps[2] if len(maps) == 3 else None
    sol = []
    for a, b in ((t1, t2), (t2, t1)):       # a picks map 1 and therefore bans first
        l = math.log(h.p("pick", a, maps[0])) + math.log(h.p("pick", b, maps[1]))
        for i, who in enumerate((a, b)):
            s = sides[i].get(who)
            if s:
                l += math.log(h.ct(maps[i]) if s == "CT" else 1 - h.ct(maps[i]))
        for x in itertools.permutations(rest, 4):
            q = (math.log(h.p("first", a, x[0])) + math.log(h.p("first", b, x[1]))
                 + math.log(h.p("second", a, x[2])) + math.log(h.p("second", b, x[3])))
            left = left_known or next(r for r in rest if r not in x)
            sol.append((l + q, a, b, x, left))
    top = max(s[0] for s in sol)
    w = [math.exp(s[0] - top) for s in sol]
    tot = sum(w)
    w = [x / tot for x in w]
    prob = collections.Counter()            # (slot, team, map) -> probability
    pa = collections.Counter()
    for q, (_, a, b, x, left) in zip(w, sol):
        pa[a] += q
        prob["pick", a, maps[0]] += q
        prob["pick", b, maps[1]] += q
        prob["first", a, x[0]] += q
        prob["first", b, x[1]] += q
        prob["second", a, x[2]] += q
        prob["second", b, x[3]] += q
        prob["left", None, left] += q
    i = max(range(len(sol)), key=lambda k: w[k])
    _, a, b, x, left = sol[i]
    steps = [[a, 2, x[0], prob["first", a, x[0]]], [b, 2, x[1], prob["first", b, x[1]]],
             [a, 1, maps[0], prob["pick", a, maps[0]]], [b, 1, maps[1], prob["pick", b, maps[1]]],
             [a, 2, x[2], prob["second", a, x[2]]], [b, 2, x[3], prob["second", b, x[3]]],
             [None, 3, left, 1.0 if left_known else prob["left", None, left]]]
    return steps, prob, bool(sides[0] or sides[1])


def recover(known, targets, matches, detail):
    """known: recorded valid Bo3 vetoes; targets: [(match, [maps])]. -> [(match, steps, sides known, probabilities)]."""
    base = [v for v in known if v["bo"] == 3]
    expected = None
    for _ in range(ROUNDS):
        h = Habits()
        learn_sides(h, base, matches, detail)
        for v in base:
            h.add(v, OLD if expected is not None else 1.0)
        for prob in expected or []:
            for (slot, team, mp), q in prob.items():
                if team is not None:
                    h.c[slot][team][mp] += q
        h.freeze()
        got = [(m, *solve(h, m, maps, detail)) for m, maps in targets]
        expected = [x[2] for x in got]
    return [(m, steps, sides, prob) for m, steps, prob, sides in got]


def score(known, cut, matches, detail, teams=None):
    train = [v for v in known if v["bo"] == 3 and v["date"] < cut]
    test = [v for v in known if v["bo"] == 3 and v["date"] >= cut and v["id"] in matches]
    targets, truth = [], {}
    for v in test:
        m = matches[v["id"]]
        n = len([g for g in m["games"] if g["status"] == "finished" and (g["ws"] or 0) >= 13])
        if n not in (2, 3):
            continue
        targets.append((m, [v["steps"][2][2], v["steps"][3][2]] + ([v["steps"][6][2]] if n == 3 else [])))
        truth[m["id"]] = v
    res = collections.defaultdict(lambda: [0, 0, 0.0])
    cal = collections.defaultdict(lambda: [0, 0.0, 0])
    for m, steps, sides, _ in recover(train, targets, matches, detail):
        if teams and not {m["t1"], m["t2"]} <= teams:
            continue
        v = truth[m["id"]]
        true = {}
        turn = collections.Counter()
        for who, kind, mp in v["steps"]:
            if who is not None:
                true[who, ("first ban", "pick", "second ban")[turn[who]]] = mp
                turn[who] += 1
        left = v["steps"][6][2]
        turn = collections.Counter()
        for who, kind, mp, q in steps:
            if who is None:
                if len(m["games"]) >= 2 and q < 1.0:
                    slot, ok = "third map after a 2-0", mp == left
                else:
                    continue
            else:
                slot = ("first ban", "pick", "second ban")[turn[who]]
                turn[who] += 1
                ok = true[who, slot] == mp
            if slot == "pick" and not sides:
                slot = "pick, sides unknown"
            r = res[slot]
            r[0] += 1
            r[1] += ok
            r[2] += q
            b = cal[slot, min(int(q * 10), 9)]
            b[0] += 1
            b[1] += q
            b[2] += ok
    for k, (n, ok, q) in sorted(res.items()):
        print(f"  {k:24s} n {n:5d}  correct {100 * ok / n:5.1f}%  said {100 * q / n:5.1f}%")
    for slot in ("first ban", "second ban", "third map after a 2-0"):
        print("   ", slot, " ".join(f"{100 * b[1] / b[0]:.0f}->{100 * b[2] / b[0]:.0f}%({b[0]})"
                                    for (s, _), b in sorted(cal.items()) if s == slot))


if __name__ == "__main__":
    import glob
    import json
    import pathlib
    import veto
    C = pathlib.Path(__file__).resolve().parent / "out" / "cache"
    known = [v for f in glob.glob(str(C / "vetoes" / "*.json")) for v in json.load(open(f, encoding="utf-8"))]
    known = [v for v in known if veto.valid(v)]
    detail = {g["id"]: g for g in map(json.loads, open(C / "games.jsonl", encoding="utf-8"))}
    matches = {m["id"]: m for f in glob.glob(str(C / "matches" / "*.json"))
               for m in json.load(open(f, encoding="utf-8"))}
    tab = json.load(open(C.parent / "teams.json", encoding="utf-8"))["teams"]
    b3 = [v for v in known if v["bo"] == 3]
    print("map 1 picker also banned first:", sum(v["steps"][0][0] == v["steps"][2][0] for v in b3), "of", len(b3),
          "| same order in the second bans:", sum(v["steps"][4][0] == v["steps"][0][0] for v in b3))
    for cut in ("2026-09-07", "2026-09-14"):
        print(f"hidden from {cut}, all teams")
        score(known, cut, matches, detail)
    print("hidden from 2026-09-07, both teams in the top 100")
    score(known, "2026-09-07", matches, detail, {t["bo3_id"] for t in tab[:100]})
    print("gap like now: nothing recorded after 2026-08-01, hidden from 2026-09-07")
    score([v for v in known if v["date"] < "2026-08-01" or v["date"] >= "2026-09-07"], "2026-09-07",
          matches, detail)
