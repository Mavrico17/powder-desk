# Bear River Range snow report scripts

Two scripts for the daily Bear River Range snow report. The daily scheduled task downloads both, runs the row builder first and the chart script second.

- `scorecard_rows.py` builds the day's rows for the Scorecard sheet (Forecast log and Observed) and the chart inputs, the same way every day. It never touches the sheet: the run checks the rows and writes them.
- `bear_river_charts.py` draws the two charts:
  - **14-day chart**: two panels on one scale, days 1–7 and days 8–14. One bar per location per day (Logan, Tony Grove, Beaver Mtn), the scorecard-weighted mean of the sources, with low–high whiskers across every source. Each week is headed by a confidence level.
  - **Hourly chart**: NWS hourly snow bars on top; running totals below, with every source as a thin dashed line and a thick weighted mean per location.

The **Blend** logged to the sheet is the 14-day chart's bar for days 1–7: `scorecard_rows.py` calls the chart script's own weighted mean, so the number on the chart is the number that gets scored.

## Run

```
python3 scorecard_rows.py --feed /tmp/powder.json --readings readings.json --out /tmp/rows
python3 bear_river_charts.py --feed /tmp/powder.json --inputs /tmp/rows/chart_inputs.json --out /tmp/charts
```

Both need `numpy` and `matplotlib` and must sit in the same folder. `--feed` is `docs/data.json` from this repo.

`scorecard_rows.py` writes to its `--out` folder:

| File | What it is |
|---|---|
| `rows.json` | `forecast_log` and `observed`, each with `range` (the exact range to write), `count` and `rows`; `observed.cell_updates` (single cells to set in recent rows); `blend`; and three lists to read before writing: `held`, `warnings`, `data_gaps`. |
| `rows.txt` | The same rows as a table, for reading through. |
| `chart_inputs.json` | The inputs for `bear_river_charts.py`. |

`bear_river_charts.py` writes `Bear River 14-day <date>.png`, `Bear River hourly <date>.png` and `summary.json` (the numbers behind both charts). Under `fourteen_day`: `daily_mean` (14 values per location), `totals` and `totals_have_unknowns` (each split into `days_1_7` and `days_8_14`), `confidence` (per week: `label`, `level`, and `by_location` with the sources, their totals and the spread), `sources_by_day` and `left_out_by_day` (14 entries each). Under `hourly`: the window, mean totals, source totals, weights and peak hours.

If the feed is missing, unreadable or more than 12 hours old, no model rows are built and the charts use OpenSnow and Snow-Forecast (plus NWS, if the run supplies `nws_hourly`).

## The weighted mean and the trim

Per location, every source with a number for a day is averaged with weight = 1/(3-day average miss + 0.5), from the Scorecard. A source with no 3-day miss of its own gets the median weight of the ones that have one (1 if none has).

**Trim:** when five or more sources have a number for a day, the highest and the lowest of the sources *with no 3-day record of their own* are left out of the mean, provided at least three such sources report. A source with a record (today NWS everywhere, OpenSnow and Snow-Forecast at Beaver) is never dropped. As each model earns its own 3-day record it stops being a candidate, so the trim fades out without anyone switching it off. The hourly chart applies the same rule hour by hour to the running totals. Whiskers still span every source. `"trim_unscored": false` in the inputs turns it off.

## Days 8–14 and the confidence labels

Days 1–7 are the Blend, unchanged. Days 8–14 use the same weights (and the same trim) on whichever feed models have a number for the day: GFS and ECMWF reach all of week 2, GEM and NBM its first days, ICON at most day 8. NWS hourly, RRFS, OpenSnow and Snow-Forecast don't reach, and a day no source reaches is drawn as `?`, never 0. Week 2 is not logged to the sheet and not scored.

Each week gets one confidence label, **High**, **Medium** or **Low**, from a fixed rule so it means the same thing every day:

1. Take the sources that have a number for every day of the week and add up each one's week.
2. Spread = their weighted standard deviation (scorecard weights) ÷ their weighted mean. The mean counts as at least 3 in, so a dry week isn't judged on tenths of an inch.
3. Days 1–7 start at High and days 8–14 at Medium, because only the global models reach that far. A spread up to 25% costs nothing, up to 60% one level, wider two. Low is the floor.
4. Fewer than two sources for the whole week: Low. No numbers at all: no label.

The chart shows the lower of Tony Grove and Beaver Mountain; Logan's own level is in `summary.json`. The thresholds are `CONF_START`, `CONF_AGREE` and `CONF_FLOOR_IN` at the top of the script.

## readings.json (for scorecard_rows.py)

What the run read that the feed can't carry. Paste the sheet ranges exactly as the Sheets tool returns them.

