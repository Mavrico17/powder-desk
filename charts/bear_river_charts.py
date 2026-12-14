#!/usr/bin/env python3
"""Bear River Range snow charts: the 14-day chart and the hour-by-hour chart.

Usage:
  python3 bear_river_charts.py --feed /tmp/powder.json --inputs inputs.json --out OUTDIR

Draws both PNGs and writes summary.json (the numbers behind them, for the report text).
See README.md in this folder for the inputs.json format.

scorecard_rows.py imports Data from here, so the Blend it logs is the same weighted mean
the charts draw.
"""
import argparse, json, datetime as dt, statistics
from zoneinfo import ZoneInfo
import numpy as np
import matplotlib; matplotlib.use('Agg')
import matplotlib.pyplot as plt
from matplotlib.patches import Patch
from matplotlib.lines import Line2D

LOCS = ['Logan', 'Tony Grove', 'Beaver Mountain']
MTN = ['Tony Grove', 'Beaver Mountain']
LAB = {'Logan': 'Logan', 'Tony Grove': 'Tony Grove', 'Beaver Mountain': 'Beaver Mtn'}
MODELS = ['GFS', 'ECMWF', 'ICON', 'GEM', 'NBM']
SOURCES = {'Logan': ['NWS', 'RRFS'] + MODELS, 'Tony Grove': ['NWS', 'RRFS'] + MODELS,
           'Beaver Mountain': ['NWS', 'RRFS', 'OpenSnow', 'Snow-Forecast'] + MODELS}
COL = {'Beaver Mountain': {'mean': '#d63031', 'NWS': '#e6b800', 'RRFS': '#f47230', 'OpenSnow': '#e84393', 'Snow-Forecast': '#a0522d',
                           'GFS': '#ff7f50', 'ECMWF': '#c2185b', 'ICON': '#ffa000', 'GEM': '#7b1d2a', 'NBM': '#ff5e78'},
       'Tony Grove': {'mean': '#257de0', 'NWS': '#7b3fbf', 'RRFS': '#1e9e4a', 'GFS': '#00acc1', 'ECMWF': '#3949ab',
                      'ICON': '#26a69a', 'GEM': '#5c6bc0', 'NBM': '#0d47a1'},
       'Logan': {'mean': '#3d3d3d'}}
BAR_ALPHA = 0.75
NAMES = {'OpenSnow': 'Open Snow', 'mean': 'Weighted mean'}
P = dt.datetime.fromisoformat
MT = ZoneInfo('America/Denver')
# The trim: with TRIM_MIN_SOURCES or more sources reporting, the highest and lowest of the
# sources with no 3-day record of their own are left out of the weighted mean, as long as
# TRIM_MIN_UNSCORED of those report (so at least one stays in). Sources with a record are
# never dropped. Set "trim_unscored": false in inputs.json to turn it off.
TRIM_MIN_SOURCES = 5
TRIM_MIN_UNSCORED = 3

# Confidence, one label per week on the 14-day chart: how closely the sources that cover every
# day of the week agree on its total. The measure is their weighted spread (standard deviation,
# scorecard weights) divided by their weighted mean total.
CONF = {3: 'High', 2: 'Medium', 1: 'Low'}
CONF_START = (3, 2)           # days 1-7 start at High; days 8-14 at Medium, since only the global models reach that far
CONF_AGREE = (0.25, 0.60)     # spread up to 25% of the mean costs nothing, up to 60% one level, more than that two
CONF_FLOOR_IN = 3.0           # the mean is treated as at least this, so a dry week isn't judged on tenths of an inch


def ratio(t):
    return 10 if t >= 31 else 12 if t >= 28 else 14 if t >= 24 else 16


def naive(t):
    """Mountain Time wall clock, no tzinfo."""
    if t.tzinfo is not None:
        t = t.astimezone(MT).replace(tzinfo=None)
    return t


def fmt_time(t):
    return naive(t).strftime('%-I:%M %p %b %-d')


