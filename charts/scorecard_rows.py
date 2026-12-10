#!/usr/bin/env python3
"""Builds the day's Scorecard rows for the Daily Snow Report.

Usage:
  python3 scorecard_rows.py --feed /tmp/powder.json --readings readings.json --out OUTDIR

From the Powder Desk feed plus the run's readings of what the feed can't carry (the sheet's
own status, OpenSnow, Snow-Forecast, UAC, resort reports), it works out, the same way every day:

- the Forecast log rows (columns A to K) for every source, with the exact range to write,
- the Observed rows (columns A to I), plus single-cell fills and corrections for recent rows,
- the chart inputs.json for bear_river_charts.py.

It writes rows.json (everything above, with a list of what was held back or looks wrong),
chart_inputs.json and rows.txt (the same rows as a table to read through). It never touches
the sheet: the run checks the rows and writes them. See README.md for the readings.json format.

The Blend it logs is bear_river_charts.Data.wmean_daily, the number the charts draw.
"""
import argparse, json, os, re, datetime as dt
from decimal import Decimal, ROUND_HALF_UP
from zoneinfo import ZoneInfo

from bear_river_charts import Data, LOCS, SOURCES, TRIM_MIN_SOURCES

MT = ZoneInfo('America/Denver')
FEED_MODELS = ['NBM', 'GFS', 'ECMWF', 'ICON', 'GEM', 'RRFS']      # the order they are logged in
STALE_HOURS = 12
MAX_CATCH_UP_DAYS = 9
RECENT_DAYS = 7              # how far back G is filled and SNOTEL revisions are corrected
BROKEN_JUMP_IN = 24          # a depth change this big that reverses the next day is a sensor fault
# A logged SNOTEL reading is corrected when the station's value has since moved this much. Provisional
# snow water wobbles by 0.1 in from day to day, so a 0.1 difference there is left alone.
REVISED = {'depth_in': 1.0, 'swe_in': 0.2}
SNOTEL_FOR = {'Tony Grove': ('823', 'Tony Grove Lake SNOTEL 823'),
              'Beaver Mountain': ('1098', 'USU Doc Daniel SNOTEL 1098')}
SNOTEL_CONTEXT = ('1114', 'Garden City Summit SNOTEL')
ACIS_FOR = {'Logan': 'USC00425186'}


def D(s):
    return dt.date.fromisoformat(str(s)[:10])


def clock(t):
    """'6:31 am Dec 11' in Mountain Time."""
    if isinstance(t, str):
        t = dt.datetime.fromisoformat(t)
    if t.tzinfo is not None:
        t = t.astimezone(MT)
    return t.strftime('%-I:%M %p %b %-d').replace('AM', 'am').replace('PM', 'pm')


def md(d):
    return d.strftime('%b %-d')


def when(t):
    """An ISO time as an aware datetime (Mountain Time when it carries no offset)."""
    t = dt.datetime.fromisoformat(t)
    return t if t.tzinfo is not None else t.replace(tzinfo=MT)


def num(x):
    """A sheet cell as a number, or None when it is empty or not a number."""
    if x is None or isinstance(x, bool):
        return None
    if isinstance(x, (int, float)):
        return float(x)
    try:
        return float(str(x).replace(',', '').strip())
    except ValueError:
        return None


def cell(row, i):
    return row[i] if i < len(row) else ''


def g(x):
    """A number the way the notes write it: 3, 0.5, 12.2."""
    return f'{x:g}'


def r1(x):
    """A source's number to one decimal, halves rounded up (3.05 -> 3.1), or None."""
    return None if x is None else float(Decimal(str(x)).quantize(Decimal('0.1'), rounding=ROUND_HALF_UP))


# ------------------------------------------------------------------ NWS phrase rules

_W = {'a half': 0.5, 'half an': 0.5, 'half': 0.5, 'an': 1, 'a': 1, 'one': 1, 'two': 2, 'three': 3, 'four': 4, 'five': 5,
      'six': 6, 'seven': 7, 'eight': 8, 'nine': 9, 'ten': 10, 'eleven': 11, 'twelve': 12}