| Key | What it is |
|---|---|
| `run_date` | `YYYY-MM-DD`, Mountain Time. Day 1. |
| `scorecard_values` | The `values` array of `'Scorecard'!A1:M73`. The script reads the status rows (latest run date, last filled rows, latest observed dates, the two checks) and every 3-day average miss from it. |
| `observed_tail` | `{"first_row": N, "values": [...]}`: the last 30 or so rows of `'Observed'!A:I` and the sheet row number of the first one. Used to avoid duplicates, fill empty G cells and correct revised SNOTEL readings in rows from the last 7 days. |
| `forecast_log_today` | Only when the Scorecard's latest run date is already today: `{"values": [...]}` with today's Forecast log rows (columns A to K). Then only model rows that are missing get built, marked "Added later the same day". Without it the script refuses, so nothing is logged twice. |
| `opensnow` | Beaver only. `{"read_at": "7:05 am Dec 10", "days": [{date, day: [low, high], night: [low, high]}], "note": "..."}` from skithebeav.com. `null` for a period the page doesn't show. |
| `snow_forecast` | Beaver only. `{"read_at": ..., "days": [{date, am_cm, pm_cm, night_cm}], "note": "..."}` from snow-forecast.com (dash = 0, missing period = `null`). |
| `uac` | Optional. `{"days": {"YYYY-MM-DD": inches}, "note": "..."}` when the UAC forecast states amounts for specific days. Logged for Tony Grove; not part of the Blend. |
| `beaver_reported` | Optional. `{"YYYY-MM-DD": {"in": 3, "source": "Beaver Mountain 24-hour report, read 7:05 am Dec 11"}}`: reported (never estimated) new snow for the date it fell. |
| `logan_reported` | Optional. Same shape, for a Logan measurement from a fallback (CoCoRaHS, NWS PNS) when the feed's ACIS data has none. |
| `beaver_note`, `tony_grove_note`, `logan_note` | Optional text added to the Notes of that location's new Observed rows. |
| `snotel_manual` | Optional. `{"823": {"YYYY-MM-DD": {"depth_in": 24, "swe_in": 5.2}}}`: readings taken by hand when the feed is missing them. They fill gaps; they never override the feed. |
| `nws_page` | Optional. `{location: {"updated": ISO time, "periods": [{name, start, daytime, detailed}]}}` when the run read an NWS point forecast newer than the feed's copy. |
| `nws_hourly`, `trim_unscored`, `beaver_sites_read` | Optional. Passed through to the chart inputs. |
| `now` | Optional. `YYYY-MM-DDTHH:MM` Mountain Time, for the feed's age. Defaults to the clock. |

### What the row builder does

- **Models** (GFS, ECMWF, ICON, GEM, NBM, RRFS): the feed's `snow_in` per date, to 0.1, `null` as an empty cell.
- **NWS**: the Detailed Forecast text, period by period. A range is its midpoint; "less than one inch" 0.5; "less than a half inch" 0.2; "around an inch" 1; "little or no snow accumulation" 0; a period that doesn't mention snow 0 ("Snow level 6500 feet" is about rain and doesn't count); a period that mentions snow with no amount is unknown. A day is its daytime period plus the night after it, and one unknown half leaves the day empty. The Notes cell lists how each period was read.
- **OpenSnow, Snow-Forecast**: day plus following night midpoints; AM plus PM plus night in cm ÷ 2.54. The Notes cell keeps the per-period values.
- **Blend**: the chart's weighted mean, with the weights and the sources the trim left out in Notes.
- **Observed**, one row per date after each location's latest observed date, up to yesterday (at most 9):
  - Tony Grove and Beaver: start-of-day depth and snow water for the date and the next date, from `scorecard.observed.snotel` (823 and 1098). Garden City Summit (1114) goes in Beaver's Notes.
  - Logan: the cooperative observer's snowfall from `scorecard.observed.acis`, once the station name checks out. T is 0, M is empty.
  - **Held rows:** when today's start-of-day SNOTEL reading isn't in the feed yet, yesterday's row for that station is held for the next run instead of being logged with cells that can never be filled. Beaver's row still goes in if it has a reported new-snow number.
  - **Recent rows:** an empty G is filled when a measurement has arrived, and a logged SNOTEL reading is corrected when the station's value has since moved by 1 in of depth or 0.2 in of snow water (a 0.1 in snow water wobble is left alone). Each change adds a dated line to Notes.
- Anything it won't decide lands in `warnings` (for example a logged Logan value that disagrees with ACIS). It never changes a forecast row or deletes anything.

## inputs.json (for bear_river_charts.py)

`scorecard_rows.py` writes this as `chart_inputs.json`. `example_inputs.json` is the Dec 9, 2026 run.

| Key | What it is |
|---|---|
| `run_date` | `YYYY-MM-DD`, Mountain Time. Day 1 of the 14-day chart. |
| `scorecard_3day_miss` | `{location: {source: 3-day average miss}}` from the Scorecard tab, every source with a number (rated or not). |
| `opensnow.days`, `snow_forecast.days` | As in the readings above. |
| `beaver_sites_read` | Optional. When OpenSnow and Snow-Forecast were read, e.g. `"7 AM"`, for the footer. |
| `nws_hourly` | Optional. `{location: {issued, time[], temp_f[], liquid_in[]}}` from the NWS hourly tables (times = start of hour, Mountain Time). Locations left out use the feed's `nws.grid.hourly`. |
| `feed_stale` | Optional. `true` to ignore the feed's models and NWS grid. |
| `trim_unscored` | Optional. `false` turns the trim off. |

## Look (keep in sync with the scheduled task)

- Location colors: Beaver Mtn red `#d63031`, Tony Grove blue `#257de0`, Logan dark gray `#3d3d3d`; bars at alpha 0.75.
- Source lines: Beaver on the hot end, Tony Grove on the cold end (see `COL`). Dashed, linewidth 1.0, alpha 0.4. Weighted means solid, linewidth 4.
- NWS snow = hourly liquid × ratio: 10:1 at 31F+, 12:1 at 28–30F, 14:1 at 24–27F, 16:1 at 23F and colder.
- GFS, ECMWF, ICON, GEM and NBM are drawn hour by hour from the feed's hourly snow, like RRFS. With an older feed that only has their daily totals, they fall back to straight lines from midnight to midnight, starting at the first midnight in the window.

## Tests

`python3 charts/test_charts.py` checks both scripts against the saved feeds in `charts/tests/`. With the trim off, `example_inputs.json` on the Dec 9 feed must keep giving 6.0 / 19.9 / 14.7 for days 1–7 of the 14-day chart (Logan / Tony Grove / Beaver) and 6.2 / 10.7 / 2.5 for the hourly means (Beaver / Tony Grove / Logan).