class Data:
    def __init__(self, feed, inp):
        self.inp = inp
        self.run = dt.date.fromisoformat(inp['run_date'])
        self.days = [self.run + dt.timedelta(i) for i in range(7)]      # days 1-7: the Blend, the sheet rows, the hourly chart
        self.days14 = [self.run + dt.timedelta(i) for i in range(14)]   # the 14-day chart
        self.feed = feed.get('scorecard') if feed else None
        self.feed_ok = bool(self.feed) and not inp.get('feed_stale', False)
        self.miss = inp.get('scorecard_3day_miss', {})
        self.trim = bool(inp.get('trim_unscored', True))
        self.notes = []
        # NWS hourly: inputs override (NWS table) per location, else the feed grid
        self.nws = {}; self.nws_issued = {}; self.nws_from_feed = {}
        over = inp.get('nws_hourly', {})
        for L in LOCS:
            src = None
            if L in over:
                src = over[L]; self.nws_issued[L] = src.get('issued'); self.nws_from_feed[L] = False
            elif self.feed_ok:
                g = self.feed['locations'].get(L, {}).get('nws', {}).get('grid')
                if g:
                    src = dict(g['hourly']); self.nws_issued[L] = g.get('updated'); self.nws_from_feed[L] = True
            if src:
                self.nws[L] = [(naive(P(t)), l * ratio(tf)) for t, tf, l in zip(src['time'], src['temp_f'], src['liquid_in'])
                               if l is not None and tf is not None]
        # OpenSnow periods (Beaver): day ends ~6 pm, night ends ~6 am next day
        self.os_per = []; self.os_daily = [None] * 7
        for d in inp.get('opensnow', {}).get('days', []):
            date = dt.date.fromisoformat(d['date'])
            base = dt.datetime.combine(date, dt.time())
            if d.get('day') is not None:
                self.os_per.append((base + dt.timedelta(hours=18), d['day'][0], d['day'][1]))
            if d.get('night') is not None:
                self.os_per.append((base + dt.timedelta(hours=30), d['night'][0], d['night'][1]))
            if date in self.days and d.get('day') is not None and d.get('night') is not None:
                self.os_daily[self.days.index(date)] = round(sum(d['day']) / 2 + sum(d['night']) / 2, 1)
        # Snow-Forecast periods (Beaver): AM ends ~noon, PM ~6 pm, night ~6 am next day; cm -> in
        self.sf_per = []; self.sf_daily = [None] * 7
        for d in inp.get('snow_forecast', {}).get('days', []):
            date = dt.date.fromisoformat(d['date']); base = dt.datetime.combine(date, dt.time())
            vals = [d.get('am_cm'), d.get('pm_cm'), d.get('night_cm')]
            for h, v in zip((12, 18, 30), vals):
                if v is not None:
                    self.sf_per.append((base + dt.timedelta(hours=h), v / 2.54))
            if date in self.days and None not in vals:
                self.sf_daily[self.days.index(date)] = round(sum(vals) / 2.54, 1)
        self.os_per.sort(); self.sf_per.sort()

    # ---- availability and weights ----
    def model(self, L, m):
        if not self.feed_ok:
            return None
        return self.feed['locations'].get(L, {}).get('models', {}).get(m)

    def sources(self, L):
        out = []
        for s in SOURCES[L]:
            if s == 'NWS' and L in self.nws: out.append(s)
            elif s in MODELS + ['RRFS'] and self.model(L, s): out.append(s)
            elif s == 'OpenSnow' and self.os_per: out.append(s)
            elif s == 'Snow-Forecast' and self.sf_per: out.append(s)
        return out

    def weights(self, L):
        srcs = self.sources(L)
        known = {s: 1 / (m + 0.5) for s, m in self.miss.get(L, {}).items() if s in srcs and m is not None}
        med = statistics.median(known.values()) if known else 1.0
        return {s: known.get(s, med) for s in srcs}

    def unscored(self, L):
        """Sources with no 3-day average miss of their own here (they ride on the median weight)."""
        return [s for s in self.sources(L) if self.miss.get(L, {}).get(s) is None]

    def dropped(self, L, vals, unscored=None):
        """The sources left out of the mean of vals ({source: number}): none, or the lowest and
        the highest of the unscored ones. Ties go to the earlier source in SOURCES order."""
        if not self.trim or len(vals) < TRIM_MIN_SOURCES:
            return set()
        un = [s for s in (self.unscored(L) if unscored is None else unscored) if s in vals]
        if len(un) < TRIM_MIN_UNSCORED:
            return set()
        lo = min(un, key=lambda s: vals[s])
        hi = max((s for s in un if s != lo), key=lambda s: vals[s])
        return {lo, hi}

    # ---- daily values for days 1-7 (the Blend) ----
    def nws_daily(self, L):
        h = self.nws.get(L)
        if not h: return [None] * 7
        last = h[-1][0]; out = []
        for d in self.days:
            a = dt.datetime.combine(d, dt.time()); b = a + dt.timedelta(days=1)
            out.append(None if last < b - dt.timedelta(hours=1) else sum(s for t, s in h if a <= t < b))
        return out

    def daily(self, L):
        D = {}
        for s in self.sources(L):
            if s == 'NWS': D[s] = self.nws_daily(L)
            elif s == 'OpenSnow': D[s] = self.os_daily
            elif s == 'Snow-Forecast': D[s] = self.sf_daily
            else:
                v = self.model(L, s)['snow_in']; D[s] = [v.get(d.isoformat()) for d in self.days]
        return D

    def wmean_daily(self, L, detail=False):
        """The weighted mean per day. With detail=True, also the sources trimmed out each day."""
        D = self.daily(L); W = self.weights(L); un = self.unscored(L); out = []; cut = []
        for i in range(7):
            vals = {s: D[s][i] for s in D if D[s][i] is not None}
            drop = self.dropped(L, vals, un)
            v = [(a, W[s]) for s, a in vals.items() if s not in drop]
            out.append(None if not v else sum(a * w for a, w in v) / sum(w for _, w in v))
            cut.append([s for s in vals if s in drop])
        return (out, cut) if detail else out

    # ---- the 14-day chart: days 1-7 exactly as above, days 8-14 from the models that run that far ----
    def daily14(self, L):
        """{source: 14 daily values}. Days 1-7 are daily(). Days 8-14 are the feed models' snow_in
        for those dates; NWS hourly, RRFS, OpenSnow and Snow-Forecast don't reach that far."""
        D = {s: list(v) + [None] * 7 for s, v in self.daily(L).items()}
        for s in D:
            if s in MODELS:
                v = self.model(L, s)['snow_in']
                D[s][7:] = [v.get(d.isoformat()) for d in self.days14[7:]]
        return D

    def wmean14(self, L, detail=False):
        """The weighted mean for 14 days: wmean_daily() for days 1-7 (the logged Blend), then the
        same weights and trim on whichever sources have a number for each of days 8-14."""
        out, cut = self.wmean_daily(L, detail=True)
        D = self.daily14(L); W = self.weights(L); un = self.unscored(L)
        for i in range(7, 14):
            vals = {s: D[s][i] for s in D if D[s][i] is not None}
            drop = self.dropped(L, vals, un)
            v = [(a, W[s]) for s, a in vals.items() if s not in drop]
            out.append(None if not v else sum(a * w for a, w in v) / sum(w for _, w in v))
            cut.append([s for s in vals if s in drop])
        return (out, cut) if detail else out

    def confidence(self, L, week):
        """Confidence at one location for week 0 (days 1-7) or 1 (days 8-14): see CONF above.
        level is 3, 2 or 1, or None when no source has a number for any day of the week."""
        D = self.daily14(L); W = self.weights(L); sl = slice(week * 7, week * 7 + 7)
        full = {s: sum(v[sl]) for s, v in D.items() if all(x is not None for x in v[sl])}
        out = {'sources': list(full), 'totals': {s: round(t, 1) for s, t in full.items()}, 'spread': None}
        if len(full) < 2:
            some = any(x is not None for v in D.values() for x in v[sl])
            out.update(level=1 if some else None, label=CONF[1] if some else None,
                       why='fewer than two sources cover the whole week' if some else 'no source reaches these days')
            return out
        sw = sum(W[s] for s in full); mean = sum(t * W[s] for s, t in full.items()) / sw
        sd = (sum(W[s] * (t - mean) ** 2 for s, t in full.items()) / sw) ** 0.5
        spread = sd / max(mean, CONF_FLOOR_IN)
        level = max(1, CONF_START[week] - (0 if spread <= CONF_AGREE[0] else 1 if spread <= CONF_AGREE[1] else 2))
        out.update(level=level, label=CONF[level], spread=round(spread, 2), mean=round(mean, 1),
                   low=round(min(full.values()), 1), high=round(max(full.values()), 1))
        return out

    def week_confidence(self, week):
        """The label for a week of the chart: the lower of the two mountain locations."""
        by = {L: self.confidence(L, week) for L in LOCS}
        levels = [by[L]['level'] for L in MTN if by[L]['level'] is not None]
        level = min(levels) if levels else None
        return {'level': level, 'label': CONF.get(level), 'by_location': by}

    def nws_partial(self, L, i):
        h = self.nws.get(L)
        if not h: return None
        a = dt.datetime.combine(self.days[i], dt.time()); b = a + dt.timedelta(days=1)
        hrs = [(t, s) for t, s in h if a <= t < b]
        return (sum(s for _, s in hrs), hrs[-1][0] + dt.timedelta(hours=1)) if hrs else None