_N = r'(\d+(?:\.\d+)?|a half|half an|half|an|a|one|two|three|four|five|six|seven|eight|nine|ten|eleven|twelve)'
_U = r'(inch|inches|foot|feet)'


def _val(tok, unit='inch'):
    v = _W[tok] if tok in _W else float(tok)
    return v * 12 if unit in ('foot', 'feet') else v


def period_snow(detailed):
    """(inches or None, how it was read) for one NWS forecast period's Detailed Forecast text.

    The rules, in the task's own words:
    - a range: the midpoint; "less than one inch": 0.5; "less than a half inch": 0.2;
      "around an inch": 1; "little or no snow accumulation": 0;
    - a period that doesn't mention snow: 0;
    - a period that mentions snow but gives no amount: unknown (None).
    "Snow level 6500 feet" is a statement about rain, so it doesn't count as mentioning snow.
    """
    text = ' '.join((detailed or '').split()).lower()
    body = re.sub(r'snow levels?\b[^.]*\.?', ' ', text)
    if not re.search(r'\b(snow|flurr|sleet|wintry|blizzard)', body):
        return 0.0, 'no snow'
    for s in re.split(r'(?<=[.!?])\s+', body):
        if not re.search(r'snow\b[a-z ,]*accumulation', s):
            continue
        if 'little or no snow' in s:
            return 0.0, 'little or no'
        if re.search(r'less than (a half|half an|one half|half)( of an)? inch', s):
            return 0.2, '<0.5'
        if re.search(r'less than (an|one|1) inch', s):
            return 0.5, '<1'
        m = re.search(rf'{_N} to {_N} {_U}', s)
        if m:
            lo, hi = _val(m.group(1), m.group(3)), _val(m.group(2), m.group(3))
            return (lo + hi) / 2, f'{g(lo)}-{g(hi)}'
        m = re.search(rf'(?:around|about|of) {_N} {_U}', s)
        if m:
            v = _val(m.group(1), m.group(2))
            return v, f'around {g(v)}'
        return None, 'accumulation wording not recognised'
    return None, 'snow, no amount'


def nws_days(periods, dates):
    """([value or None per date], note). A day is its daytime period plus the night after it;
    a night period with no daytime period before it belongs to the date it started on, or to
    the day before when it started after midnight. One unknown half leaves the day unknown."""
    day, night = {}, {}
    for p in periods or []:
        start = dt.datetime.fromisoformat(p['start'])
        if start.tzinfo is not None:
            start = start.astimezone(MT)
        v = period_snow(p.get('detailed'))
        if p.get('daytime'):
            day.setdefault(start.date(), v)
        else:
            night.setdefault(start.date() if start.hour >= 12 else start.date() - dt.timedelta(days=1), v)
    out, bits = [], []
    for d in dates:
        a, b = day.get(d), night.get(d)
        ok = a is not None and b is not None and a[0] is not None and b[0] is not None
        out.append(r1(a[0] + b[0]) if ok else None)
        show = lambda x: 'not shown' if x is None else x[1]
        bits.append(f"{d.strftime('%a')} {show(a)} + {show(b)}" + ('' if ok else ' (empty)'))
    return out, 'Day + night: ' + '; '.join(bits) + '.'


# ------------------------------------------------------------------ the sheet's own status

