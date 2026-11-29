# CS2 team table

Every team on Valve's global ranking (376 rosters, list of 2026-11-02): results of the last three months,
map by map, with the ranks of both teams at the time, halves, side and pistol rates, and veto habits.

    python build.py            # fetch what is missing, rebuild the table (first run ~10 minutes)
    python build.py --offline  # rebuild from the committed cache (needs out/valve, cloned by the first online run)
    python recover.py          # hide September's recorded vetoes and score the veto recovery on them

Python 3.11+, git, no packages. Window: `--end YYYY-MM-DD` (default today), `--start` (default three months
earlier). Only open sources are used: Valve's GitHub repository and api.bo3.gg. HLTV is not used, it answers
plain clients with a Cloudflare challenge. dust2.us is not used either, its terms forbid scraping.

## Files in `out/`

| File | What |
|---|---|
| `teams.json` | everything, one entry per roster (`notes` at the top explain the fields) |
| `results.csv` | one row per team per map played |
| `veto_profiles.csv` | one row per team per map, recorded vetoes since the map pool changed (late June) to 26 September |
| `veto_profiles_recent.csv` | the same for the last three months and for everything since 27 September, recovered vetoes included |
| `vetoes.csv` | every recorded veto step |
| `vetoes_recovered.csv` | picks, first bans and played third maps of matches without a recorded veto, with probabilities |
| `cache/` | fetched data (matches per day, halves and pistols per map, vetoes per day) |

## How far to trust it (window 2026-08-29 .. 2026-11-29)

- Checked by hand: MOUZ on Mirage equals HLTV's numbers (win 85.7, CT 66.7, T 48.9, pistols 52.4 / 33.3).
- Ranks at match time come from Valve's newest monthly list before the match, not from a daily list.
- 950 of 7,852 results come only from Valve's list: win or loss, no maps. 52 rosters have no result (all outside
  the top 100). About 17% of map rows have no halves.
- Rosters are tied to bo3.gg teams by match history; 85 low-ranked ones by name only. LFO 10, Lilmix and
  BORRACHEIROS are not found. Two rosters of one club are separated only as far as Valve's lists allow.
- bo3.gg recorded no vetoes after 26 September. Later ones are recovered (`recover.py`): the picker's opponent
  nearly always starts CT, which gives the picks. Hidden September vetoes: picks 98-99% right with the sides
  known, 90-93% without; first bans 76% (84% when both teams are top 100), their probabilities are honest;
  second bans 47%, so they are left out; the third map is exact when it was played, unknown after a 2-0.
  With no recorded veto for five weeks before, as in the real gap, first bans fall to 61%.
- `bo3.gg` ignores `gte`/`lte` filters without saying so (use `gt`/`lt`), and its total count is wrong when
  teams are sorted by rank.
