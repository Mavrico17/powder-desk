#!/usr/bin/env python3
"""Offline checks for scorecard_feed.py. No network: python scripts/test_scorecard_feed.py"""
import datetime as dt
from zoneinfo import ZoneInfo

import scorecard_feed as sf

TZ = ZoneInfo("America/Denver")

SNOTEL = """#------------------------------------------------- WARNING --------------------------------------------
# The data you have obtained from this automated Natural Resources Conservation Service
# database are subject to revision regardless of indicated Quality Assurance level.
#
# SNOTEL 823: Tony Grove Lake, UT
#
# Reporting Frequency: Daily; Date Range: 2026-11-30 to 2026-12-10
#
Date,Snow Depth (in) Start of Day Values,Snow Water Equivalent (in) Start of Day Values
2026-12-04,17,3.8
2026-12-05,29,5.3
2026-12-06,29,5.3
2026-12-09,25,5.2
2026-12-10,,
"""

ACIS = """LOGAN UTAH ST U
2026-12-02,0.0,0,T
2026-12-04,0.0,0,0.05
2026-12-05,3.5,4,0.95
2026-12-06,2.0,6,0.20
2026-12-07,S,M,S
2026-12-08,1.5A,5,0.30A
2026-12-09,M,M,M
"""


def test_snotel():
    days, sid, name = sf._snotel_parse(SNOTEL)
    assert (sid, name) == ("823", "Tony Grove Lake"), (sid, name)
    assert days["2026-12-05"] == {"depth_in": 29.0, "swe_in": 5.3}
    assert days["2026-12-10"] == {"depth_in": None, "swe_in": None}    # not posted yet: null, never 0
    assert len(days) == 5
    for bad in ("", "# only comments\n", "<html>Service unavailable</html>"):
        try:
            sf._snotel_parse(bad)
        except ValueError:
            continue
        raise AssertionError(f"accepted a bad response: {bad!r}")


def test_acis():
    days, name = sf._acis_parse(ACIS)
    assert name == "LOGAN UTAH ST U"
    assert days["2026-12-05"] == {"snow_in": 3.5, "depth_in": 4.0, "precip_in": 0.95, "raw": "3.5,4,0.95"}
    assert days["2026-12-02"]["precip_in"] == 0.0 and days["2026-12-02"]["raw"] == "0.0,0,T"   # trace = 0
    assert days["2026-12-07"]["snow_in"] is None                       # S: part of a later total
    assert days["2026-12-08"]["snow_in"] is None                       # 1.5A: a multi-day total, not a day
    assert days["2026-12-08"]["depth_in"] == 5.0
    assert days["2026-12-09"] == {"snow_in": None, "depth_in": None, "precip_in": None, "raw": "M,M,M"}
    for bad in ("", '{"error":"no data available"}'):
        try:
            sf._acis_parse(bad)
        except ValueError:
            continue
        raise AssertionError(f"accepted a bad response: {bad!r}")


def _item(hours, snow_cm, temp_f):
    start = dt.datetime(2026, 12, 10)
    return {
        "elevation": 2500,
        "hourly_units": {"snowfall": "cm", "precipitation": "inch", "temperature_2m": "°F"},
        "hourly": {"time": [(start + dt.timedelta(hours=k)).strftime("%Y-%m-%dT%H:%M") for k in range(hours)],
                   "snowfall": snow_cm, "precipitation": [0.01] * hours, "temperature_2m": temp_f},
        "daily_units": {"snowfall_sum": "cm"},
        "daily": {"time": ["2026-12-10", "2026-12-11"], "snowfall_sum": [1.0, 2.0]},
    }


def test_model_hourly():
    dates = ["2026-12-10", "2026-12-11"]
    hours = 72
    snow = [0.7 if 20 <= k < 40 else 0.0 for k in range(hours)]         # cm per hour, Open-Meteo's 7:1
    temp = [33.0 if k < 30 else 20.0 for k in range(hours)]             # 10:1 hours, then 16:1 hours
    rule = sf.DEFAULTS["ratio_rule"]

    ruled = sf._model_point(_item(hours, snow, temp), "gfs_global", True, dates, TZ, rule, 7.0, 49, False)
    h = ruled["hourly"]
    assert set(h) == {"time", "snow_in"} and len(h["time"]) == len(h["snow_in"]) == 49
    # A date's snow is the hours stamped 01:00 that day through 00:00 the next: the hourly
    # series must add up to the daily number it sits beside.
    day1 = sum(v for t, v in zip(h["time"], h["snow_in"]) if "2026-12-10T01:00" <= t <= "2026-12-11T00:00")
    assert abs(day1 - ruled["snow_in"]["2026-12-10"]) < 0.01, (day1, ruled["snow_in"])
    assert abs(h["snow_in"][20] - 0.7 / 2.54 / 7 * 10) < 0.001          # 33F: 10:1
    assert abs(h["snow_in"][35] - 0.7 / 2.54 / 7 * 16) < 0.001          # 20F: 16:1
    assert ruled["snow_in"]["2026-12-10"] > ruled["snow_in_open_meteo_7to1"]["2026-12-10"]

    own = sf._model_point(_item(hours, snow, temp), "ncep_rrfs_conus", True, dates, TZ, None, 7.0, 169, True)
    assert set(own["hourly"]) == {"time", "snow_in", "liquid_in", "temp_f"} and len(own["hourly"]["time"]) == hours
    assert abs(own["hourly"]["snow_in"][20] - 0.7 / 2.54) < 0.001       # the model's own snow, unchanged

    daily_only = sf._model_point(_item(hours, snow, temp), "x", False, dates, TZ, rule, 7.0, 169, False)
    assert "hourly" not in daily_only


def test_observed_keeps_failures_visible():
    def boom(*a, **k):
        raise RuntimeError("HTTP 503")
    keep = sf._fetch_text
    sf._fetch_text = boom
    try:
        errors = []
        out = sf._observed(sf.DEFAULTS, dt.datetime(2026, 12, 10, 6, 30, tzinfo=TZ), TZ, "test", errors)
    finally:
        sf._fetch_text = keep
    assert set(out["snotel"]) == {"823", "1098", "1114"} and set(out["acis"]) == {"USC00425186"}
    assert all("error" in st and "days" not in st for kind in out.values() for st in kind.values())
    assert len(errors) == 4


if __name__ == "__main__":
    for name, fn in list(globals().items()):
        if name.startswith("test_"):
            fn()
            print("ok", name)