def parse_scorecard(vals):
    """Status rows and the accuracy table from 'Scorecard'!A1:M73 as the Sheets tool returns it."""
    out = {'latest_run_date': None, 'forecast_log_last_row': None, 'observed_last_row': None,
           'latest_observed': {}, 'miss_3day': {}, 'rated': {}, 'checks_not_zero': []}
    head = None
    for r, row in enumerate(vals):
        a = str(cell(row, 0)).strip()
        if a.startswith('Latest run date'):
            v = str(cell(row, 1)).strip()
            out['latest_run_date'] = v[:10] if re.match(r'\d{4}-\d{2}-\d{2}', v) else None
        elif a.startswith('Last filled row in the Forecast log') and num(cell(row, 1)) is not None:
            out['forecast_log_last_row'] = int(num(cell(row, 1)))
        elif a.startswith('Last filled row in the Observed') and num(cell(row, 1)) is not None:
            out['observed_last_row'] = int(num(cell(row, 1)))
        elif 'not a real date' in a and (num(cell(row, 1)) or 0) != 0:
            out['checks_not_zero'].append(f'{a}: {cell(row, 1)}')
        if head is None and str(cell(row, 3)).strip() in LOCS:
            v = str(cell(row, 4)).strip()
            out['latest_observed'][str(cell(row, 3)).strip()] = v[:10] if re.match(r'\d{4}-\d{2}-\d{2}', v) else None
        if a == 'Location' and str(cell(row, 1)).strip() == 'Source':
            head = r
            groups = [str(c).strip() for c in vals[r - 1]] if r else []
            if not (len(groups) > 6 and groups[6] == '3-day total' and str(cell(row, 7)).strip() == 'Average miss (in)'):
                raise ValueError("Scorecard table layout changed: expected '3-day total' over column G and "
                                 "'Average miss (in)' in column H")
        elif head is not None and a in LOCS and str(cell(row, 1)).strip():
            src = str(cell(row, 1)).strip()
            miss = num(cell(row, 7))
            if miss is not None:
                out['miss_3day'].setdefault(a, {})[src] = miss
            out['rated'].setdefault(a, {})[src] = str(cell(row, 12)).strip().lower() == 'yes'
    missing = [k for k in ('forecast_log_last_row', 'observed_last_row') if out[k] is None]
    if head is None or missing:
        raise ValueError(f"could not read the Scorecard status rows ({', '.join(missing) or 'accuracy table not found'})")
    return out


# ------------------------------------------------------------------ forecast rows

def feed_state(feed, now):
    sc = (feed or {}).get('scorecard')
    if not sc:
        return None, True, 'no model feed', None
    built = dt.datetime.fromisoformat(sc['generated_at'])
    if built.tzinfo is None:
        built = built.replace(tzinfo=MT)
    age = (now - built).total_seconds() / 3600
    if age > STALE_HOURS:
        return sc, True, f'model feed stale (built {clock(built)})', built
    return sc, False, None, built


def chart_inputs(readings, score, stale):
    inp = {'run_date': readings['run_date'], 'scorecard_3day_miss': score['miss_3day'], 'feed_stale': bool(stale)}
    for key in ('opensnow', 'snow_forecast'):
        if (readings.get(key) or {}).get('days'):
            inp[key] = {'days': readings[key]['days']}
    read_at = readings.get('beaver_sites_read') or (readings.get('opensnow') or {}).get('read_at') \
        or (readings.get('snow_forecast') or {}).get('read_at')
    if read_at:
        inp['beaver_sites_read'] = read_at
    for key in ('nws_hourly', 'trim_unscored'):
        if key in readings:
            inp[key] = readings[key]
    return inp


