# CS2 map model (29 Nov 2026)

A strength score for every team on every map, a map-winner model built on it, and its backtest against Polymarket and
the bookmakers. Trained on everything before 16 Nov 2026, tested on 16–29 Nov (the 14 most recent days).

    python data.py        # one row per map from ../teamtable/out/cache + cache/bo3 (older months) -> cache/maps.json
    python strength.py tune
    python model.py --refresh   # daily walk-forward score, second layer, test report -> cache/preds.json, fits.npz
    python compare.py     # against Polymarket map prices (17-29 Nov, collector's events)
    python match.py       # match winner against bookmakers (collector's records, 17-29 Nov)
    python edge.py        # does the model add anything to Polymarket's own price (fit before 16 Nov, test after)
    python ablate.py      # what each factor is worth on the test days
    python table.py       # out/strength_table.csv: every active team x map
    python predict.py "Spirit" "FURIA" Mirage --pick a --start T
    python predict.py "Natus Vincere" "Falcons" --bo3 Mirage Nuke --picks a b

Data fetchers (read-only, cached): `hist_fetch.py` (bo3.gg, May–Aug, through the team table's own fetchers),
`pm_fetch.py` / `pm_hist.py` (Polymarket events and minute prices), Valve's monthly lists in `cache/vrs/`.
Python: `~/swifteye/venv-lab/bin/python -I` (numpy + scipy; nothing installed).

## The strength score (strength.py)

Fitted on every map played before the prediction day, each weighted by exp(-age / 90 days):

| Part | What it is | From |
|---|---|---|
| theta (overall) | log-odds of winning a round against an average team | rounds won by side in every half, pistols taken out; round totals where halves are missing |
| VRS prior | theta is pulled towards b x (Valve points - 300) / 400 of the newest monthly list | Valve's GitHub lists, Apr–Nov |
| opponents | every round is against a specific opponent's theta, so beating a strong team counts more | joint fit |
| delta[map] | map form: better or worse on this map than overall (shrunk to 0) | same rounds, per map |
| CT / T split | team CT tilt: CT = theta + delta + c, T = theta + delta - c; plus each map's CT advantage | rounds by side |
| pistol | pistol skill + each map's CT pistol advantage + how much a pistol lifts the rest of the half | rounds 1 and 13 |
| start side | map win probability = exact MR12 race from the known starting side (picked maps); averaged over both sides for knife-round maps (deciders, Bo1) | |

Second layer (logistic, no intercept, both team orders): the score, Valve points, who picked the map, who won the
previous map of the match, map pool depth (how often each team played the map in 60 days), bo3.gg's listing order.

## Result: it does not beat the market

Test = 16–29 Nov 2026, nothing from those days used for fitting (the "live" mode refits the score daily on results up
to the day before, like it would run; the second layer's weights stay frozen; "frozen" = score fitted once on 16 Nov).

| Test maps | logloss | right |
|---|---|---|
| model, live (888 maps) | 0.674 | 58.8% |
| model, frozen at 16 Nov | 0.677 | 59.3% |
| Valve points alone | 0.692 | 55.5% |
| coin flip | 0.693 | |
| **Polymarket map price 1 min before the map (448 maps)** | **0.646** | **60.0%** |
| model on those 448 | 0.673 | 56.9% |

Match winner (match.py, 203 matches with 3+ books): median of the books 0.598 / 68.0%, model 0.663 / 63.5%;
Pinnacle (51) 0.649 vs 0.666; Polymarket match market (217) 0.619 vs 0.662. Blending the model in makes every market worse.

Market + model (edge.py), fitted on 4,902 maps before 16 Nov: the model helped Polymarket's map price in 25 Aug–15 Oct
(+0.008 to +0.013 logloss, leave-one-period-out), less in 16 Oct–15 Nov (+0.002, +0.004, within noise), not on the
test days (−0.005). The gain sat in thin markets (< $2k), and tapes.py shows why: 56% of those had **no trade at all**
before the map and 67% none in the hour before, so Polymarket's price there is a quote midpoint, not a price anyone
could trade. Against markets with a real trade in the 30 minutes before the map the model adds ~0.

Factors (ablate.py; test logloss of the full model with one part switched off, everything refitted):

| Variant | test logloss | right |
|---|---|---|
| full score | 0.6743 | 58.8% |
| without map form | 0.6750 | 59.5% |
| without team CT/T split | 0.6746 | 58.9% |
| without team pistol skill | 0.6748 | 58.8% |
| overall strength only (no map form, side, pistol) | 0.6751 | 59.1% |
| Valve points only (no rounds) | 0.6839 | 56.5% |

Overall strength from rounds against each opponent is what beats Valve points (0.009); map form, side split and pistol
skill together add 0.0008, inside the noise of 888 maps.

## Map ratings (maprating.py -> out/map_ratings.csv), owner's design, 30 Nov

One rating per team PER MAP, from results on that map only: each win or loss counts against the opponent's own
rating on that map (blended with the opponent's Valve points only while it has few maps there, worth 2 maps; the
team's own Valve points are never used), the opponents' ratings come from their opponents, and so on: all solved
together until stable. Recency weight exp(-age / 60 days); one virtual draw against the team's own average opponent
keeps an unbeaten record finite; no score with fewer than 5 maps on the map in 120 days. Score = chance to beat the
average top-30 team on that map; rank = place among the teams rated there.
Example: 100 Thieves (VRS 23) Dust2 score 89, #1 (24-1), while their overall is 50 and Nuke 24 (#78).
Predictive check (walk-forward, test 16-29 Nov): alone 0.2424 Brier / 0.678 logloss / 58.2%, the model 0.2404 / 0.674 /
58.8%; added to the model or to Polymarket's price it adds nothing. It is the readable per-map view, not a better
predictor. (strength_table.csv keeps the model's own view, where map form is shrunk hard because that predicts best.)

## Start side, pick and pistol / side rates (sides.py, 30 Nov; predict.py --pick/--start uses it)

Known before round 1: who picked the map and who starts CT or T (deciders: after the knife). Per team, recency-
weighted and shrunk: pistol win rate on CT and on T, round win rate on CT and on T (pistols out), overall and on the
map; paired as the map is played (round 1 = a's start-side pistol vs b's other-side pistol, round 13 the reverse).
Every map 16-29 Nov (888), live: teams + map 0.2401 Brier / 0.674 / 59.9% -> + start side 0.2398 -> + who picked
0.2396 (picker +0.12 logit) -> + pistol rates by side 0.2395 -> + side round rates 0.2391 / 0.672 / 60.0% (best) ->
+ the same per map 0.2394 (noise). 339 of the 888 maps (317 tier C) have no round data on bo3.gg, so no side or
pistol data; on the 406 picked maps with sides 0.2339 -> 0.2325.

## Against Polymarket 5 minutes before the match (vs_pm.py, 30 Nov)

Polymarket's map price 5 min before map 1 (veto done, every map known, none played) against the sides model with the
same knowledge (decider sides unknown). Test 16-29 Nov, 507 maps: model 0.2352 Brier / 0.664 / 61.5% right, Polymarket
0.2318 / 0.655 / 58.0%; 40% model + 60% Polymarket 0.2302. Bets on $20k+ markets at the price + 1c + fee:
25 Aug-15 Nov +10.5% (919 bets), test -11.0% (125). Not beaten on the test days.

12 weeks (cv.py; `python cv.py` = all 66 train-10/test-2 splits, `python cv.py --forward` = each week fitted only on
the past; SLIP=0.02 pays 2c over the minute price, MAPONLY=1 uses only the teams and map names): forward, map names
only, +2c: model 0.2271 Brier v Polymarket 0.2305, bets on $20k+ markets 810 at 3c edge +10.6%, 490 at 6c +15.2%,
264 at 10c +26.5%. The gain sits in Sep-Oct; in November the model's Brier is worse than Polymarket's every week and
its bets are -31/+12/-6/-28% by week.

## Wallet simulation (sim.py, 30 Nov)

$100 from Mon 7 Sep, fixed $5 a bet, strict forward bets (map names only, $20k+ markets, price 5 min before + 2c + fee,
6c edge), each $5 locked until its map ends. Best rule (underdog under 50c, not both teams top 50, no 10+ point late
move against our team): $100 -> $531.65 on 249 bets (+34.7% a bet, won 46%), deepest drop $35.82, lowest wallet $93.58;
no filters: $472.96 on 490 bets. The filters were chosen looking at these weeks: only November is a fair test for them
(best rule +$24 in November, no filters -$48).

Confidence betting (sizing.py, same 249 bets): the bigger the model's edge, the better the bets did (Sep-Oct per $:
6-10c +21%, 10-15c +30%, 15-25c +54%, 25c+ +93%; November +13 / -24 / +27 / +67%). $100 ends at: fixed $5 $532
(drop 14%), tiers $3/5/8/12 by edge $814 (drop 15%), edge-proportional $2-15 $858, Kelly 1/8 of the wallet (cap 10%)
$1,380 (drop 17%), Kelly 1/4 (cap 15%) $11,335 but with $183 average bets these markets cannot take at the quote and
a 33% drop. November: +$24 / +$65 / +$70 / +$279 / +$3,244.

1/8 Kelly, further tests (kelly_tests.py, julaug.py): UNSEEN July-August holdout (Polymarket fetched for it, rule frozen):
model Brier 0.2258 v Polymarket 0.2290; 230 bets +23% a bet; $100 -> $401 with 1/8 Kelly (cap 10%), every one of the
9 weeks up, deepest drop 19%. Sep-Nov neighbours all profitable (+3c cost $836, cap 5% $1,212, 1/12 $560, 1/6 $2,934);
5,000 replays never end below $100 (5% worst $381-458). 6 Jul -> 29 Nov straight: $3,066 with at most $50 a bet
($5,550 uncapped is not fillable). November +5% is the weak spot.

## The paper bot (mapbot.py; launchd com.swifteye.mapbot since 30 Nov 2026) - PAPER ONLY

    python mapbot.py loop       what the service runs: every 60 s decide, paper-bet, settle; refresh at 06:00
    python mapbot.py once       one pass, printed
    python mapbot.py refresh    new bo3.gg days -> map table -> strength score refitted (cache/fit_live.json)
    python mapbot.py layer      refit the second layer -> ~/swifteye/mapbot/second_layer.json

The backtested rule, map by map (Polymarket "Map N Winner" markets): teams + map name; decided 5 min before the
scheduled start, or when the map's name arrives if later, only before the match has started (map 1 also at go-live
while its round score is 0-0); the side whose model chance beats mid + 2c by 6c+, underdog only, not both teams top
50, no 10+ point late move against it, enough money (live proxy: map market $2k+ or match market $20k+ at the decision;
the backtest used FINAL volume $20k+, so every decision's final volume is logged to compare); 1/8 Kelly of the paper
wallet ($100 start), at most 10% and $50 a bet, bought at the real best ask + fee; settled by Polymarket.
Replication: its chances match the backtest's within 0.5 pt on 90% of the November bets; it would make 124 of 125.

State in ~/swifteye/mapbot/: status.txt, state.json (wallet, open bets, decided maps), journal.jsonl (every decision
with both sides' chances, book and reasons; bets; settlements; 'outcome' lines with the winner and final volume of
every decided map), bot.log.

MAP NAMES are the open part: HLTV blocks scripts; bo3.gg names maps far too late; Thunderpick names only the map being
played and not for every match; PandaScore's free plan has none. An outside tool can feed them:
~/swifteye/mapbot/maps_in.json = {"matches": [{"polymarket_event": "<Gamma event id, optional>", "team1": "...",
"team2": "...", "maps": ["Mirage", "Nuke", "Ancient"], "known_at": <epoch s, optional>}]} - read on every pass,
first in line before bo3.gg and Thunderpick.

## Round 2: the owner's extra ideas (scores.py, final_scores.py, features.py, players.py, ideas.py, drift*.py, books_vs_pm.py, totals.py)

| Test maps with a Polymarket map price (508) | Brier | logloss | right | calib err |
|---|---|---|---|---|
| model | 0.2375 | 0.668 | 58.1% | 0.046 |
| improved model (+ form, schedule, rank discrepancy, games played, players) | 0.2332 | 0.659 | 59.8% | 0.053 |
| **Polymarket map price** | **0.2256** | **0.641** | **60.0%** | 0.064 |

Match winner (197 matches with Polymarket + 3 books): bookmakers' median 0.2054 / 0.598 / 68.0%, Polymarket 0.2113 /
0.611 / 65.5%, model 0.2342 / 0.666 / 62.9%. No bookmaker called "Superline" is in the collector's records; Pinnacle
(51 matches) 0.2279 / 0.649 / 66.7%.

- Extra features help the model a little (0.6743 -> 0.6691) and add nothing on top of Polymarket's price, in any period.
  More games played and players' hot form both come out negative.
- Late drift of the map price and "market + model": positive on minute prices, ~0 at real fills (drift_exec.py).
- Bookmakers' consensus vs Polymarket's CS2 match price, strictly pre-match, at the recorded ask: +19% a bet on 79 bets
  (13 days, ~1.7 SE). The only lead; paper first.
- Totals (totals.py, totals_bets.py): the model beats Polymarket's quotes on "over 2.5 maps" (Brier 0.2407 v 0.2493,
  test 0.2529 v 0.2567) and "2-0" (test 0.2186 v 0.2240), loses on map round totals. The quotes are untraded (median
  volume $45-80): at the quote the bets show +29..65%, at the next real trade they lose (-9..-67%, 5-25 bets).
