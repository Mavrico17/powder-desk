#!/usr/bin/env python3
"""Checks for bear_river_charts.py and scorecard_rows.py against saved feeds.

  python3 charts/test_charts.py

Fixtures in charts/tests/:
- feed_2026-12-09.json: the feed built 1:57 pm Dec 9 (daily model totals only). With the trim
  off, example_inputs.json on this feed must keep giving the Dec 9 numbers.
- feed_2026-12-10_hourly.json: a feed built 9:51 am Dec 10 with hourly model snow and the
  observed block.
- inputs_2026-12-10.json, readings_2026-12-10.json: the Dec 10 chart inputs and run readings
  (sheet status as it stood before that morning's run).
Both feeds were built when the feed carried 8 dates, so they also check that an older or
shorter feed still draws: week 2 shows what it has and "?" for the rest.
- feed_2026-12-14_14day.json, inputs_2026-12-14.json: the first feed with 15 dates (built
  11:05 am Dec 14, model hourly series removed to keep it small) and that morning's inputs.
"""
import copy, datetime as dt, json, os, sys, tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import bear_river_charts as bc
import scorecard_rows as sr

T = lambda name: os.path.join(HERE, 'tests', name)
load = lambda path: json.load(open(path))
FEED9, FEED10 = load(T('feed_2026-12-09.json')), load(T('feed_2026-12-10_hourly.json'))
EX, IN10, READ10 = load(os.path.join(HERE, 'example_inputs.json')), load(T('inputs_2026-12-10.json')), load(T('readings_2026-12-10.json'))
FEED14, IN14 = load(T('feed_2026-12-14_14day.json')), load(T('inputs_2026-12-14.json'))
L3 = ('Logan', 'Tony Grove', 'Beaver Mountain')


def charts(feed, inputs):
    D = bc.Data(feed, inputs)
    with tempfile.TemporaryDirectory() as tmp:
        return D, bc.fourteen_day(D, os.path.join(tmp, '14.png')), bc.hourly(D, os.path.join(tmp, 'h.png'))


def week1(res):
    """Days 1-7 of a fourteen_day() result: the numbers the old 7-day chart gave, and the Blend."""
    return {'totals': res['totals']['days_1_7'], 'daily_mean': {L: v[:7] for L, v in res['daily_mean'].items()},
            'left_out_by_day': {L: v[:7] for L, v in res['left_out_by_day'].items()}}


def test_dec9_baseline_without_trim():
    _, res, hourly = charts(FEED9, {**EX, 'trim_unscored': False})
    seven = week1(res)
    assert seven['totals'] == {'Logan': 6.0, 'Tony Grove': 19.9, 'Beaver Mountain': 14.7}, seven['totals']
    assert hourly['mean_totals'] == {'Beaver Mountain': 6.2, 'Tony Grove': 10.7, 'Logan': 2.5}, hourly['mean_totals']
    assert not any(c for L in L3 for c in seven['left_out_by_day'][L])
    assert hourly['model_lines'] == {'hourly': [], 'daily_totals': ['GFS', 'ECMWF', 'ICON', 'GEM', 'NBM']}


def test_dec9_with_trim():
    D, res, hourly = charts(FEED9, EX)
    seven = week1(res)
    assert seven['totals'] == {'Logan': 5.6, 'Tony Grove': 17.3, 'Beaver Mountain': 14.6}, seven['totals']
    assert hourly['mean_totals'] == {'Beaver Mountain': 6.2, 'Tony Grove': 8.7, 'Logan': 2.5}, hourly['mean_totals']
    for L in L3:
        scored = set(D.sources(L)) - set(D.unscored(L))
        assert 'NWS' in scored
        for cut in seven['left_out_by_day'][L] + [hourly['left_out_at_end'][L]]:
            assert len(cut) in (0, 2) and not scored & set(cut), (L, cut)     # a source with a record is never dropped
    assert 'OpenSnow' not in D.unscored('Beaver Mountain') and 'Snow-Forecast' not in D.unscored('Beaver Mountain')