def forecast_rows(feed, readings, score, now, warnings, gaps):
    run = D(readings['run_date'])
    dates = [run + dt.timedelta(days=i) for i in range(7)]
    sc, stale, why, built = feed_state(feed, now)
    if stale:
        gaps.append(why)
    rerun = score['latest_run_date'] == readings['run_date']
    if score['latest_run_date'] and score['latest_run_date'] > readings['run_date']:
        raise ValueError(f"the Forecast log already has a later run date ({score['latest_run_date']}) than {readings['run_date']}")
    logged = set()
    if rerun:
        today = (readings.get('forecast_log_today') or {}).get('values')
        if today is None:
            raise ValueError("today is already in the Forecast log: readings need forecast_log_today "
                             "(today's rows, columns A to K) so nothing is logged twice")
        logged = {(str(cell(r, 1)).strip(), str(cell(r, 2)).strip()) for r in today if str(cell(r, 0))[:10] == readings['run_date']}

    inp = chart_inputs(readings, score, stale)
    data = Data(feed if sc else None, inp)
    blend = {}
    rows = []
    src_cells = lambda v: ['' if x is None else r1(x) for x in v]                # a source's own numbers
    day_cells = lambda v: ['' if x is None else round(x, 1) for x in v]         # the Blend: rounded as the chart labels it

    for L in LOCS:
        loc = (sc or {}).get('locations', {}).get(L, {}) if not stale else {}
        if not rerun:
            # NWS: the feed's copy of the point forecast, or the page the run read when that is newer
            text, used = (loc.get('nws') or {}).get('text'), 'Feed copy of point forecast'
            page = (readings.get('nws_page') or {}).get(L)
            if page and page.get('periods') and (not text or not text.get('updated') or
                                                 (page.get('updated') and when(page['updated']) > when(text['updated']))):
                text, used = page, 'NWS point forecast page'
            if text and text.get('periods'):
                vals, note = nws_days(text['periods'], dates)
                upd = f" (updated {clock(when(text['updated']))})" if text.get('updated') else ''
                rows.append([readings['run_date'], 'NWS', L] + src_cells(vals) + [f"{used}{upd}. {note}"])
            else:
                warnings.append(f'NWS @ {L}: no point forecast text in the feed or the readings, no NWS row')
        for src in FEED_MODELS:
            m = (loc.get('models') or {}).get(src)
            if not m or (src, L) in logged:
                continue
            how = 'liquid converted with the temperature rule' if m.get('ratio') == 'temperature rule' else "model's own snow"
            note = f'Powder Desk feed built {clock(built)}; {how}.' + (' Added later the same day.' if rerun else '')
            rows.append([readings['run_date'], src, L] + src_cells([m['snow_in'].get(d.isoformat()) for d in dates]) + [note])
        if rerun:
            continue
        if L == 'Beaver Mountain':
            rows += beaver_site_rows(readings, dates, data, warnings)
        if L == 'Tony Grove' and (readings.get('uac') or {}).get('days'):
            u = readings['uac']
            vals = [num(u['days'].get(d.isoformat())) for d in dates]
            rows.append([readings['run_date'], 'UAC', L] + src_cells(vals) + [u.get('note') or 'Utah Avalanche Center Logan forecast.'])
        means, cut = data.wmean_daily(L, detail=True)
        W = data.weights(L)
        blend[L] = {'daily': day_cells(means), 'left_out_by_day': cut, 'weights': {s: round(w, 2) for s, w in W.items()}}
        if any(x is not None for x in means):
            rows.append([readings['run_date'], 'Blend', L] + day_cells(means) + [blend_note(L, data, W, cut)])
        else:
            warnings.append(f'Blend @ {L}: no source gave a number, no Blend row')
    first = score['forecast_log_last_row'] + 1
    rng = f"'Forecast log'!A{first}:K{first + len(rows) - 1}" if rows else None
    return {'range': rng, 'count': len(rows), 'rows': rows, 'same_day_rerun': rerun}, inp, blend, \
        {'built': built and clock(built), 'stale': stale, 'why': why}


def beaver_site_rows(readings, dates, data, warnings):
    out = []
    names = {d: d.strftime('%a') for d in dates}
    os_ = readings.get('opensnow') or {}
    if os_.get('days'):
        by = {D(x['date']): x for x in os_['days']}
        bits = [f"{names[d]} {g(by[d]['day'][0])}-{g(by[d]['day'][1])}/{g(by[d]['night'][0])}-{g(by[d]['night'][1])}"
                for d in dates if d in by and by[d].get('day') is not None and by[d].get('night') is not None]
        note = (f"From skithebeav.com/mountain/conditions ('Powered by OpenSnow'), read {os_.get('read_at', 'this run')}; "
                f"issue time not shown. {'; '.join(bits)} (day/night low-high, in). Midpoints." + (f" {os_['note']}" if os_.get('note') else ''))
        out.append([readings['run_date'], 'OpenSnow', 'Beaver Mountain'] + ['' if v is None else v for v in data.os_daily] + [note])
    else:
        warnings.append('OpenSnow: no reading, no OpenSnow row')
    sf = readings.get('snow_forecast') or {}
    if sf.get('days'):
        by = {D(x['date']): x for x in sf['days']}
        c = lambda v: '?' if v is None else g(v)
        bits = [f"{names[d]} {c(by[d].get('am_cm'))}/{c(by[d].get('pm_cm'))}/{c(by[d].get('night_cm'))}" for d in dates if d in by]
        note = (f"Snow-Forecast mid-mountain 6-day table, read {sf.get('read_at', 'this run')}. {'; '.join(bits)} "
                f"(AM/PM/night, cm). cm/2.54." + (f" {sf['note']}" if sf.get('note') else ''))
        out.append([readings['run_date'], 'Snow-Forecast', 'Beaver Mountain'] + ['' if v is None else v for v in data.sf_daily] + [note])
    else:
        warnings.append('Snow-Forecast: no reading, no Snow-Forecast row')
    return out