def fourteen_day(D, path):
    """Two stacked panels on one scale: days 1-7, then days 8-14, each headed by its confidence."""
    cols = {L: COL[L]['mean'] for L in LOCS}
    fig = plt.figure(figsize=(10.8, 9.6), dpi=100)
    gs = fig.add_gridspec(2, 1, top=0.835, bottom=0.19, left=0.07, right=0.98, hspace=0.52)
    axes = [fig.add_subplot(gs[0]), fig.add_subplot(gs[1])]
    w = 0.26; x = np.arange(7); ymax = 8; any_partial = False
    M = {}; cut = {}; S = {}
    for L in LOCS:
        M[L], cut[L] = D.wmean14(L, detail=True); S[L] = D.daily14(L)
    daily_out = {L: [] for L in LOCS}; tot = [{}, {}]; plus = [{}, {}]
    for wk, ax in enumerate(axes):
        for j, L in enumerate(LOCS):
            xs = x + (j - 1) * w; t = 0; p = False
            for k in range(7):
                i = wk * 7 + k; b = M[L][i]
                if b is not None:
                    b = round(b, 1); t += b; daily_out[L].append(b)
                    ax.bar(xs[k], max(b, 0.03), w * 0.92, color=cols[L], alpha=BAR_ALPHA)
                    vals = [v[i] for v in S[L].values() if v[i] is not None]
                    if len(vals) >= 2 and round(min(vals), 1) != round(max(vals), 1):
                        ax.vlines(xs[k] - 0.07, min(vals), max(vals), color='#333', lw=1.1)
                        ax.hlines([min(vals), max(vals)], xs[k] - 0.1, xs[k] - 0.04, color='#333', lw=1.1)
                        ymax = max(ymax, max(vals) + 0.5)
                    if b >= 1:
                        ax.text(xs[k] + 0.035, b - 0.12, f'{b:.1f}', ha='center', va='top', fontweight='bold', fontsize=8.5, color='white', zorder=6)
                else:
                    pp = D.nws_partial(L, i) if wk == 0 else None
                    if pp and pp[0] >= 0.05:
                        a = round(pp[0], 1); t += a; p = True; any_partial = True; daily_out[L].append({'partial': a, 'to': pp[1].isoformat()})
                        ax.bar(xs[k], a, w * 0.92, fill=False, hatch='///', edgecolor=cols[L], lw=1)
                        ax.text(xs[k], a + 0.1, f"{a:g}+\nto\n{pp[1].strftime('%-I%p').lower()}", ha='center', va='bottom', fontsize=7.5, color=cols[L])
                    else:
                        p = True; daily_out[L].append(None)
                        ax.text(xs[k], 0.08, '?', ha='center', va='bottom', color='#999', fontsize=12, fontweight='bold')
            tot[wk][L] = round(t, 1); plus[wk][L] = p
    conf = [D.week_confidence(0), D.week_confidence(1)]
    place = lambda L: 'Tony Grove' if L == 'Tony Grove' else 'Beaver Mtn'
    for wk, ax in enumerate(axes):
        days = D.days14[wk * 7: wk * 7 + 7]
        ax.set_ylim(0, ymax); ax.set_xlim(-0.6, 6.6)
        ax.set_xticks(x); ax.set_xticklabels([d.strftime('%a') + '\n' + f'{d.month}/{d.day}' for d in days])
        ax.set_ylabel('New snow (in)'); ax.grid(axis='y', color='#e5e5e5'); ax.set_axisbelow(True)
        for sp in ['top', 'right']: ax.spines[sp].set_visible(False)
        # header: which days, the confidence label with a three-step meter, and one line on why
        c = conf[wk]; head = 'Days 1–7' if wk == 0 else 'Days 8–14'
        ax.text(0, 1.17, head, transform=ax.transAxes, fontsize=12.5, fontweight='bold', ha='left', va='bottom', color='#222')
        ax.text(0.092 if wk == 0 else 0.103, 1.172, f"{days[0].strftime('%a')} {days[0].month}/{days[0].day} to {days[-1].strftime('%a')} {days[-1].month}/{days[-1].day}",
                transform=ax.transAxes, fontsize=10, ha='left', va='bottom', color='#777')
        ax.text(0.955, 1.17, 'Confidence: ' + (c['label'] or 'none'), transform=ax.transAxes, fontsize=12.5, fontweight='bold', ha='right', va='bottom', color='#222')
        for n in range(3):
            ax.plot([0.969 + 0.0135 * n], [1.196], marker='o', ms=7, mew=1.2, mec='#333', mfc='#333' if n < (c['level'] or 0) else 'white',
                    transform=ax.transAxes, clip_on=False, zorder=7)
        by = c['by_location']; ok = [L for L in MTN if by[L].get('spread') is not None]
        if ok:
            srcs = by[ok[0]]['sources']
            names = f"{len(srcs)} sources" if len(srcs) > 3 else ' and '.join(NAMES.get(n, n) for n in srcs)
            why = f"{names} cover all 7 days. Their totals run " + ' and '.join(
                f"{by[L]['low']:g} to {by[L]['high']:g} in at {place(L)}" for L in ok) + '.'
        else:
            # the reason from the location that set the label (one with some numbers, if any has them)
            w0 = next((by[L]['why'] for L in MTN if by[L].get('why') and by[L]['level'] is not None),
                      next((by[L]['why'] for L in MTN if by[L].get('why')), 'no source reaches these days'))
            why = w0[0].upper() + w0[1:] + '.'
        ax.text(0, 1.075, why, transform=ax.transAxes, fontsize=9.5, ha='left', va='bottom', color='#666')
    h = [Patch(color=cols[l], alpha=BAR_ALPHA, label=LAB[l]) for l in LOCS] + [Line2D([0], [0], color='#333', lw=1.2, label='low–high across sources')]
    if any_partial: h.append(Patch(fill=False, hatch='///', edgecolor='#666', label='partial (NWS hourly ends mid-day)'))
    else: h.append(Patch(color='none', label=' '))  # keeps the three locations in the first column
    axes[0].legend(handles=h, loc='upper left', ncol=2, frameon=False, fontsize=9)
    fig.text(0.07, 0.962, 'Next 14 days: best-guess new snow (in)', fontweight='bold', fontsize=15, ha='left')
    f = lambda wk, l: f"{tot[wk][l]:.1f}" + ('+' if plus[wk][l] else '')
    line = lambda wk: f"Logan {f(wk, 'Logan')} · Tony Grove {f(wk, 'Tony Grove')} · Beaver {f(wk, 'Beaver Mountain')}"
    fig.text(0.07, 0.932, f"Days 1–7: {line(0)}      Days 8–14: {line(1)}", color='#666', fontsize=11, ha='left')
    used = []
    short = lambda t: naive(P(t)).strftime('%-I:%M %p')
    if D.nws: used.append(f"NWS (hourly liquid × ratio, {short(next(iter(D.nws_issued.values())))})")
    feed_models = [m for m in ['RRFS'] + MODELS if any(D.model(L, m) for L in LOCS)]
    if feed_models: used.append(', '.join(feed_models) + f" (feed {short(D.feed['generated_at'])})")
    beav = [n for n, ok in (('OpenSnow', D.os_per), ('Snow-Forecast', D.sf_per)) if ok]
    late = [m for m in MODELS if any(S[L].get(m) and any(v is not None for v in S[L][m][7:]) for L in LOCS)]
    read = f"{' and '.join(beav)} at Beaver (read {D.inp.get('beaver_sites_read','this morning')}). " if beav else ''
    first = ("Bars = scorecard-weighted mean, same sources and weights as the hourly chart: " + ', '.join(used) + ',') if used else \
        "Bars = scorecard-weighted mean. With no model feed or NWS hourly data today, the only sources are"
    lines = [first, ('plus ' + read if used and beav else read) +
             "Weight = 1/(3-day miss + 0.5). ? = no source gave an amount. + = total has unknown days.",
             ("Days 8–14 use the models that run that far (" + ', '.join(late) + "), each for as many days as it reaches. " if late else
              "No source reaches days 8–14. ") + "Whiskers show every source."]
    if D.trim:
        lines.append(f"With {TRIM_MIN_SOURCES}+ sources on a day, the highest and lowest of the sources with no 3-day record of their own "
                     "are left out of the bar.")
    lines.append(f"Confidence = how closely the sources that cover the whole week agree on its total: weighted spread within "
                 f"{CONF_AGREE[0]:.0%} of their mean is high,")
    lines.append(f"within {CONF_AGREE[1]:.0%} medium, wider low. Days 8–14 start one level lower. The label is the lower of Tony Grove and Beaver.")
    for i, tx in enumerate(lines): fig.text(0.07, 0.118 - 0.0185 * i, tx, color='#777', fontsize=8.5, ha='left')
    fig.savefig(path); plt.close(fig)
    wk_tot = lambda d: {'days_1_7': d[0], 'days_8_14': d[1]}
    return {'daily_mean': daily_out, 'totals': wk_tot(tot), 'totals_have_unknowns': wk_tot(plus),
            'confidence': {'days_1_7': conf[0], 'days_8_14': conf[1]},
            'sources_by_day': S, 'trim': D.trim, 'left_out_by_day': cut}