def test_trim_rule():
    D = bc.Data(FEED9, EX)
    un = ['RRFS', 'GFS', 'ECMWF', 'ICON']
    v = {'NWS': 9.0, 'RRFS': 1.0, 'GFS': 5.0, 'ECMWF': 2.0, 'ICON': 3.0}
    assert D.dropped('Logan', v, un) == {'RRFS', 'GFS'}                      # NWS is highest but has a record
    assert D.dropped('Logan', {k: v[k] for k in ('NWS', 'RRFS', 'GFS', 'ECMWF')}, un) == set()   # fewer than 5 sources
    assert D.dropped('Logan', v, ['RRFS', 'GFS']) == set()                   # fewer than 3 unscored
    assert len(D.dropped('Logan', {k: 0.0 for k in v}, un)) == 2             # a tie still drops two different sources
    off = bc.Data(FEED9, {**EX, 'trim_unscored': False})
    assert off.dropped('Logan', v, un) == set()


def test_hourly_model_curves():
    _, res, hourly = charts(FEED10, IN10)
    seven = week1(res)
    assert hourly['model_lines'] == {'hourly': ['GFS', 'ECMWF', 'ICON', 'GEM', 'NBM'], 'daily_totals': []}
    assert seven['totals'] == {'Logan': 3.0, 'Tony Grove': 11.5, 'Beaver Mountain': 9.3}, seven['totals']
    assert hourly['mean_totals'] == {'Beaver Mountain': 5.3, 'Tony Grove': 7.8, 'Logan': 1.7}, hourly['mean_totals']
    assert 'GEM' in hourly['left_out_at_end']['Tony Grove']                  # 28.5 in against 4 to 13 from the rest