def blend_note(L, data, W, cut):
    used = [s for s in SOURCES[L] if s in W]
    own = {s: round(w, 2) for s, w in W.items() if data.miss.get(L, {}).get(s) is not None}
    rest = sorted({round(w, 2) for s, w in W.items() if s not in own})
    note = "The charts' weighted mean. Inputs: " + ', '.join(used) + ' (NWS as hourly liquid x ratio). '
    if own:
        note += 'Weights: ' + ', '.join(f'{s} {w:g}' for s, w in own.items()) + (f'; others {rest[0]:g}' if rest else '') + '. '
    else:
        note += 'No source has a 3-day record yet: equal weights. '
    if any(cut):
        note += (f'With {TRIM_MIN_SOURCES}+ sources, highest and lowest unscored left out: '
                 + '; '.join(f"D{i + 1} {'+'.join(c)}" for i, c in enumerate(cut) if c) + '.')
    return note.strip()


# ------------------------------------------------------------------ observed rows

def snotel_days(feed_sc, readings, sid):
    """({date: {depth_in, swe_in}}, where it came from) for a station: the feed, with any
    readings the run took by hand (readings.snotel_manual) laid over it."""
    st = ((feed_sc or {}).get('observed') or {}).get('snotel', {}).get(sid) or {}
    days = {D(k): dict(v) for k, v in (st.get('days') or {}).items()}
    how = f"Powder Desk feed, fetched {clock(st['fetched_at'])}" if st.get('days') else None
    manual = (readings.get('snotel_manual') or {}).get(sid) or {}
    for k, v in manual.items():
        cur = days.setdefault(D(k), {'depth_in': None, 'swe_in': None})
        for f in ('depth_in', 'swe_in'):
            if cur.get(f) is None and v.get(f) is not None:
                cur[f] = float(v[f])
    if manual:
        how = (how + '; ' if how else '') + 'some readings taken by hand this run'
    return days, how, st.get('error')


def broken(days, d, f='depth_in'):
    """True when this reading is negative, or jumps by 2 ft or more and straight back."""
    v = (days.get(d) or {}).get(f)
    if v is None:
        return False
    if v < 0:
        return True
    a = (days.get(d - dt.timedelta(days=1)) or {}).get(f)
    b = (days.get(d + dt.timedelta(days=1)) or {}).get(f)
    return a is not None and b is not None and abs(v - a) >= BROKEN_JUMP_IN and abs(v - b) >= BROKEN_JUMP_IN and (v - a) * (v - b) > 0


def change(a, b, unit=''):
    if a is None or b is None:
        return None
    d = round(b - a, 1)
    return 'flat' if d == 0 else f'{d:+g}{unit}'


