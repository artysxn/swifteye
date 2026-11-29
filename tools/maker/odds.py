"""The odds of a winning or a losing DAY, and how wide a day swings, for each bot (25 Nov 2026, owner: "run some
mathematical analysis to calculate odds and standard deviation of losing or winning on any given day").

Source: the replay of everything the Mac recorded (sim_all.py: 1 s reaction, four live rules, late-game rule, $175),
in two parts that behave very differently: the week 17-23 Nov and the live period since 24 Nov 18:37.
Why games, not trades: trades of one game move together (one result settles them all), so a day is modelled as a
number of GAMES, each with its own total. Three ways, side by side:
  1. the days as they happened (few: 6 full days, 1 live day);
  2. the normal approximation: day mean = games a day x mean of a game, day sd = sqrt(games a day) x sd of a game,
     P(winning day) = Phi(mean / sd);
  3. resampling: 20,000 made-up days, each = the games of a day drawn at random (with replacement) from that period.
  python -I tools/maker/odds.py
  python -I tools/maker/odds.py --after "2026-11-25 13:25"   only trades ENTERED after a fix: the replay before / after it,
        and the bots' own paper journals after it (the per-game figures, scaled to a day of the live period's game count)
"""
import collections, datetime as dt, math, os, sys
import numpy as np
HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import sim_all as SA

Phi = lambda z: 0.5 * (1 + math.erf(z / math.sqrt(2)))
rng = np.random.default_rng(0)
LIVE = dt.datetime(2026, 11, 24, 18, 37).timestamp()


def per_game_day(trades):
    """-> {day: {game: $}} with days in Norway time (a trade counts on the day it closed)."""
    out = collections.defaultdict(lambda: collections.defaultdict(float))
    for sec, g, usd, *_ in trades:
        out[dt.datetime.fromtimestamp(sec).strftime('%d %b')][g] += usd
    return out


def study(name, trades, hours):
    """trades: (close second, game, $). hours: how long the period ran (for games per day)."""
    gd = per_game_day(trades)
    games = np.array([v for d in gd.values() for v in d.values()])
    n_games = len(games)
    per_day = n_games / (hours / 24)
    mu, sd = games.mean(), games.std(ddof=1)
    day_mu, day_sd = per_day * mu, math.sqrt(per_day) * sd
    k = max(1, int(round(per_day)))
    sims = games[rng.integers(0, n_games, size=(20000, k))].sum(axis=1)
    weeks = games[rng.integers(0, n_games, size=(20000, k * 7))].sum(axis=1)
    return dict(name=name, days={d: sum(v.values()) for d, v in gd.items()}, n_games=n_games, per_day=per_day, mu=mu, sd=sd, day_mu=day_mu, day_sd=day_sd,
                p_win=Phi(day_mu / day_sd) if day_sd > 0 else float('nan'), sims=sims, weeks=weeks, games=games)


def main():
    p1 = SA.period1()
    p2 = SA.period2({k: v['final'] for k, v in p1.items()})
    h1 = (max(t for t, *_ in p1['A']['trades']) - min(t for t, *_ in p1['A']['trades'])) / 3600
    h2 = (max(t for t, *_ in p2['A']['trades']) - LIVE) / 3600
    print(f'week 17-23 Nov: {h1:.0f} hours of play recorded | live period since 24 Nov 18:37: {h2:.0f} hours')
    for k, name, _ in SA.BOTS:
        for label, tr, hrs in (('WEEK 17-23 Nov', p1[k]['trades'], h1), ('LIVE since 24 Nov', p2[k]['trades'], h2)):
            r = study(name, tr, hrs)
            s = r['sims']; w = r['weeks']
            days = ' | '.join(f'{d} {v:+.0f}' for d, v in sorted(r['days'].items(), key=lambda x: dt.datetime.strptime(x[0] + ' 2026', '%d %b %Y')))
            print(f'\n{name} · {label}: {r["n_games"]} games ({r["per_day"]:.0f} a day), a game ${r["mu"]:+.2f} on average, sd ${r["sd"]:.2f}')
            print(f'   days as they happened ($): {days}')
            print(f'   a day, normal approximation: mean ${r["day_mu"]:+.2f}, sd ${r["day_sd"]:.2f} -> P(winning day) {100 * r["p_win"]:.0f}%')
            print(f'   a day, resampled: mean ${s.mean():+.2f}, sd ${s.std():.2f} | P(win) {100 * np.mean(s > 0):.0f}% | P(lose) {100 * np.mean(s < 0):.0f}% | '
                  f'P(lose $25+) {100 * np.mean(s < -25):.0f}% | P(lose $50+) {100 * np.mean(s < -50):.0f}% | 1 day in 20 worse than ${np.quantile(s, 0.05):+.0f}, better than ${np.quantile(s, 0.95):+.0f}')
            print(f'   a 7-day week, resampled: mean ${w.mean():+.0f}, sd ${w.std():.0f} | P(winning week) {100 * np.mean(w > 0):.0f}% | 1 week in 20 worse than ${np.quantile(w, 0.05):+.0f}')