def synthetic(week1_totals, week2_totals, **per_location):
    """A feed in which each model gives the listed total for each week (spread evenly over its
    7 days; None = no numbers that week) at every location. per_location overrides one place."""
    run = dt.date(2026, 12, 14); days = [(run + dt.timedelta(i)).isoformat() for i in range(14)]
    def models(weeks):
        return {m: {'ratio': "model's own", 'snow_in': {d: (None if weeks[i // 7].get(m) is None else weeks[i // 7][m] / 7)
                                                         for i, d in enumerate(days)}} for m in bc.MODELS}
    locs = {L: {'models': models(per_location.get(L.split()[0].lower(), (week1_totals, week2_totals))), 'nws': {}} for L in L3}
    return {'scorecard': {'generated_at': '2026-12-14T07:00-07:00', 'dates': days, 'locations': locs}}


def test_fourteen_day_keeps_the_blend_and_adds_week_two():
    D, res, _ = charts(FEED10, IN10)
    for L in L3:
        blend = [None if v is None else round(v, 1) for v in D.wmean_daily(L)]
        assert res['daily_mean'][L][:7] == blend, L                  # days 1-7 are the logged Blend, unchanged
        assert len(res['daily_mean'][L]) == 14 and len(res['sources_by_day'][L]['GFS']) == 14
    # this feed stops at day 8: one day of week 2 has numbers, the rest are unknown, never 0
    assert res['daily_mean']['Tony Grove'][7] is not None and res['daily_mean']['Tony Grove'][8:] == [None] * 6
    assert all(res['totals_have_unknowns']['days_8_14'].values())
    assert res['confidence']['days_8_14']['label'] == 'Low'           # numbers for one day, no source for the whole week
    assert set(res['sources_by_day']['Beaver Mountain']) >= {'NWS', 'OpenSnow', 'Snow-Forecast'}
    assert all(v is None for s in ('NWS', 'RRFS', 'OpenSnow', 'Snow-Forecast') for v in res['sources_by_day']['Beaver Mountain'][s][7:])


def test_fourteen_days_from_a_15_date_feed():
    D, res, _ = charts(FEED14, IN14)
    assert res['totals'] == {'days_1_7': {'Logan': 1.9, 'Tony Grove': 12.0, 'Beaver Mountain': 9.0},
                             'days_8_14': {'Logan': 8.4, 'Tony Grove': 13.8, 'Beaver Mountain': 13.2}}, res['totals']
    assert not any(v for wk in res['totals_have_unknowns'].values() for v in wk.values())      # every one of the 14 days has a bar
    S = res['sources_by_day']['Tony Grove']
    reach = {s: max(i + 1 for i, v in enumerate(vals) if v is not None) for s, vals in S.items()}
    assert reach == {'NWS': 5, 'RRFS': 3, 'GFS': 14, 'ECMWF': 14, 'ICON': 7, 'GEM': 10, 'NBM': 11}, reach
    c1, c2 = res['confidence']['days_1_7'], res['confidence']['days_8_14']
    assert (c1['label'], c2['label']) == ('Medium', 'Low')
    assert c1['by_location']['Beaver Mountain']['sources'] == ['GFS', 'ECMWF', 'ICON', 'GEM', 'NBM']
    assert c2['by_location']['Beaver Mountain']['sources'] == ['GFS', 'ECMWF']                 # only these cover all of days 8-14
    assert (c2['by_location']['Tony Grove']['label'], c2['by_location']['Beaver Mountain']['label']) == ('Medium', 'Low')
    for L in L3:                                                                                # week 1 is still the Blend
        assert res['daily_mean'][L][:7] == [round(v, 1) for v in D.wmean_daily(L)]


def test_confidence_rule():
    run = {'run_date': '2026-12-14'}
    agree = {'GFS': 10, 'ECMWF': 11, 'ICON': 9, 'GEM': 10, 'NBM': 10}
    D = bc.Data(synthetic(agree, agree), run)
    assert D.week_confidence(0)['label'] == 'High' and D.week_confidence(1)['label'] == 'Medium'   # week 2 starts a level lower
    mixed, two = {'GFS': 10, 'ECMWF': 6, 'ICON': 15, 'GEM': 9, 'NBM': 5}, {'GFS': 14, 'ECMWF': 2, 'ICON': None, 'GEM': None, 'NBM': None}
    D = bc.Data(synthetic(mixed, two), run)
    c = D.confidence('Tony Grove', 0)
    assert c['label'] == 'Medium' and c['spread'] == 0.39 and (c['low'], c['high']) == (5, 15) and len(c['sources']) == 5
    c = D.confidence('Tony Grove', 1)
    assert c['label'] == 'Low' and c['sources'] == ['GFS', 'ECMWF'] and c['spread'] == 0.75
    dry = {'GFS': 0.2, 'ECMWF': 0.5, 'ICON': 1.0, 'GEM': 0, 'NBM': 0.3}
    assert bc.Data(synthetic(dry, dry), run).week_confidence(0)['label'] == 'High'                  # a dry week isn't judged on tenths
    one, none = {**{m: None for m in bc.MODELS}, 'GFS': 8}, {m: None for m in bc.MODELS}
    D = bc.Data(synthetic(agree, one), run)
    assert D.week_confidence(1)['label'] == 'Low' and 'fewer than two' in D.confidence('Beaver Mountain', 1)['why']
    D = bc.Data(synthetic(agree, none), run)
    assert D.week_confidence(1)['label'] is None and D.week_confidence(1)['level'] is None       # nothing reaches: no label, not "low"
    # the week's label is the lower of the two mountain locations; Logan doesn't set it
    D = bc.Data(synthetic(agree, agree, beaver=(mixed, agree)), run)
    assert D.week_confidence(0)['label'] == 'Medium'
    D = bc.Data(synthetic(agree, agree, logan=(mixed, two)), run)
    assert D.week_confidence(0)['label'] == 'High' and D.week_confidence(1)['label'] == 'Medium'
    with tempfile.TemporaryDirectory() as tmp:                         # and the chart draws from such a feed
        res = bc.fourteen_day(D, os.path.join(tmp, '14.png'))
    assert res['totals']['days_8_14']['Tony Grove'] == 9.8 and not any(res['totals_have_unknowns']['days_8_14'].values())


def test_nws_phrases():
    P = sr.period_snow
    assert P('Sunny, with a high near 30.') == (0.0, 'no snow')
    assert P('Rain showers. Snow level 6500 feet. High near 41.')[0] == 0.0
    assert P('Snow likely. New snow accumulation of 3 to 7 inches possible.')[0] == 5.0
    assert P('A chance of snow. New snow accumulation of less than one inch possible.')[0] == 0.5
    assert P('Snow showers. New snow accumulation of less than a half inch possible.')[0] == 0.2
    assert P('Snow. New snow accumulation of around an inch possible.')[0] == 1.0
    assert P('Snow. New snow accumulation of around 2 inches.')[0] == 2.0
    assert P('Snow showers. Little or no snow accumulation expected.')[0] == 0.0
    assert P('Heavy snow. Total daytime snow accumulation of 1 to 2 feet possible.')[0] == 18.0
    assert P('Rain and snow. New snow and sleet accumulation of 1 to 3 inches possible.')[0] == 2.0
    assert P('A slight chance of snow showers before 11am.')[0] is None                    # snow, no amount
    assert P('Snow. New snow accumulation of up to 4 inches possible.')[0] is None         # wording outside the rules


def test_nws_day_assignment():
    per = lambda name, start, day, text: {'name': name, 'start': start, 'daytime': day, 'detailed': text}
    dry, snow = 'Sunny.', 'Snow. New snow accumulation of 2 to 4 inches possible.'
    dates = [dt.date(2026, 12, 10) + dt.timedelta(days=i) for i in range(3)]
    periods = [per('Overnight', '2026-12-10T03:00:00-07:00', False, snow),       # the tail of Dec 9's night: no day gets it
               per('Thursday', '2026-12-10T06:00:00-07:00', True, dry), per('Thursday Night', '2026-12-10T18:00:00-07:00', False, snow),
               per('Friday', '2026-12-11T06:00:00-07:00', True, snow), per('Friday Night', '2026-12-11T18:00:00-07:00', False, 'A chance of snow.'),
               per('Saturday', '2026-12-12T06:00:00-07:00', True, snow)]
    vals, _ = sr.nws_days(periods, dates)
    assert vals == [3.0, None, None], vals       # day + night; an unknown night or a missing night leaves the day empty


def rows(feed=FEED10, **over):
    readings = {**copy.deepcopy(READ10), **over}
    return sr.build(feed, readings)


def test_rows_for_a_normal_morning():
    res, inp = rows()
    fc, ob = res['forecast_log'], res['observed']
    assert (fc['range'], fc['count']) == ("'Forecast log'!A92:K117", 26)
    assert [r[1] for r in fc['rows'] if r[2] == 'Beaver Mountain'] == ['NWS', 'NBM', 'GFS', 'ECMWF', 'ICON', 'GEM', 'RRFS', 'OpenSnow', 'Snow-Forecast', 'Blend']
    by = {(r[1], r[2]): r[3:10] for r in fc['rows']}
    assert by[('NWS', 'Tony Grove')] == [0.5, 5.0, 1.0, 4.5, 2.0, 1.0, 0.0]
    assert by[('OpenSnow', 'Beaver Mountain')] == [0.0, 6.0, 0.5, 3.5, 1.5, '', '']
    assert by[('Snow-Forecast', 'Beaver Mountain')] == [0.0, 2.4, 1.6, 0.8, 1.2, 0.0, '']
    assert by[('RRFS', 'Logan')][3:] == ['', '', '', '']                                  # RRFS stops after Day 3: empty, never 0
    # the logged Blend is the number the charts draw
    D, fd, _ = charts(FEED10, inp)
    seven = week1(fd)
    for L in L3:
        assert by[('Blend', L)] == seven['daily_mean'][L], (L, by[('Blend', L)], seven['daily_mean'][L])
    assert all(isinstance(v, float) or v == '' for r in fc['rows'] for v in r[3:10])      # numbers as numbers, unknown as empty

    assert (ob['range'], ob['count']) == ("'Observed'!A50:I52", 3)
    assert [r[:7] for r in ob['rows']] == [['2026-12-09', 'Logan', '', '', '', '', 0.0],
                                           ['2026-12-09', 'Tony Grove', 25.0, 24.0, 5.2, 5.2, ''],
                                           ['2026-12-09', 'Beaver Mountain', 30.0, 30.0, 6.1, 6.3, 0.0]]
    # two Logan rows from the last week had no measurement: ACIS has them now. A 0.1 in SWE wobble is not corrected.
    assert [u['range'] for u in ob['cell_updates']] == ["'Observed'!G46", "'Observed'!H46", "'Observed'!I46",
                                                         "'Observed'!G47", "'Observed'!H47", "'Observed'!I47"]
    assert res['held'] == [] and res['data_gaps'] == []


def test_rows_hold_when_todays_snotel_reading_is_missing():
    feed = copy.deepcopy(FEED10)
    feed['scorecard']['observed']['snotel']['823']['days']['2026-12-10'] = {'depth_in': None, 'swe_in': None}
    del feed['scorecard']['observed']['snotel']['1098']['days']['2026-12-10']
    res, _ = rows(feed)
    # Tony Grove waits a day rather than logging a row whose empty cells can never be filled.
    # Beaver still goes in because it has a reported new-snow number.
    assert [(r[0], r[1]) for r in res['observed']['rows']] == [('2026-12-09', 'Logan'), ('2026-12-09', 'Beaver Mountain')]
    assert res['observed']['rows'][1][3] == '' and res['observed']['rows'][1][6] == 0.0
    assert len(res['held']) == 1 and res['held'][0].startswith('Tony Grove Dec 9')
    res, _ = rows(feed, snotel_manual={'823': {'2026-12-10': {'depth_in': 24, 'swe_in': 5.2}}})
    assert res['held'] == [] and [r[2:6] for r in res['observed']['rows'] if r[1] == 'Tony Grove'] == [[25.0, 24.0, 5.2, 5.2]]


def test_rows_with_a_stale_feed():
    res, inp = rows(now='2026-12-11T06:59')                  # the 9:51 am feed is 21 hours old by then
    srcs = {r[1] for r in res['forecast_log']['rows']}
    assert srcs == {'OpenSnow', 'Snow-Forecast', 'Blend'} and inp['feed_stale'] is True
    assert res['data_gaps'] and res['data_gaps'][0].startswith('model feed stale (built 9:51 am Dec 10)')
    res, _ = rows(feed=None)
    assert res['data_gaps'][0] == 'no model feed'


def test_rows_on_a_same_day_rerun():
    first, _ = rows()
    sc = copy.deepcopy(READ10['scorecard_values'])
    sc[5][1], sc[6][1] = '2026-12-10', '117'                 # today is already logged, 26 rows further down
    logged = [r for r in first['forecast_log']['rows'] if not (r[1] in sr.FEED_MODELS and r[2] == 'Logan')]
    res, _ = rows(scorecard_values=sc, forecast_log_today={'values': logged})
    fc = res['forecast_log']
    assert fc['same_day_rerun'] and fc['range'] == "'Forecast log'!A118:K123"
    assert {(r[1], r[2]) for r in fc['rows']} == {(m, 'Logan') for m in sr.FEED_MODELS}       # only the model rows that were missing
    assert all(r[10].endswith('Added later the same day.') for r in fc['rows'])
    try:
        rows(scorecard_values=sc)
    except ValueError:
        pass
    else:
        raise AssertionError('a same-day rerun without forecast_log_today must refuse, not log twice')


if __name__ == '__main__':
    for name, fn in list(globals().items()):
        if name.startswith('test_'):
            fn()
            print('ok', name)