def observed_rows(feed, readings, score, now, warnings, held, gaps):
    run = D(readings['run_date'])
    yesterday = run - dt.timedelta(days=1)
    sc = (feed or {}).get('scorecard')
    rows, updates = [], []
    tail = readings.get('observed_tail') or {}
    existing = {}          # (date, location) -> (sheet row number, row values)
    for i, r in enumerate(tail.get('values') or []):
        if re.match(r'\d{4}-\d{2}-\d{2}', str(cell(r, 0))):
            existing[(D(cell(r, 0)), str(cell(r, 1)).strip())] = (tail['first_row'] + i, r)

    ctx_days, _, _ = snotel_days(sc, readings, SNOTEL_CONTEXT[0])
    acis = ((sc or {}).get('observed') or {}).get('acis', {}).get(ACIS_FOR['Logan']) or {}
    acis_name = (acis.get('reported_name') or '').upper()
    acis_ok = bool(acis.get('days')) and 'LOGAN' in acis_name and 'UTAH ST' in acis_name
    if acis.get('days') and not acis_ok:
        warnings.append(f"ACIS: station name is '{acis.get('reported_name')}', not Logan Utah State University; not used")
    if acis.get('error'):
        gaps.append(f"Logan observer data not in the feed ({acis['error']})")
    acis_days = {D(k): v for k, v in (acis.get('days') or {}).items()} if acis_ok else {}

    def missing(L):
        last = score['latest_observed'].get(L)
        start = D(last) + dt.timedelta(days=1) if last else yesterday
        ds = [start + dt.timedelta(days=i) for i in range((yesterday - start).days + 1)]
        if len(ds) > MAX_CATCH_UP_DAYS:
            warnings.append(f'Observed @ {L}: {len(ds)} days missing, doing the most recent {MAX_CATCH_UP_DAYS}')
            ds = ds[-MAX_CATCH_UP_DAYS:]
        return [d for d in ds if (d, L) not in existing]

    todo = {L: missing(L) for L in LOCS}
    for d in sorted({d for L in LOCS for d in todo[L]}):
        for L in LOCS:
            if d not in todo[L]:
                continue
            nxt = d + dt.timedelta(days=1)
            if L == 'Logan':
                a = acis_days.get(d)
                fb = (readings.get('logan_reported') or {}).get(d.isoformat())
                if a and a.get('snow_in') is not None:
                    r = a['raw'].split(',')
                    row = [d.isoformat(), L, '', '', '', '', a['snow_in'], f"USU coop USC00425186 ({acis.get('reported_name')}), Powder Desk feed fetched {clock(acis['fetched_at'])}",
                           f'ACIS: snow {r[0]}, depth {r[1]}, precip {r[2]} in.']
                elif fb:
                    row = [d.isoformat(), L, '', '', '', '', float(fb['in']), fb.get('source', 'Fallback report'),
                           'USU coop has no measurement for this date yet' + (f" (ACIS shows {a['raw'].split(',')[0]})." if a else '.')]
                else:
                    row = [d.isoformat(), L, '', '', '', '', '', 'None available (USU coop USC00425186' + (', fallbacks checked by the run)' if readings.get('logan_fallbacks_checked') else ')'),
                           f'No measurement published yet for {md(d)}' + (f" (ACIS shows {a['raw'].split(',')[0]})" if a else ' (no ACIS data in the feed)') + '. Fill G when available.']
                if readings.get('logan_note'):
                    row[8] += ' ' + readings['logan_note']
                rows.append(row)
                continue
            sid, label = SNOTEL_FOR[L]
            days, how, err = snotel_days(sc, readings, sid)
            r0, r1 = days.get(d) or {}, days.get(nxt) or {}
            rep = (readings.get('beaver_reported') or {}).get(d.isoformat()) if L == 'Beaver Mountain' else None
            no_next = r1.get('depth_in') is None and r1.get('swe_in') is None
            unconfirmed = (r0.get('depth_in') is not None and r1.get('depth_in') is not None
                           and abs(r1['depth_in'] - r0['depth_in']) >= BROKEN_JUMP_IN and (nxt + dt.timedelta(days=1)) not in days)
            if d == yesterday and (no_next or unconfirmed) and not rep:
                held.append(f"{L} {md(d)}: row held for the next run, "
                            + (f"a {abs(r1['depth_in'] - r0['depth_in']):g} in depth change can't be confirmed until the next reading" if unconfirmed
                               else f"today's start-of-day reading for station {sid} is not in the feed yet" + (f' ({err})' if err else '')))
                continue
            vals, notes = [], []
            for rec, f, day_ in ((r0, 'depth_in', d), (r1, 'depth_in', nxt), (r0, 'swe_in', d), (r1, 'swe_in', nxt)):
                v = rec.get(f)
                if v is not None and broken(days, day_, f):
                    notes.append(f"{md(day_)} {'depth' if f == 'depth_in' else 'SWE'} reading {v:g} looks broken, left empty.")
                    v = None
                vals.append('' if v is None else v)
            if '' in vals:
                notes.append('SNOTEL value missing for ' + ', '.join(n for n, v in zip(('C', 'D', 'E', 'F'), vals) if v == '') + '.')
            dd, ds_ = change(num(vals[0]), num(vals[1]), ' in'), change(num(vals[2]), num(vals[3]), ' in')
            if dd or ds_:
                notes.insert(0, f"Depth {dd or 'n/a'}, SWE {ds_ or 'n/a'}.")
            src = f'{label} ({how})' if how else f'{label} (not readable: {err or "not in the feed"})'
            if L == 'Beaver Mountain':
                c0, c1 = ctx_days.get(d) or {}, ctx_days.get(nxt) or {}
                if c0.get('depth_in') is not None and c1.get('depth_in') is not None:
                    notes.append(f"{SNOTEL_CONTEXT[1]} depth {c0['depth_in']:g} to {c1['depth_in']:g} in, SWE {g(c0.get('swe_in') or 0)} to {g(c1.get('swe_in') or 0)}.")
                if rep:
                    src = f"{rep.get('source', 'Reported new snow')}; depth/SWE from {src}"
                if readings.get('beaver_note'):
                    notes.append(readings['beaver_note'])
            elif readings.get('tony_grove_note'):
                notes.append(readings['tony_grove_note'])
            rows.append([d.isoformat(), L] + vals + [float(rep['in']) if rep else '', src, ' '.join(notes)])

    # recent rows already in the sheet: fill an empty G, correct a revised SNOTEL reading
    stamp = md(run)
    for (d, L), (n, r) in sorted(existing.items(), key=lambda kv: kv[1][0]):
        if d < run - dt.timedelta(days=RECENT_DAYS):
            continue
        add = []
        if str(cell(r, 6)).strip() == '':
            if L == 'Logan' and (acis_days.get(d) or {}).get('snow_in') is not None:
                a = acis_days[d]; raw = a['raw'].split(',')
                updates.append({'range': f"'Observed'!G{n}", 'value': a['snow_in'], 'why': f'{L} {md(d)}: ACIS now has a measurement'})
                updates.append({'range': f"'Observed'!H{n}", 'value': f"USU coop USC00425186 ({acis.get('reported_name')})", 'why': 'source of the filled value'})
                add.append(f'{stamp}: G filled from ACIS: snow {raw[0]}, depth {raw[1]}, precip {raw[2]} in.')
            rep = (readings.get('beaver_reported') or {}).get(d.isoformat()) if L == 'Beaver Mountain' else None
            if rep:
                updates.append({'range': f"'Observed'!G{n}", 'value': float(rep['in']), 'why': f'{L} {md(d)}: reported value now available'})
                add.append(f"{stamp}: G filled from {rep.get('source', 'reported new snow')}.")
        elif L == 'Logan' and (acis_days.get(d) or {}).get('snow_in') is not None and num(cell(r, 6)) is not None \
                and abs(num(cell(r, 6)) - acis_days[d]['snow_in']) > 0.05:
            warnings.append(f"Observed row {n} ({L} {md(d)}): G is {cell(r, 6)} but ACIS shows {acis_days[d]['snow_in']:g}; left as it is, check by hand")
        if L in SNOTEL_FOR:
            days, _, _ = snotel_days(sc, readings, SNOTEL_FOR[L][0])
            for col, i, f, day_ in (('C', 2, 'depth_in', d), ('D', 3, 'depth_in', d + dt.timedelta(days=1)),
                                    ('E', 4, 'swe_in', d), ('F', 5, 'swe_in', d + dt.timedelta(days=1))):
                old, new = num(cell(r, i)), (days.get(day_) or {}).get(f)
                if old is not None and new is not None and abs(old - new) > REVISED[f] - 0.049 and not broken(days, day_, f):
                    updates.append({'range': f"'Observed'!{col}{n}", 'value': new, 'why': f'{L} {md(d)}: SNOTEL revised'})
                    add.append(f"{stamp}: SNOTEL revised {md(day_)} start {'depth' if f == 'depth_in' else 'SWE'} {old:g} to {new:g}; {col} corrected.")
        if add:
            updates.append({'range': f"'Observed'!I{n}", 'value': (str(cell(r, 8)).strip() + ' ' + ' '.join(add)).strip(), 'why': 'note for the change above'})
    first = score['observed_last_row'] + 1
    rng = f"'Observed'!A{first}:I{first + len(rows) - 1}" if rows else None
    return {'range': rng, 'count': len(rows), 'rows': rows, 'cell_updates': updates}