def journal_games(folder, since_ms):
    """The bot's own paper closes, trades entered at or after since_ms, summed per game."""
    import json
    out = collections.defaultdict(float)
    for line in open(os.path.join(os.path.expanduser('~/swifteye'), folder, 'journal.jsonl'), encoding='utf-8', errors='replace'):
        try: j = json.loads(line)
        except Exception: continue
        if j.get('kind') != 'close' or not isinstance(j.get('t'), (int, float)): continue
        if j['t'] - (j.get('held_s') or 0) * 1000 >= since_ms - 2000:
            out[j.get('g')] += j.get('pnl') or 0.0
    return np.array(list(out.values()))


def day_odds(games, per_day):
    """Per-game totals -> (n, game mean, game sd, day mean, day sd, P(win day), 10%..90% range of P(win day) from
    resampling the games themselves: how sure the figure is with this few games)."""
    n = len(games)
    if n < 3: return None
    mu, sd = games.mean(), games.std(ddof=1)
    P = lambda m, s: Phi(per_day * m / (math.sqrt(per_day) * s)) if s > 0 else float(m > 0)
    boots = []
    for _ in range(4000):
        b = games[rng.integers(0, n, n)]
        boots.append(P(b.mean(), b.std(ddof=1)))
    return n, mu, sd, per_day * mu, math.sqrt(per_day) * sd, P(mu, sd), np.quantile(boots, 0.1), np.quantile(boots, 0.9)


def after(at):
    cut = dt.datetime.strptime(at, '%Y-%m-%d %H:%M').timestamp()
    p2 = SA.period2({k: 175.0 for k, _, _ in SA.BOTS})
    h2 = (max(t for t, *_ in p2['A']['trades']) - LIVE) / 3600
    now = max(t for t, *_ in p2['A']['trades'])
    print(f'Split at {at}. Replay = 1 s reaction + late-game rule + four live rules (games still open left out). '
          f'Paper = the bots own journals (closed trades only). A day = as many games as the live period averages a day for that bot.')
    print(f'{"":<24} {"":<26} games  game avg  game sd |  day avg  day sd | P(winning day)  10-90% range')
    for k, name, folder in SA.BOTS:
        tr = p2[k]['trades']
        per_day = len({g for _, g, _, _ in tr}) / (h2 / 24)
        def games_of(sel):
            d = collections.defaultdict(float)
            for sec, g, usd, tin in tr:
                if sel(tin): d[g] += usd
            return np.array(list(d.values()))
        for label, gm in (('replay, BEFORE the fix', games_of(lambda t: t < cut)), ('replay, AFTER the fix', games_of(lambda t: t >= cut)),
                          ('paper bot, AFTER the fix', journal_games(folder, cut * 1000))):
            r = day_odds(gm, per_day)
            if r is None:
                print(f'{name:<24} {label:<26} too few games'); continue
            n, mu, sd, dm, ds, pw, lo, hi = r
            print(f'{name:<24} {label:<26} {n:>5}  {mu:>+7.2f}  {sd:>7.2f} | {dm:>+7.1f}  {ds:>6.1f} | {100 * pw:>5.0f}%        {100 * lo:>3.0f}%-{100 * hi:.0f}%')
    print(f'replay ends {dt.datetime.fromtimestamp(now):%d %b %H:%M}')


if __name__ == '__main__':
    if '--after' in sys.argv:
        after(sys.argv[sys.argv.index('--after') + 1])
    else:
        main()