def hourly(D, path):
    have = [L for L in LOCS if L in D.nws]
    if not have:
        return None
    first = min(D.nws[L][0][0] for L in have)
    seven = dt.datetime.combine(D.run, dt.time(7))
    from_feed = all(D.nws_from_feed.get(L, False) for L in have)
    start = max(first, seven) if from_feed else first
    d3 = dt.datetime.combine(D.days[3], dt.time()); d5 = dt.datetime.combine(D.days[5], dt.time())
    snowy = lambda a, b: any(s > 0.005 for L in MTN if L in D.nws for t, s in D.nws[L] if a <= t < b)
    end = d3
    if snowy(d3 - dt.timedelta(hours=2), d3 + dt.timedelta(hours=2)):
        t = d3
        while t < d5 and snowy(t, t + dt.timedelta(hours=6)): t += dt.timedelta(hours=1)
        end = min(t, d5)
    grid = [start + dt.timedelta(hours=i) for i in range(int((end - start).total_seconds() // 3600) + 1)]
    num = lambda ts: [t.timestamp() for t in ts]
    at = lambda ts, ys, g: np.interp(num(g), num(ts), ys)

    by_hour = set(); by_day = set()   # which of the five models were drawn from hourly data / daily totals

    def series(L):
        out = {}
        if L in D.nws:
            h = [(t, s) for t, s in D.nws[L] if start <= t < end]
            out['NWS'] = ([start] + [t + dt.timedelta(hours=1) for t, _ in h], [0] + list(np.cumsum([s for _, s in h])))
        r = D.model(L, 'RRFS')
        if r and r.get('hourly'):
            rh = r['hourly']
            rr = [(naive(P(t)), s) for t, s in zip(rh['time'], rh['snow_in']) if s is not None and start < naive(P(t)) <= end]
            if rr: out['RRFS'] = ([start] + [t for t, _ in rr], [0] + list(np.cumsum([s for _, s in rr])))
        if L == 'Beaver Mountain':
            op = [p for p in D.os_per if start < p[0] <= end]
            if op: out['OpenSnow'] = ([start] + [p[0] for p in op], list(np.cumsum([0] + [(p[1] + p[2]) / 2 for p in op])))
            sp = [p for p in D.sf_per if start < p[0] <= end]
            if sp: out['Snow-Forecast'] = ([start] + [p[0] for p in sp], list(np.cumsum([0] + [p[1] for p in sp])))
        for m in MODELS:
            md = D.model(L, m)
            if not md: continue
            mh = md.get('hourly')
            if mh and mh.get('time'):
                # hour-ending values, like RRFS: a running total from the window start
                mm = [(naive(P(t)), s) for t, s in zip(mh['time'], mh['snow_in']) if s is not None and start < naive(P(t)) <= end]
                if mm:
                    out[m] = ([start] + [t for t, _ in mm], [0] + list(np.cumsum([s for _, s in mm]))); by_hour.add(m)
                    continue
            by_day.add(m)
            v = [md['snow_in'].get(d.isoformat()) for d in D.days]
            ts = [dt.datetime.combine(D.days[1], dt.time())]; ys = [0.0]
            for i in range(1, 7):
                if v[i] is None or ts[-1] >= end: break
                ts.append(dt.datetime.combine(D.days[i], dt.time()) + dt.timedelta(days=1)); ys.append(ys[-1] + v[i])
            if len(ts) > 1: out[m] = ([start] + ts, [0.0] + ys)
        return out

    fig, (a1, a2) = plt.subplots(2, 1, figsize=(10.8, 9.6), dpi=100, sharex=True, gridspec_kw={'height_ratios': [1, 1.6]})
    fig.subplots_adjust(top=0.91, bottom=0.30, left=0.07, right=0.9, hspace=0.07)
    order = ['Beaver Mountain', 'Tony Grove', 'Logan']; off = {'Beaver Mountain': -0.3, 'Tony Grove': 0.0, 'Logan': 0.3}
    heavy = {}
    for L in order:
        if L not in D.nws: continue
        h = [(t, s) for t, s in D.nws[L] if start <= t < end]
        a1.bar([t + dt.timedelta(hours=0.5 + off[L]) for t, _ in h], [s for _, s in h], width=0.3 / 24, color=COL[L]['mean'], alpha=BAR_ALPHA, label=LAB[L])
        nz = [(t, s) for t, s in h if s > 0.01]
        heavy[L] = {'first': nz[0][0].isoformat() if nz else None, 'last': nz[-1][0].isoformat() if nz else None,
                    'peak_in_per_hr': round(max([s for _, s in h] or [0]), 2),
                    'peak_hours': [t.isoformat() for t, s in h if nz and s >= max(s2 for _, s2 in h) - 1e-9]}
    ends = {}; weights_used = {}; source_ends = {}; SER = {}; cut_end = {}
    for L in order:
        ser = series(L); SER[L] = ser
        if not ser: continue
        W = D.weights(L); ks = [k for k in ser if k in W]
        for k in ks:
            if L != 'Logan':
                a2.plot(*ser[k], color=COL[L][k], lw=1.0, ls=(0, (4, 2)), alpha=0.4, label=f'{L}|{k}')
        A = np.array([at(*ser[k], grid) for k in ks]); wk = np.array([W[k] for k in ks]); keep = np.ones(A.shape, dtype=bool)
        un = D.unscored(L)
        for j in range(A.shape[1]):   # the trim, hour by hour, on the running totals
            for k in D.dropped(L, {k: A[i, j] for i, k in enumerate(ks)}, un): keep[ks.index(k), j] = False
        cut_end[L] = [k for i, k in enumerate(ks) if not keep[i, -1]]
        if keep.all(): wm = np.average(A, axis=0, weights=wk)
        else: wm = (A * wk[:, None] * keep).sum(axis=0) / (wk[:, None] * keep).sum(axis=0)
        a2.plot(grid, wm, color=COL[L]['mean'], lw=4, label=f'{L}|mean', zorder=5)
        ends[L] = float(wm[-1]); weights_used[L] = {k: round(W[k], 2) for k in ks}
        source_ends[L] = {k: round(float(at(*ser[k], grid)[-1]), 1) for k in ks}
        if L == 'Beaver Mountain' and 'OpenSnow' in ser:
            op = [p for p in D.os_per if start < p[0] <= end]
            ts = [start] + [p[0] for p in op]
            a2.fill_between(ts, np.cumsum([0] + [p[1] for p in op]), np.cumsum([0] + [p[2] for p in op]), color=COL[L]['OpenSnow'], alpha=0.10, lw=0)
    last = -9
    for L, v in sorted(ends.items(), key=lambda kv: kv[1]):
        y = max(v, last + 0.55); last = y
        a2.annotate(f'{v:.1f}', (grid[-1], v), xytext=(grid[-1] + dt.timedelta(hours=2), y), textcoords='data', color=COL[L]['mean'],
                    fontweight='bold', va='center', fontsize=11, annotation_clip=False)
    top = max(10, 1.35 * max(ends.values() or [0]))
    a2.set_ylim(0, top)
    offscale = [f"{LAB[L]} {k} {v:.1f}" for L in MTN for k, v in source_ends.get(L, {}).items() if v > top]
    if offscale:
        a2.text(0.995, 0.985, 'Off the top: ' + ', '.join(offscale) + ' ↑', transform=a2.transAxes, ha='right', va='top', fontsize=8, color='#777')
    for a in (a1, a2):
        t = dt.datetime.combine(D.run + dt.timedelta(1), dt.time())
        while t < end: a.axvline(t, color='#aaa', ls=':', lw=1); t += dt.timedelta(days=1)
        for s in ['top', 'right']: a.spines[s].set_visible(False)
        a.grid(axis='y', color='#eee'); a.set_axisbelow(True)
    a1.set_ylabel('Snow per hour (in)'); a1.legend(loc='upper left', frameon=False, fontsize=9)
    a2.set_ylabel('Running total (in)'); a2.set_xlim(start, end)
    labels = set(a2.get_legend_handles_labels()[1])
    fig.canvas.draw(); x = 0.0
    for L, nc in [('Beaver Mountain', 2), ('Tony Grove', 2), ('Logan', 1)]:
        keys = [k for k in COL[L] if f'{L}|{k}' in labels and k != 'mean'] + (['mean'] if f'{L}|mean' in labels else [])
        if not keys: continue
        H = [Line2D([0], [0], color=COL[L][k], lw=4 if k == 'mean' else 1.8, ls='-' if k == 'mean' else (0, (4, 2)),
                    alpha=1 if k == 'mean' else 0.85) for k in keys]
        lg = a2.legend(H, [NAMES.get(k, k) for k in keys], title=LAB[L], loc='upper left', bbox_to_anchor=(x, -0.17), bbox_transform=a2.transAxes,
                       ncol=nc, fontsize=8, title_fontsize=9, frameon=True, framealpha=0.95, edgecolor='#bbb', alignment='left',
                       columnspacing=1.0, handlelength=1.8)
        lg.get_title().set_fontweight('bold'); a2.add_artist(lg); fig.canvas.draw()
        x = lg.get_window_extent().transformed(a2.transAxes.inverted()).x1 + 0.012
    ticks = []; t = start
    while t <= end: ticks.append(t); t += dt.timedelta(hours=6)
    a2.set_xticks(ticks); a2.set_xticklabels([t.strftime('%a') + '\n' + t.strftime('%-I%p') for t in ticks], fontsize=8.5)
    issued = D.nws_issued.get('Tony Grove') or next(iter(D.nws_issued.values()))
    fig.text(0.07, 0.962, f"Hour by hour: estimated new snow, {start.strftime('%a %-I%p')} to {end.strftime('%a %-I%p')}", fontweight='bold', fontsize=14)
    fig.text(0.07, 0.937, f"from NWS hourly liquid (issued {fmt_time(P(issued))}" + (", via Powder Desk feed)" if from_feed else ")"), color='#666', fontsize=10.5)

    def wtxt(L):
        w = weights_used.get(L, {})
        if not w: return None
        if len(set(w.values())) == 1: return f"{LAB[L]}: all equal"
        common = statistics.mode([round(v, 2) for v in w.values()])
        odd = [f"{NAMES.get(k, k)} {v:.2f}".replace(' 0.', ' .') for k, v in sorted(w.items(), key=lambda kv: -kv[1]) if round(v, 2) != common]
        return f"{LAB[L]}: " + ', '.join(odd) + f", all others {common:.2f}".replace(' 0.', ' .')
    foot = ["Weights = 1/(3-day miss + 0.5); sources with no record get the median. " + '. '.join(filter(None, [wtxt(L) for L in order])) + '.',
            "Snow = NWS hourly liquid × ratio by hour's temperature: 10:1 at 31F+, 12:1 at 28–30F, 14:1 at 24–27F, 16:1 at 23F and colder"]
    if D.trim:
        foot.insert(1, f"Each hour, with {TRIM_MIN_SOURCES}+ sources, the highest and lowest running totals among the sources with no 3-day record are left out of the mean.")
    if D.feed_ok:
        built = f"feed built {fmt_time(P(D.feed['generated_at']))}"
        hr = [m for m in MODELS if m in by_hour]; dy = [m for m in MODELS if m in by_day and m not in by_hour]
        if not hr:
            foot.append(f"RRFS: model's own hourly snow. GFS, ECMWF, ICON, GEM, NBM: daily totals only, drawn as straight lines midnight to midnight; {built}")
        else:
            foot.append(f"RRFS, {', '.join(hr)}: hour-by-hour snow from the feed (GFS, ECMWF, ICON, GEM converted with the ratio rule above)"
                        + (f". {', '.join(dy)}: daily totals only, straight lines midnight to midnight" if dy else '') + f"; {built}")
    foot.append("Open Snow: skithebeav.com day/night midpoints at ~6AM/6PM, shading = range. Snow-Forecast: AM/PM/night at ~noon/6PM/6AM. Logan mean uses NWS"
                + (", RRFS and the 5 models." if D.feed_ok else " only."))
    y0 = 0.072 if len(foot) <= 4 else 0.08
    for i, tx in enumerate(foot): fig.text(0.07, y0 - 0.017 * i, tx, fontsize=7.6, color='#777')
    fig.savefig(path); plt.close(fig)
    return {'window': [start.isoformat(), end.isoformat()], 'mean_totals': {L: round(v, 1) for L, v in ends.items()},
            'source_totals': source_ends, 'weights': weights_used, 'nws_hourly': heavy, 'off_scale': offscale,
            'trim': D.trim, 'left_out_at_end': cut_end,
            'model_lines': {'hourly': [m for m in MODELS if m in by_hour], 'daily_totals': [m for m in MODELS if m in by_day and m not in by_hour]}}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--feed'); ap.add_argument('--inputs', required=True); ap.add_argument('--out', required=True)
    a = ap.parse_args()
    feed = None
    if a.feed:
        try: feed = json.load(open(a.feed))
        except Exception as e: print('feed unreadable:', e)
    D = Data(feed, json.load(open(a.inputs)))
    import os; os.makedirs(a.out, exist_ok=True)
    p14 = os.path.join(a.out, f'Bear River 14-day {D.run}.png'); ph = os.path.join(a.out, f'Bear River hourly {D.run}.png')
    s = {'run_date': str(D.run), 'feed_used': D.feed_ok, 'fourteen_day': fourteen_day(D, p14), 'fourteen_day_png': p14,
         'weights': {L: D.weights(L) for L in LOCS}}
    hres = hourly(D, ph)
    s['hourly'] = hres; s['hourly_png'] = ph if hres else None
    json.dump(s, open(os.path.join(a.out, 'summary.json'), 'w'), indent=1, default=str)
    c = s['fourteen_day']['confidence']
    print(json.dumps({'fourteen_day_png': p14, 'hourly_png': s['hourly_png'], 'totals': s['fourteen_day']['totals'],
                      'confidence': {k: v['label'] for k, v in c.items()},
                      'hourly_means': hres and hres['mean_totals']}, default=str))


if __name__ == '__main__':
    main()
