#!/usr/bin/env python3
"""Scorecard feed for the Daily Snow Report.

Builds the "scorecard" block of docs/data.json: the raw numbers the morning
report logs to the Bear River Range snow scorecard.

- Daily new snow per weather model (GFS, ECMWF, ICON, GEM, NBM and RRFS) at the
  report's three fixed points, straight from Open-Meteo with no rescaling, for
  fifteen dates (as far as each model runs) so the report can chart 14 days.
- Every model hour by hour for the report's hourly chart (RRFS also carries its
  liquid and temperature).
- The NWS point forecast text for the same three points, plus NWS hourly
  temperature, liquid and snow from the forecast grid.
- What fell ("observed"): SNOTEL start-of-day snow depth and snow water for the
  stations the report logs, and the Logan cooperative observer's daily snow,
  depth and precipitation from ACIS. The report's own runs often can't reach
  those sites, so the feed fetches them and stamps each with its fetch time.

fetch.py calls build() last, inside a try/except, and build() is time-boxed, so
a problem here can't stop the dashboard update. Standard library only.
"""
import datetime as dt
import json
import math
import re
import time
import urllib.error
import urllib.parse
import urllib.request
from zoneinfo import ZoneInfo

# Everything here can be overridden with a "scorecard" section in config.json.
DEFAULTS = {
    # The report's forecast points. Names must match the Google Sheet exactly.
    "points": [
        {"name": "Logan", "lat": 41.7370, "lon": -111.8338},
        {"name": "Tony Grove", "lat": 41.8984, "lon": -111.6296},
        {"name": "Beaver Mountain", "lat": 41.9680, "lon": -111.5440},
    ],
    # Sheet source name -> Open-Meteo model ids to try, in order. The first that answers wins.
    # GFS tries the global-only model first because gfs_seamless blends RRFS into the
    # first few days over North America, which would make the GFS and RRFS rows the same.
    "models": {
        "GFS": ["gfs_global", "ncep_gfs_global", "gfs_seamless"],
        "ECMWF": ["ecmwf_ifs025"],
        "ICON": ["icon_seamless"],
        "GEM": ["gem_seamless"],
        "NBM": ["ncep_nbm_conus"],
        "RRFS": ["ncep_rrfs_conus"],
    },
    # Sources that also publish their hour-by-hour snow. For the ratio_rule_models below the
    # hourly snow is the temperature-rule snow, so a day's hours add up to its snow_in.
    "hourly_for": ["RRFS", "GFS", "ECMWF", "ICON", "GEM", "NBM"],
    "hourly_full": ["RRFS"],      # of those, the ones whose hourly series also carries liquid and temperature
    "hourly_hours": 169,          # longest hourly series published: 7 days plus the closing midnight (the daily totals run further)
    # Open-Meteo turns these models' snow-phase liquid into snow at a flat 7:1, which runs
    # light for Utah snow. For them the feed converts that liquid again, hour by hour, with
    # the report's own temperature rule. NBM and RRFS publish their own snow amounts (RRFS
    # came out near 14:1 at Tony Grove when this was written), so they are left alone.
    "ratio_rule_models": ["GFS", "ECMWF", "ICON", "GEM"],
    # [coldest whole-degree F the ratio applies at, snow-to-liquid ratio], warmest band first.
    # The same rule the report's hourly chart uses for NWS liquid.
    "ratio_rule": [[31, 10], [28, 12], [24, 14], [None, 16]],
    "open_meteo_ratio": 7.0,      # the flat ratio Open-Meteo applies
    # Sixteen requested (Open-Meteo's most) = fifteen full dates, so an evening file still covers
    # Day 14 of the report's 14-day chart. Each model simply stops where its run ends: RRFS after
    # about 3.5 days, ICON about 7.5, GEM about 10, NBM about 11, ECMWF 15, GFS 16. A date past a
    # model's last full day is null, like any other date it has no number for.
    "forecast_days": 16,
    "nws_hours": 120,             # length of the NWS hourly series
    "time_budget_s": 150,         # hard cap on the models and NWS part of the feed
    # What fell. "location" is the sheet location a station is logged under (None = context only).
    "snotel": [
        {"id": "823", "state": "UT", "name": "Tony Grove Lake", "location": "Tony Grove"},
        {"id": "1098", "state": "UT", "name": "USU Doc Daniel", "location": "Beaver Mountain"},
        {"id": "1114", "state": "UT", "name": "Garden City Summit", "location": None},
    ],
    "snotel_days": 10,            # days back from today (today's start-of-day reading included)
    "acis": [
        {"sid": "USC00425186", "name": "Logan Utah State University", "location": "Logan"},
    ],
    "acis_days": 14,              # observer reports can arrive several days late
    "observed_budget_s": 60,      # separate cap for the observed block, so neither part can starve the other
}

