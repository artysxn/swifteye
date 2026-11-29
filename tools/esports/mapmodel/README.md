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
