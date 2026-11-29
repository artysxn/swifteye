"""One picture of how the resting-orders bot is doing: profit since it started, from its own journal.

  python -I tools/maker/chart.py --data ~/swifteye/maker [--out chart.png] [--label Mac]

The line is the running sum of every closed trade (sold again, netted, or paid at the result), which is exactly the
change of the bot's wallet (cash + shares held at what they cost). Shares still held are NOT marked to the market:
they sit in the wallet at cost until they close. Paper comes from journal.jsonl; if the bot has also run with real
money (real_journal.jsonl) that line is drawn beside it, so paper and real can be compared on one scale.

Colours and marks follow the house chart rules: one axis, a 2 px line, hairline grid, text in ink (never in the
series colour), a legend only when there are two lines, the last value written at the line's end.
Needs matplotlib; telegram_notify.py sends the picture and carries on without it if matplotlib is missing.
"""
import argparse
import datetime as dt
import json
import os

SURFACE, INK, INK2, MUTED, GRID = '#fcfcfb', '#0b0b0b', '#52514e', '#8a8983', '#e6e5e0'
SERIES = {'Paper': '#2a78d6', 'Real money': '#eb6834'}          # slots 1 and 2 of the validated palette
COLOURS = ['#2a78d6', '#eb6834', '#1baf7a', '#eda100', '#e87ba4', '#008300']   # slots 1-6 in their fixed order, for bots side by side (every line is also named at its end)


def read(path, since=None):
    """-> None, or dict(t0, t1, steps [(ms, running $)], closed, won, fills, stops, cash, held).
    With `since` (ms) only what STARTED from then on counts: trades entered at or after it, fills and stops from it on.
    That is how two bots are compared from the moment the second one began."""
    if not os.path.exists(path):
        return None
    t0 = t1 = None
    run, steps, closed, won, fills, stops, cash, held = 0.0, [], 0, 0, 0, 0, None, None
    with open(path, encoding='utf-8', errors='replace') as fh:
        for line in fh:
            try:
                j = json.loads(line)
            except Exception:
                continue
            t = j.get('t')
            if not isinstance(t, (int, float)):
                continue
            t0 = t if t0 is None else t0
            t1 = t
            k = j.get('kind')
            if k == 'minute':
                cash, held = j.get('cash'), j.get('held')
            if since is not None and t < since:
                continue
            if k == 'close':
                if since is not None and t - (j.get('held_s') or 0) * 1000 < since - 2000:
                    continue                                 # a trade entered before the comparison began
                run += j.get('pnl') or 0.0
                closed += 1
                won += (j.get('pnl') or 0.0) > 1e-9
                steps.append((t, run))
            elif k == 'fill':
                fills += 1
            elif k == 'stop' and j.get('done'):
                stops += 1
    if t0 is None:
        return None
    if since is not None:
        t0 = since
    return {'t0': t0, 't1': max(t1, t0), 'steps': steps, 'profit': run, 'closed': closed, 'won': won, 'fills': fills, 'stops': stops, 'cash': cash, 'held': held}


def esc(s):
    """matplotlib reads a pair of dollar signs as a formula: every text goes through this."""
    return s.replace('$', r'\$')


def money(x, sign=True):
    return f'{("+" if x >= 0 else "-") if sign else ("-" if x < 0 else "")}${abs(x):,.2f}'