BLENDED_IDS = {"gfs_seamless", "ncep_gfs_seamless"}
_DUR = re.compile(r"P(?:(\d+)D)?(?:T(?:(\d+)H)?(?:(\d+)M)?)?")


class OutOfTime(Exception):
    pass


def _fetch_text(url, ua, timeout=20, accept="application/geo+json, application/ld+json, application/json"):
    req = urllib.request.Request(url, headers={"User-Agent": ua, "Accept": accept})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return r.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as e:
        body = ""
        try:
            body = e.read().decode("utf-8", "replace")[:200]
        except Exception:  # noqa: BLE001
            pass
        raise RuntimeError(f"HTTP {e.code} {body}".strip()) from None


def _fetch(url, ua, timeout=20):
    return json.loads(_fetch_text(url, ua, timeout))


def _r(x, nd=2):
    return None if x is None else round(x, nd)


# ---------------------------------------------------------------- Open-Meteo models

def _col(block, name, model_id):
    """A variable's list, whether or not Open-Meteo suffixed it with the model id."""
    if name in block:
        return block[name]
    return block.get(f"{name}_{model_id}")


def _unit(units, name, model_id):
    return (units.get(name) or units.get(f"{name}_{model_id}") or "").lower()


def _scaled(vals, k):
    return [None if v is None else v * k for v in (vals or [])]


def _hours_in_day(day, tz):
    """24, or 23/25 on the days the clocks change."""
    start = dt.datetime.fromisoformat(day).replace(tzinfo=tz)
    end = (dt.datetime.fromisoformat(day) + dt.timedelta(days=1)).replace(tzinfo=tz)
    utc = dt.timezone.utc  # compare in UTC: subtracting two times in the same zone ignores clock changes
    return round((end.astimezone(utc) - start.astimezone(utc)).total_seconds() / 3600)


def _ratio(temp_f, rule):
    """Snow-to-liquid ratio for a temperature, which is rounded to a whole degree first."""
    t = math.floor(temp_f + 0.5)
    for coldest, ratio in rule:
        if coldest is None or t >= coldest:
            return ratio
    return rule[-1][1]


def _daily(times, vals, dates, tz):
    """({date: total or None}, {date: hours with a number}) for hour-ending values.

    Open-Meteo stamps each hourly amount with the END of its hour, so a calendar date's
    snow is the hours stamped 01:00 that day through 00:00 the next. A total is kept only
    when every one of those hours has a number: a model that stops partway through a day
    (RRFS ends at 84 h) gets no total for that day, instead of a partial one that would be
    logged as a full-day forecast.
    """
    per = {}
    for t, v in zip(times, vals):
        day = (dt.datetime.fromisoformat(t) - dt.timedelta(hours=1)).date().isoformat()
        rec = per.setdefault(day, [0.0, 0])
        if v is not None:
            rec[0] += v
            rec[1] += 1
    totals = {day: (_r(per[day][0]) if day in per and per[day][1] == _hours_in_day(day, tz) else None) for day in dates}
    return totals, {day: per.get(day, [0.0, 0])[1] for day in dates}


def _model_request(model_id, points, tz_name, days, ua):
    params = {
        "latitude": ",".join(f"{p['lat']:.4f}" for p in points),
        "longitude": ",".join(f"{p['lon']:.4f}" for p in points),
        "hourly": "snowfall,precipitation,temperature_2m",
        "daily": "snowfall_sum",
        "forecast_days": days,
        "timezone": tz_name,
        "precipitation_unit": "inch",
        "temperature_unit": "fahrenheit",
        "models": model_id,
    }
    res = _fetch("https://api.open-meteo.com/v1/forecast?" + urllib.parse.urlencode(params, safe=","), ua)
    return res if isinstance(res, list) else [res]


