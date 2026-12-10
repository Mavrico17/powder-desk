# Bear River Range snow charts

`bear_river_charts.py` draws the two charts for the daily Bear River Range snow report:

- **7-day chart**: one bar per location per day (Logan, Tony Grove, Beaver Mtn), the scorecard-weighted mean of every source, with low–high whiskers across sources.
- **Hourly chart**: NWS hourly snow bars on top; running totals below, with every source as a thin dashed line and a thick weighted mean per location.

The daily scheduled task downloads this script, writes a small `inputs.json`, and runs it.

## Run

```
python3 bear_river_charts.py --feed /tmp/powder.json --inputs inputs.json --out OUTDIR
```

Writes `Bear River 7-day <date>.png`, `Bear River hourly <date>.png` and `summary.json` (the numbers behind both charts: daily means, totals, whisker sources, hourly window, mean totals, weights, peak hours) to `OUTDIR`. Needs `numpy` and `matplotlib`.

`--feed` is `docs/data.json` from this repo. If it's missing or unreadable, or `inputs.json` sets `"feed_stale": true`, the charts use NWS, OpenSnow and Snow-Forecast only.

## inputs.json

See `example_inputs.json` (the Dec 9, 2026 run).

| Key | What it is |
|---|---|
| `run_date` | `YYYY-MM-DD`, Mountain Time. Day 1 of the 7-day chart. |
| `scorecard_3day_miss` | `{location: {source: 3-day average miss}}` from the Scorecard tab, every source with a number (rated or not). Weight = 1/(miss + 0.5); sources without a number get the median weight at that location (1 if none has a number). |
| `opensnow.days` | Beaver only. `[{date, day: [low, high], night: [low, high]}]` from skithebeav.com. Use `null` for a period the page doesn't show. |
| `snow_forecast.days` | Beaver only. `[{date, am_cm, pm_cm, night_cm}]` from snow-forecast.com (dash = 0, missing period = `null`). |
| `beaver_sites_read` | Optional. When OpenSnow and Snow-Forecast were read, e.g. `"7 AM"`, for the footer. |
| `nws_hourly` | Optional. `{location: {issued, time[], temp_f[], liquid_in[]}}` from the NWS hourly tables (times = start of hour, Mountain Time). Locations left out use the feed's `nws.grid.hourly`. |
| `feed_stale` | Optional. `true` to ignore the feed's models and NWS grid. |

## Look (keep in sync with the scheduled task)

- Location colors: Beaver Mtn red `#d63031`, Tony Grove blue `#257de0`, Logan dark gray `#3d3d3d`; bars at alpha 0.75.
- Source lines: Beaver on the hot end, Tony Grove on the cold end (see `COL`). Dashed, linewidth 1.0, alpha 0.4. Weighted means solid, linewidth 4.
- NWS snow = hourly liquid × ratio: 10:1 at 31F+, 12:1 at 28–30F, 14:1 at 24–27F, 16:1 at 23F and colder.
- GFS, ECMWF, ICON, GEM, NBM have daily totals only, so on the hourly chart they are straight lines from midnight to midnight, starting at the first midnight in the window.