def open_shares(status_path):
    """From the bot's status file: (what the shares held cost, their value at the bid now, their value at the middle of
    the book now), or None. The bid is the harshest price: the bot does not sell there, it rests an order to sell
    above it, and in an empty book the bid can be far from any real price. The middle is the usual fair mark.
    A line reads '<game>: home|away token x10, paid 43c; book now 0.29 / 0.36' (the book is the home side's)."""
    import re
    try:
        L = open(status_path, encoding='utf-8').read().splitlines()
        L = L[L.index('shares held:') + 1:L.index('orders that would be resting now:')]
    except Exception:
        return None
    cost = bid_value = mid_value = 0.0
    for l in L:
        m = re.search(r': (home|away) token x([0-9.]+), paid ([0-9.]+)c; book now (\S+) / (\S+)', l)
        if not m:
            continue
        n, paid = float(m.group(2)), float(m.group(3)) / 100
        cost += n * paid
        try:
            bid, ask = float(m.group(4)), float(m.group(5))
            bid_value += n * (bid if m.group(1) == 'home' else 1 - ask)
            mid_value += n * ((bid + ask) / 2 if m.group(1) == 'home' else 1 - (bid + ask) / 2)
        except ValueError:                       # no book right now: counted at nothing
            pass
    return cost, bid_value, mid_value


def summary(data):
    """The numbers of both journals, without drawing anything."""
    data = os.path.expanduser(data)
    out = {}
    for name, f in (('Paper', 'journal.jsonl'), ('Real money', 'real_journal.jsonl')):
        r = read(os.path.join(data, f))
        if r:
            r['open'] = open_shares(os.path.join(data, f.replace('journal.jsonl', 'status.txt')))
            out[name] = r
    return out