def _model_point(item, model_id, want_hourly, dates, tz, rule=None, flat=7.0, hourly_hours=None, hourly_full=True):
    h, hu = item["hourly"], item.get("hourly_units", {})
    d, du = item.get("daily") or {}, item.get("daily_units", {})
    times = h["time"]
    snow = _scaled(_col(h, "snowfall", model_id), 1 / 2.54 if "cm" in _unit(hu, "snowfall", model_id) else 1.0)
    liquid = _scaled(_col(h, "precipitation", model_id), 1 / 25.4 if "mm" in _unit(hu, "precipitation", model_id) else 1.0)
    temp = list(_col(h, "temperature_2m", model_id) or [])
    if "c" in _unit(hu, "temperature_2m", model_id) and "f" not in _unit(hu, "temperature_2m", model_id):
        temp = [None if v is None else v * 9 / 5 + 32 for v in temp]
    if len(snow) != len(times):
        raise ValueError("hourly snowfall missing or the wrong length")

    raw_in, hours = _daily(times, snow, dates, tz)
    hourly_snow = snow
    if rule:
        # Back out the liquid Open-Meteo started from (its snow / 7), then apply the
        # temperature rule with the model's own temperature for that hour. Using its snow
        # rather than its total precipitation keeps rain out of the conversion.
        temp = temp + [None] * (len(snow) - len(temp))
        ruled = [None if v is None else 0.0 if v == 0 else None if t is None else v / flat * _ratio(t, rule)
                 for v, t in zip(snow, temp)]
        snow_in, hours = _daily(times, ruled, dates, tz)
        hourly_snow = ruled
    else:
        snow_in = raw_in
    wet = [(v, q) for v, q in zip(snow, liquid) if v and q]
    liquid_sum = sum(q for v, q in wet)

    own = _scaled(_col(d, "snowfall_sum", model_id), 1 / 2.54 if "cm" in _unit(du, "snowfall_sum", model_id) else 1.0)
    out = {
        "model_id": model_id,
        "grid_elevation_m": item.get("elevation"),
        "snow_in": snow_in,
        # "temperature rule": snow_in is this model's snow-phase liquid converted with the
        # report's rule. "model's own": snow_in is the snow amount the model itself gives.
        "ratio": "temperature rule" if rule else "model's own",
        "hours_with_data": hours,
        # Snow divided by liquid across this model's snowy hours, as Open-Meteo reports them.
        # About 7 means Open-Meteo's flat conversion; anything else is the model's own.
        "open_meteo_implied_ratio": _r(sum(v for v, q in wet) / liquid_sum, 1) if liquid_sum > 0.02 else None,
        # Open-Meteo's own daily sums, for cross-checking only. They split days an hour
        # earlier than snow_in, and for ECMWF three hours earlier still (its last three
        # hours of each day land in the next day), so log snow_in, not these.
        "open_meteo_daily_in": {day: _r(v) for day, v in zip(d.get("time", []), own) if day in dates},
        "has_data": any(v is not None for v in snow),
    }
    if rule:
        out["snow_in_open_meteo_7to1"] = raw_in   # what Open-Meteo's flat 7:1 gives, for reference
    if want_hourly:
        # Hour-ending values, same convention as Open-Meteo. snow_in here is the same snow the
        # daily snow_in is summed from: the temperature-rule snow for a ruled model, otherwise
        # the model's own. The series stops at the model's last hour or hourly_hours, whichever
        # comes first.
        last = max((i for i, v in enumerate(snow) if v is not None), default=-1)
        n = last + 1 if not hourly_hours else min(last + 1, hourly_hours)
        out["hourly"] = {
            "time": times[:n],
            "snow_in": [_r(v, 3) for v in hourly_snow[:n]],
        }
        if hourly_full:
            out["hourly"]["liquid_in"] = [_r(v, 3) for v in liquid[:n]]
            out["hourly"]["temp_f"] = [_r(v, 1) for v in temp[:n]]
    return out