# ------------------------------------------------------------------ main

def build(feed, readings, now=None):
    now = now or (dt.datetime.fromisoformat(readings['now']).replace(tzinfo=MT) if readings.get('now') else dt.datetime.now(MT))
    if now.tzinfo is None:
        now = now.replace(tzinfo=MT)
    warnings, held, gaps = [], [], []
    score = readings.get('scorecard') or parse_scorecard(readings['scorecard_values'])
    for c in score.get('checks_not_zero', []):
        gaps.append(f'Scorecard check is not 0 ({c})')
    fc, inp, blend, feed_info = forecast_rows(feed, readings, score, now, warnings, gaps)
    ob = observed_rows(feed, readings, score, now, warnings, held, gaps)
    for e in ((feed or {}).get('scorecard') or {}).get('errors', []):
        warnings.append(f'feed: {e}')
    return {'run_date': readings['run_date'], 'feed': feed_info, 'scorecard': score, 'forecast_log': fc, 'observed': ob,
            'blend': blend, 'held': held, 'warnings': warnings, 'data_gaps': gaps}, inp


def as_text(res):
    out = [f"Run date {res['run_date']}. Feed: {res['feed']['built'] or 'none'}" + (f" ({res['feed']['why']})" if res['feed']['why'] else '')]
    for key, title in (('forecast_log', 'Forecast log'), ('observed', 'Observed')):
        part = res[key]
        out.append(f"\n{title}: {part['count']} rows -> {part['range']}")
        for r in part['rows']:
            out.append('  ' + ' | '.join('' if v == '' else str(v) for v in r))
        for u in part.get('cell_updates', []):
            out.append(f"  set {u['range']} = {u['value']!r}   ({u['why']})")
    for key, title in (('held', 'Held back'), ('warnings', 'Check'), ('data_gaps', 'For the data gaps line')):
        if res[key]:
            out.append(f'\n{title}:')
            out += ['  - ' + x for x in res[key]]
    return '\n'.join(out) + '\n'


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--feed'); ap.add_argument('--readings', required=True); ap.add_argument('--out', required=True)
    a = ap.parse_args()
    feed = None
    if a.feed:
        try: feed = json.load(open(a.feed))
        except Exception as e: print('feed unreadable:', e)
    res, inp = build(feed, json.load(open(a.readings)))
    os.makedirs(a.out, exist_ok=True)
    res['chart_inputs'] = os.path.join(a.out, 'chart_inputs.json')
    json.dump(inp, open(res['chart_inputs'], 'w'), indent=1)
    json.dump(res, open(os.path.join(a.out, 'rows.json'), 'w'), indent=1, default=str)
    open(os.path.join(a.out, 'rows.txt'), 'w').write(as_text(res))
    print(json.dumps({'forecast_log': {k: res['forecast_log'][k] for k in ('range', 'count')},
                      'observed': {'range': res['observed']['range'], 'count': res['observed']['count'],
                                   'cell_updates': len(res['observed']['cell_updates'])},
                      'held': res['held'], 'warnings': res['warnings'], 'data_gaps': res['data_gaps'],
                      'rows_json': os.path.join(a.out, 'rows.json'), 'chart_inputs': res['chart_inputs']}, indent=1))


if __name__ == '__main__':
    main()