def _plot(series, title, bits, out, note='Profit since the start: the running sum of closed trades ($)', marks=None):
    """series = [(name, colour, r)]; one axis, a 2 px step line each, the last value at the line's end."""
    import matplotlib
    matplotlib.use('Agg')
    import matplotlib.dates as mdates
    import matplotlib.pyplot as plt
    from matplotlib.ticker import FuncFormatter, MaxNLocator

    d = lambda ms: dt.datetime.fromtimestamp(ms / 1000)
    fig, ax = plt.subplots(figsize=(7.5, 4.3), dpi=160)
    fig.patch.set_facecolor(SURFACE)
    ax.set_facecolor(SURFACE)
    lo = hi = 0.0
    many = len(series) > 1
    t_min, t_max = min(r['t0'] for _, _, r in series), max(r['t1'] for _, _, r in series)
    ends = []
    for name, colour, r in series:
        xs = [d(r['t0'])] + [d(t) for t, _ in r['steps']] + [d(t_max)]
        ys = [0.0] + [v for _, v in r['steps']] + [r['profit']]
        lo, hi = min(lo, min(ys)), max(hi, max(ys))
        ax.step(xs, ys, where='post', color=colour, lw=2, solid_joinstyle='round', solid_capstyle='round', label=name, zorder=3)
        ax.plot([xs[-1]], [ys[-1]], 'o', ms=7, color=colour, mec=SURFACE, mew=2, zorder=4)          # the end of the line, ringed in the surface colour
        ends.append([ys[-1], xs[-1], (name.split(' ')[0] + '  ' if many else '') + money(r['profit'])])
    lo, hi = min(lo, -0.5), max(hi, 0.5)                    # a quiet start is not blown up to fill the picture
    span = hi - lo
    ax.set_ylim(lo - 0.18 * span, hi + 0.18 * span)
    ends.sort(key=lambda e: e[0])                            # values close together: the labels are pushed apart, never on top of each other
    gap = 0.11 * span * 1.36                                 # about one bold line of text
    pos = [e[0] for e in ends]
    for i in range(1, len(pos)):
        pos[i] = max(pos[i], pos[i - 1] + gap)
    shift = sum(p_ - e[0] for p_, e in zip(pos, ends)) / max(len(pos), 1)       # keep the block of labels centred on its values
    for e, p_ in zip(ends, pos):
        ax.annotate(esc(e[2]), (e[1], p_ - shift), xytext=(8, 0), textcoords='offset points', va='center', ha='left', fontsize=10, color=INK, fontweight='bold',
                    annotation_clip=False, zorder=5, bbox=dict(facecolor=SURFACE, edgecolor='none', pad=1.5))
    pad = max((t_max - t_min) * 0.02, 60_000)
    ax.set_xlim(d(t_min - pad), d(t_max + (t_max - t_min) * (0.16 if not many else 0.22) + 4 * pad))       # room for the value at the end
    ax.axhline(0, color=MUTED, lw=1, zorder=2)
    for i, (t_m, text) in enumerate(marks or []):                # events (a fix, a new rule): a thin line and its name at the top
        ax.axvline(d(t_m), color=INK2, lw=1, zorder=2.5)
        ax.text(d(t_m), 0.02 + 0.07 * i, esc(' ' + text), transform=ax.get_xaxis_transform(), ha='left', va='bottom', fontsize=8.5, color=INK2,
                bbox=dict(facecolor=SURFACE, edgecolor='none', pad=1.0), zorder=4)                 # at the foot, under the end labels
    ax.yaxis.grid(True, color=GRID, lw=1)
    ax.xaxis.grid(False)
    ax.set_axisbelow(True)
    for s_ in ('top', 'right', 'left'):
        ax.spines[s_].set_visible(False)
    ax.spines['bottom'].set_color(GRID)
    ax.tick_params(axis='both', length=0, labelsize=9, labelcolor=INK2)
    ax.yaxis.set_major_locator(MaxNLocator(nbins=6, steps=[1, 2, 2.5, 5, 10]))
    ax.yaxis.set_major_formatter(FuncFormatter(lambda v, _: esc('$0' if abs(v) < 1e-9 else money(v).replace('.00', ''))))
    loc = mdates.AutoDateLocator(minticks=3, maxticks=7)
    fmt = mdates.ConciseDateFormatter(loc, show_offset=False, formats=['%Y', '%b', '%d %b', '%H:%M', '%H:%M', '%S'],
                                      zero_formats=['', '%Y', '%b', '%d %b', '%H:%M', '%H:%M'])
    ax.xaxis.set_major_locator(loc)
    ax.xaxis.set_major_formatter(fmt)
    if many:                                                 # under the plot, so it never sits on the lines
        ax.legend(loc='upper center', bbox_to_anchor=(0.5, -0.13), ncol=3 if len(series) > 2 else 2, frameon=False, fontsize=9, labelcolor=INK2, handlelength=1.4, columnspacing=1.6)
    fig.text(0.06, 0.972, title, fontsize=13, fontweight='bold', color=INK, ha='left', va='top')
    fig.text(0.06, 0.905, esc('\n'.join(bits)), fontsize=9.5, color=INK2, ha='left', va='top', linespacing=1.5)
    if not any(r['steps'] for _, _, r in series):
        ax.text(0.5, 0.62, 'no trade has closed yet', transform=ax.transAxes, ha='center', va='center', fontsize=11, color=MUTED)
    ax.set_title(esc(note), loc='left', fontsize=9, color=MUTED, pad=8)
    fig.subplots_adjust(left=0.085, right=0.975, top=0.80 - 0.045 * len(bits), bottom=0.11 + (0.035 * ((len(series) + 2) // 3) + 0.03 if many else 0))
    fig.savefig(out + '.tmp.png', facecolor=SURFACE)
    plt.close(fig)
    os.replace(out + '.tmp.png', out)


def draw(data, out=None, label=''):
    """One bot: writes the picture; -> (path, caption), or (None, why not)."""
    data = os.path.expanduser(data)
    S = summary(data)
    if not S:
        return None, 'the bot has written no journal yet'
    out = out or os.path.join(data, 'chart.png')
    since = dt.datetime.fromtimestamp(min(r['t0'] for r in S.values()) / 1000).strftime('%d %b %H:%M')
    main = S.get('Real money') or S['Paper']
    kind = 'real money' if 'Real money' in S and len(S) == 1 else ('paper and real money' if len(S) > 1 else 'paper')
    bits = []
    for name, r in S.items():
        b = f'{money(r["profit"])} since {since}' if len(S) == 1 else f'{name}: {money(r["profit"])}'
        b += f' · {r["closed"]} trade{"" if r["closed"] == 1 else "s"} closed, {r["won"]} won · {r["fills"]} fill{"" if r["fills"] == 1 else "s"}'
        bits.append(b)
        if r.get('open') and r['open'][0] > 0.005:
            c, v, mid = r['open']
            bits.append(f'{name + ": " if len(S) > 1 else ""}open shares (not in the line) cost ${c:,.2f}: {money(mid - c)} at the middle of the book, {money(v - c)} if dumped at the bid')
    _plot([(name, SERIES[name], r) for name, r in S.items()], f'Resting-orders bot{(" · " + label) if label else ""} · {kind}', bits, out)
    cap = f'{money(main["profit"])} since {since} · {main["closed"]} closed, {main["won"]} won · {main["fills"]} fill{"" if main["fills"] == 1 else "s"}'
    if main.get('open') and main['open'][0] > 0.005:
        cap += f'\nOpen shares cost ${main["open"][0]:,.2f}: {money(main["open"][2] - main["open"][0])} at the middle of the book, {money(main["open"][1] - main["open"][0])} if dumped at the bid'
    return out, cap


def compare_numbers(bots):
    """bots = [(name, folder)] -> (since ms, [(name, r)]): every bot counted from the moment the YOUNGEST one began,
    and only trades entered from then on, so the two are measured on the same games and the same hours."""
    firsts = []
    for name, folder in bots:
        r = read(os.path.join(os.path.expanduser(folder), 'journal.jsonl'))
        if not r:
            return None, []
        firsts.append(r['t0'])
    since = max(firsts)
    out = []
    for name, folder in bots:
        r = read(os.path.join(os.path.expanduser(folder), 'journal.jsonl'), since=since)
        r['open'] = open_shares(os.path.join(os.path.expanduser(folder), 'status.txt'))
        out.append((name, r))
    return since, out


def compare(bots, out, label='', marks=None):
    """Two bots on one feed, on one scale: -> (path, caption), or (None, why not)."""
    since, R = compare_numbers(bots)
    if not R:
        return None, 'one of the bots has written no journal yet'
    when = dt.datetime.fromtimestamp(since / 1000).strftime('%d %b %H:%M')
    colours = COLOURS
    bits, cap = [], []
    for name, r in R:
        line = f'{name}: {money(r["profit"])} · {r["closed"]} closed, {r["won"]} won' + (f' · {r["stops"]} stop{"" if r["stops"] == 1 else "s"}' if r['stops'] else '')
        if r.get('open') and r['open'][0] > 0.005:
            line += f' · open shares {money(r["open"][2] - r["open"][0])}'
        bits.append(line)
        cap.append(line)
    _plot([(name, colours[i % len(colours)], r) for i, (name, r) in enumerate(R)], f'Resting-orders bots{(" · " + label) if label else ""} · paper, side by side', bits, out,
          note=f'Profit of trades entered since {when} ($)', marks=marks)
    return out, f'Since {when}, trades entered from then on:\n' + '\n'.join(cap)


if __name__ == '__main__':
    ap = argparse.ArgumentParser()
    ap.add_argument('--data', required=True)
    ap.add_argument('--out')
    ap.add_argument('--label', default='')
    ap.add_argument('--compare', action='append', default=[], help='NAME=FOLDER of another bot on the same feed; with --name for the first one')
    ap.add_argument('--name', default='A · as built')
    ap.add_argument('--mark', action='append', default=[], help='"YYYY-MM-DD HH:MM=what happened": a line on the chart at that moment')
    a = ap.parse_args()
    marks = [(dt.datetime.strptime(m.split('=', 1)[0], '%Y-%m-%d %H:%M').timestamp() * 1000, m.split('=', 1)[1]) for m in a.mark]
    if a.compare:
        bots = [(a.name, a.data)] + [tuple(x.split('=', 1)) for x in a.compare]
        print(*compare(bots, a.out or os.path.join(os.path.expanduser(a.data), 'chart_compare.png'), a.label, marks=marks), sep='\n')
    else:
        print(*draw(a.data, a.out, a.label), sep='\n')