def _models(cfg, tz_name, tz, dates, ua, check_time, errors):
    """{source: {"model_id": ..., "points": [per-point dict]}} for every source that answered."""
    out = {}
    for source, candidates in cfg["models"].items():
        got, last_err = None, None
        for model_id in candidates:
            # A model can answer with every value empty on one request and full on the
            # next, so an all-empty answer is retried before moving on.
            for attempt in range(3):
                try:
                    check_time()
                    res = _model_request(model_id, cfg["points"], tz_name, cfg["forecast_days"], ua)
                    rule = cfg["ratio_rule"] if source in cfg["ratio_rule_models"] else None
                    pts = [_model_point(item, model_id, source in cfg["hourly_for"], dates, tz,
                                        rule, cfg["open_meteo_ratio"], cfg.get("hourly_hours"),
                                        source in cfg.get("hourly_full", cfg["hourly_for"])) for item in res]
                    if len(pts) != len(cfg["points"]):
                        raise ValueError(f"expected {len(cfg['points'])} points, got {len(pts)}")
                except OutOfTime:
                    raise
                except Exception as e:  # noqa: BLE001
                    last_err = f"{model_id}: {type(e).__name__}: {str(e)[:160]}"
                    break
                if any(p["has_data"] for p in pts):
                    got = (model_id, pts)
                    break
                last_err = f"{model_id}: answered, but every snowfall value was empty"
                time.sleep(3)
            if got:
                break
        if got:
            out[source] = {"model_id": got[0], "points": got[1]}
        else:
            errors.append(f"{source}: no data ({last_err})")
    return out


# ---------------------------------------------------------------- NWS

def _blocks(prop):
    """(start, hours, value) for each entry of an NWS grid property."""
    for v in (prop or {}).get("values", []):
        start_s, _, dur_s = v["validTime"].partition("/")
        m = _DUR.fullmatch(dur_s or "PT1H")
        hours = (int(m.group(1) or 0) * 24 + int(m.group(2) or 0)) if m else 1
        yield dt.datetime.fromisoformat(start_s), max(hours, 1), v.get("value")


def _hourly_map(prop, tz, spread):
    """{local hour: value}. spread=True splits an accumulation evenly over its hours."""
    out = {}
    for start, hours, value in _blocks(prop):
        if value is None:
            continue
        per = value / hours if spread else value
        for k in range(hours):
            out[(start + dt.timedelta(hours=k)).astimezone(tz).replace(minute=0, second=0, microsecond=0)] = per
    return out


def _nws_point(p, now, tz, dates, n_hours, ua, check_time):
    out = {}
    check_time()
    pts = _fetch(f"https://api.weather.gov/points/{p['lat']:.4f},{p['lon']:.4f}", ua)["properties"]

    # The forecasters' text, period by period. The report reads snow amounts from "detailed".
    try:
        check_time()
        fc = _fetch(pts["forecast"], ua)["properties"]
        out["text"] = {
            "updated": fc.get("updateTime") or fc.get("updated"),
            "elevation_m": (fc.get("elevation") or {}).get("value"),
            "periods": [{
                "name": x.get("name"), "start": x.get("startTime"), "end": x.get("endTime"),
                "daytime": x.get("isDaytime"), "short": x.get("shortForecast"),
                "detailed": x.get("detailedForecast"),
            } for x in fc.get("periods", [])],
        }
    except OutOfTime:
        raise
    except Exception as e:  # noqa: BLE001
        out["text_error"] = f"{type(e).__name__}: {str(e)[:160]}"

    # The forecast grid, hour by hour: temperature, liquid and the NWS's own snow amounts.
    try:
        check_time()
        grid = _fetch(pts["forecastGridData"], ua)["properties"]
        temp = _hourly_map(grid.get("temperature"), tz, spread=False)
        if "degc" in ((grid.get("temperature") or {}).get("uom") or "").lower():
            temp = {t: v * 9 / 5 + 32 for t, v in temp.items()}
        qpf = {t: v / 25.4 for t, v in _hourly_map(grid.get("quantitativePrecipitation"), tz, spread=True).items()}
        snow = {t: v / 25.4 for t, v in _hourly_map(grid.get("snowfallAmount"), tz, spread=True).items()}
        start = now.replace(minute=0, second=0, microsecond=0)
        hrs = [start + dt.timedelta(hours=k) for k in range(n_hours)]
        per_day = {}
        for t, v in snow.items():
            rec = per_day.setdefault(t.strftime("%Y-%m-%d"), [0.0, 0])
            rec[0] += v
            rec[1] += 1
        out["grid"] = {
            "updated": grid.get("updateTime"),
            "hourly": {
                "time": [t.strftime("%Y-%m-%dT%H:00") for t in hrs],
                "temp_f": [_r(temp.get(t), 1) for t in hrs],
                "liquid_in": [_r(qpf.get(t), 3) for t in hrs],
                "snow_in": [_r(snow.get(t), 3) for t in hrs],
            },
            # NWS's own snow total per date and how many of its hours the grid covers.
            # Today is always partial (the grid starts now), and the last day usually is.
            "snow_by_day": {d: {"in": _r(per_day[d][0]), "hours": per_day[d][1]} if d in per_day else None
                            for d in dates},
        }
    except OutOfTime:
        raise
    except Exception as e:  # noqa: BLE001
        out["grid_error"] = f"{type(e).__name__}: {str(e)[:160]}"
    return out


# ---------------------------------------------------------------- observed (SNOTEL, ACIS)

_DATE = re.compile(r"\d{4}-\d{2}-\d{2}")


def _num(s):
    try:
        return float((s or "").strip())
    except ValueError:
        return None


def _snotel_parse(text):
    """({date: {"depth_in", "swe_in"}}, station id or None, station name or None) from an
    NRCS report-generator CSV: '#' comment lines, a header row, then one row per date."""
    m = re.search(r"^#\s*SNOTEL\s+(\d+):\s*([^,\n]+)", text, re.M)
    sid, name = (m.group(1), m.group(2).strip()) if m else (None, None)
    days, cols = {}, None
    for line in text.splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        cells = [c.strip() for c in line.split(",")]
        if cols is None:
            head = [c.lower() for c in cells]
            if head[0] != "date":
                raise ValueError(f"unexpected first row: {line[:80]}")
            depth = next((i for i, c in enumerate(head) if "snow depth" in c), None)
            swe = next((i for i, c in enumerate(head) if "snow water equivalent" in c), None)
            if depth is None or swe is None:
                raise ValueError(f"snow depth or snow water column missing: {line[:120]}")
            cols = (depth, swe)
            continue
        if not _DATE.fullmatch(cells[0]):
            continue
        cells += [""] * (max(cols) + 1 - len(cells))
        days[cells[0]] = {"depth_in": _num(cells[cols[0]]), "swe_in": _num(cells[cols[1]])}
    if cols is None:
        raise ValueError("no header row in the response")
    if not days:
        raise ValueError("no data rows in the response")
    return days, sid, name


def _snotel(st, n_days, tz, ua):
    triplet = f"{st['id']}:{st.get('state', 'UT')}:SNTL"
    url = ("https://wcc.sc.egov.usda.gov/reportGenerator/view_csv/customSingleStationReport/daily/"
           f"start_of_period/{triplet}%7Cid=%22%22%7Cname/-{int(n_days)},0/SNWD::value,WTEQ::value")
    out = {"station": triplet, "name": st.get("name"), "location": st.get("location"), "url": url}
    days, sid, name = _snotel_parse(_fetch_text(url, ua, timeout=15, accept="text/csv, text/plain, */*"))
    if sid and sid != str(st["id"]):
        raise ValueError(f"asked for station {st['id']}, the response is for station {sid}")
    have = [d for d, v in days.items() if v["depth_in"] is not None or v["swe_in"] is not None]
    out.update(reported_name=name, fetched_at=dt.datetime.now(tz).isoformat(timespec="minutes"),
               latest_date=max(have) if have else None, days=days)
    return out


def _acis_value(s):
    """Number for an ACIS daily value. T (trace) is 0, M (missing) and S (counted in a later
    multi-day total) are None, and so is a multi-day total itself (a number ending in A)."""
    s = (s or "").strip().upper()
    if s == "T":
        return 0.0
    if not s or s in ("M", "S") or s.endswith("A"):
        return None
    return _num(s)


def _acis_parse(text):
    """({date: {"snow_in", "depth_in", "precip_in", "raw"}}, station name) from ACIS StnData csv
    output for elems=snow,snwd,pcpn: the station name on the first line, then date,snow,snwd,pcpn."""
    lines = [x.strip() for x in text.splitlines() if x.strip()]
    if not lines:
        raise ValueError("empty response")
    name = None if _DATE.match(lines[0]) else lines[0]
    days = {}
    for line in lines[0 if name is None else 1:]:
        cells = [c.strip() for c in line.split(",")]
        if len(cells) < 4 or not _DATE.fullmatch(cells[0]):
            continue
        days[cells[0]] = {"snow_in": _acis_value(cells[1]), "depth_in": _acis_value(cells[2]),
                          "precip_in": _acis_value(cells[3]), "raw": ",".join(cells[1:4])}
    if not days:
        raise ValueError(f"no data rows in the response: {lines[0][:120]}")
    return days, name


def _acis(st, n_days, now, tz, ua):
    params = {"sid": st["sid"], "sdate": (now.date() - dt.timedelta(days=int(n_days))).isoformat(),
              "edate": now.date().isoformat(), "elems": "snow,snwd,pcpn", "output": "csv"}
    url = "https://data.rcc-acis.org/StnData?" + urllib.parse.urlencode(params, safe=",")
    out = {"sid": st["sid"], "name": st.get("name"), "location": st.get("location"), "url": url}
    days, name = _acis_parse(_fetch_text(url, ua, timeout=15, accept="text/csv, text/plain, */*"))
    have = [d for d, v in days.items() if v["snow_in"] is not None]
    out.update(reported_name=name, fetched_at=dt.datetime.now(tz).isoformat(timespec="minutes"),
               latest_snow_date=max(have) if have else None, days=days)
    return out


def _observed(cfg, now, tz, ua, errors):
    """SNOTEL keyed by station id and ACIS keyed by station sid. A station that fails keeps its
    entry, with "error" in place of "days", so a reader can tell 'not fetched' from 'no snow'."""
    deadline = time.monotonic() + cfg["observed_budget_s"]
    out = {"snotel": {}, "acis": {}}
    jobs = [("snotel", str(st["id"]), f"SNOTEL {st['id']}", lambda st=st: _snotel(st, cfg["snotel_days"], tz, ua))
            for st in cfg["snotel"]]
    jobs += [("acis", st["sid"], f"ACIS {st['sid']}", lambda st=st: _acis(st, cfg["acis_days"], now, tz, ua))
             for st in cfg["acis"]]
    for kind, key, label, job in jobs:
        if time.monotonic() > deadline:
            out[kind][key] = {"error": "skipped: the observed block's time budget ran out"}
            errors.append(f"{label}: skipped, the observed block's {cfg['observed_budget_s']} s time budget ran out")
            continue
        try:
            out[kind][key] = job()
        except Exception as e:  # noqa: BLE001
            out[kind][key] = {"error": f"{type(e).__name__}: {str(e)[:160]}"}
            errors.append(f"{label}: {type(e).__name__}: {str(e)[:160]}")
    return out


# ---------------------------------------------------------------- build

def build(config, now, ua):
    cfg = {**DEFAULTS, **(config.get("scorecard") or {})}
    tz_name = config.get("timezone", "America/Denver")
    tz = ZoneInfo(tz_name)
    deadline = time.monotonic() + cfg["time_budget_s"]
    errors = []

    def check_time():
        if time.monotonic() > deadline:
            raise OutOfTime()

    dates = [(now.date() + dt.timedelta(days=i)).isoformat() for i in range(cfg["forecast_days"] - 1)]
    locations = {p["name"]: {"lat": p["lat"], "lon": p["lon"], "models": {}, "nws": None} for p in cfg["points"]}
    model_ids = {}

    try:
        for source, res in _models(cfg, tz_name, tz, dates, ua, check_time, errors).items():
            model_ids[source] = res["model_id"]
            for p, point in zip(cfg["points"], res["points"]):
                point.pop("has_data", None)
                locations[p["name"]]["models"][source] = point
        for p in cfg["points"]:
            try:
                locations[p["name"]]["nws"] = _nws_point(p, now, tz, dates, cfg["nws_hours"], ua, check_time)
            except OutOfTime:
                raise
            except Exception as e:  # noqa: BLE001
                errors.append(f"NWS @ {p['name']}: {type(e).__name__}: {str(e)[:160]}")
    except OutOfTime:
        errors.append(f"Stopped early: the feed's {cfg['time_budget_s']} s time budget ran out")

    observed = _observed(cfg, now, tz, ua, errors)

    bands, warmer = [], None
    for coldest, ratio in cfg["ratio_rule"]:
        if warmer is None:
            bands.append(f"{ratio}:1 at {coldest}F and warmer")
        elif coldest is None:
            bands.append(f"{ratio}:1 at {warmer - 1}F and colder")
        else:
            bands.append(f"{ratio}:1 at {coldest} to {warmer - 1}F")
        warmer = coldest
    ruled = [m for m in cfg["ratio_rule_models"] if m in model_ids]
    own = [m for m in model_ids if m not in ruled]
    notes = [
        "snow_in is inches of new snow per local calendar date (midnight to midnight), summed from "
        "Open-Meteo's hourly values at the point's real elevation (no elevation override).",
        "A date is null when the model has no number for every hour of that date. Null means "
        "'no forecast', never zero.",
        f"Ratio, {', '.join(ruled)}: Open-Meteo converts these models' snow-phase liquid at a flat "
        f"{cfg['open_meteo_ratio']:g}:1. snow_in converts that liquid again, hour by hour, with the "
        f"report's temperature rule ({', '.join(bands)}), using the model's own temperature. "
        "snow_in_open_meteo_7to1 keeps Open-Meteo's number.",
        f"Ratio, {', '.join(own)}: snow_in is the snow amount the model itself publishes, unchanged.",
        "Model hourly series: each value is the total for the hour ENDING at its time. "
        "NWS grid hourly series: each value is for the hour STARTING at its time.",
        "Model hourly snow_in is the same snow the daily snow_in is summed from (temperature-rule "
        f"snow for {', '.join(ruled)}; the model's own for {', '.join(own)}), for up to "
        f"{cfg.get('hourly_hours')} hours.",
        "observed.snotel: NRCS start-of-day snow depth and snow water equivalent, inches, by station "
        "id. A date's reading is taken at the start of that date, so the snow that fell on a date is "
        "the next date's reading minus its own. null means the station has no value for that date yet.",
        "observed.acis: the cooperative observer's daily snowfall, snow depth and precipitation, "
        "inches, by station id. raw keeps ACIS's own values: M is missing (null here), T is a trace "
        "(0 here), S and a number ending in A are parts of a multi-day total (null here).",
        "Each observed station carries fetched_at. A station that could not be read has error and no days.",
    ]
    if model_ids.get("GFS") in BLENDED_IDS:
        notes.append("GFS fell back to gfs_seamless, which blends RRFS into the first few days. "
                     "Treat GFS and RRFS as the same forecast for those days.")
    return {
        "generated_at": now.isoformat(timespec="minutes"),
        "generated_utc": now.astimezone(dt.timezone.utc).strftime("%Y-%m-%dT%H:%MZ"),
        "timezone": tz_name,
        "dates": dates,
        "model_ids": model_ids,
        "locations": locations,
        "observed": observed,
        "notes": notes,
        "errors": errors,
    }


if __name__ == "__main__":
    # Manual check: python scripts/scorecard_feed.py
    from pathlib import Path
    conf = json.loads((Path(__file__).resolve().parent.parent / "config.json").read_text())
    zone = ZoneInfo(conf.get("timezone", "America/Denver"))
    agent = f"PowderDesk/1.0 (personal snow dashboard; {conf.get('contact_email', 'unknown')})"
    feed = build(conf, dt.datetime.now(zone), agent)
    print(json.dumps({k: feed[k] for k in ("generated_at", "model_ids", "errors")}, indent=1))
    for name, loc in feed["locations"].items():
        for source, m in loc["models"].items():
            print(f"{name:16} {source:6}", [m["snow_in"].get(d) for d in feed["dates"]],
                  "hourly:", len((m.get("hourly") or {}).get("time", [])))
    for kind, stations in feed["observed"].items():
        for key, st in stations.items():
            print(f"{kind:7} {key:12}", st.get("error") or
                  f"{st.get('reported_name')}, {len(st['days'])} days, fetched {st['fetched_at']}")
