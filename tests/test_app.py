"""
Tests of the import, prices, queries and API
"""

import io
import json
import urllib.error
from datetime import date, datetime, timedelta, timezone

import pytest
from fastapi.testclient import TestClient

from app import cli, costs, db, grid, importer, neto, offers, prices, queries
from app.main import app

TODAY = date(2026, 12, 16)


def make_file(day, minutes, value=1.0, sent=0.5, count=None):
    """Create the content of a file in the format of the scraper."""
    start, end = db.day_start(day), db.day_start(day + timedelta(days=1))
    ends = list(range(start + minutes * 60, end + 1, minutes * 60))[:count]
    items = lambda number: [{
        'data': datetime.fromtimestamp(t, timezone.utc).strftime('%Y-%m-%d %H:%M:%S'),
        'value': number
    } for t in ends]
    return json.dumps(items(value) if sent is None else {'A+': items(value), 'A-': items(sent)})


@pytest.fixture(name='env', autouse=True)
def fixture_env(tmp_path, monkeypatch):
    """Use a temporary database and directory and fixed prices."""
    monkeypatch.setenv('EDISPLAY_DB', str(tmp_path / 'db' / 'test.db'))
    monkeypatch.setenv('EDISPLAY_IMPORT', str(tmp_path / 'import'))
    calls = []

    def fetch(start, end):
        calls.append((start, end))
        return [(t, 100.0) for t in range(start, end, 900)]
    monkeypatch.setattr(prices, '_fetch', fetch)
    db.init()
    (tmp_path / 'import').mkdir()
    return {'import': tmp_path / 'import', 'calls': calls}


def load(*files, meter='m1'):
    """Import files given as (name, content)."""
    result = importer.import_files((meter, name, lambda c=content: c) for name, content in files)
    assert not result['errors'], result
    return result


def series(first, last, group, meter='m1', today=TODAY):
    """Get a series."""
    with db.connect() as conn:
        return queries.get_series(conn, meter, date.fromisoformat(first),
                                  date.fromisoformat(last), group, today)


def test_day_is_not_shifted_and_import_is_repeatable():
    for _ in range(2):
        load(('2026-12-01-15min.json', make_file(date(2026, 12, 1), 15)))
    data = series('2026-12-01', '2026-12-01', '15min')
    assert len(data['buckets']) == 96
    assert data['buckets'][0]['time'] == '2026-12-01T00:00'
    assert data['totals']['consumed'] == 96 and data['totals']['sent'] == 48
    assert all(bucket['complete'] for bucket in data['buckets']) and not data['missing']
    assert series('2026-11-30', '2026-11-30', 'day')['totals']['consumed'] is None
    assert series('2026-12-02', '2026-12-02', 'day')['totals']['consumed'] is None


def test_reimport_replaces_values():
    load(('2026-12-01.json', make_file(date(2026, 12, 1), 60, count=10)))
    assert series('2026-12-01', '2026-12-01', 'day')['missing'] == [
        {'from': date(2026, 12, 1), 'to': date(2026, 12, 1), 'hours': 10, 'expected': 24}]
    load(('2026-12-01.json', make_file(date(2026, 12, 1), 60, value=2)))
    data = series('2026-12-01', '2026-12-01', 'day')
    assert data['totals']['consumed'] == 48 and not data['missing']


def test_hourly_and_quarters_are_not_counted_twice():
    day = date(2026, 12, 1)
    load(('2026-12-01.json', make_file(day, 60, value=4, sent=2)),
         ('2026-12-01-15min.json', make_file(day, 15)))
    assert series('2026-12-01', '2026-12-01', 'day')['totals']['consumed'] == 96
    # Incomplete hours use the hourly reading
    load(('2026-12-02.json', make_file(date(2026, 12, 2), 60, value=4, sent=2)),
         ('2026-12-02-15min.json', make_file(date(2026, 12, 2), 15, count=42)))
    data = series('2026-12-02', '2026-12-02', '15min')
    assert data['totals']['consumed'] == 96 and data['totals']['sent'] == 48
    assert data['group'] == 'hour' and data['hourly_only'] and not data['missing']


@pytest.mark.parametrize('day,hours', [(date(2026, 3, 29), 23), (date(2026, 10, 25), 25)])
def test_clock_changes(day, hours):
    load((f'{day}.json', make_file(day, 60)), (f'{day}-15min.json', make_file(day, 15)))
    data = series(str(day), str(day), '15min')
    assert len(data['buckets']) == hours * 4 == data['totals']['consumed']
    assert not data['missing'] and all(bucket['complete'] for bucket in data['buckets'])
    with db.connect() as conn:
        profile = queries.get_profile(conn, 'm1', day, day, 'hour')['buckets']
    assert [bucket['periods'] for bucket in profile][3] == {23: 0, 25: 2}[hours]


def test_missing_days_are_merged_and_unfinished_ignored():
    load(('2026-12-05.json', make_file(date(2026, 12, 5), 60, sent=None)))
    data = series('2026-12-01', '2026-12-31', 'day')
    assert [(str(m['from']), str(m['to']), m['hours'], m['expected']) for m in data['missing']] == [
        ('2026-12-01', '2026-12-04', 0, 96), ('2026-12-06', '2026-12-15', 0, 240)]
    assert data['totals']['sent'] is None
    assert [bucket['complete'] for bucket in data['buckets']] == \
        [day == 5 or day >= 16 for day in range(1, 32)]


def test_groups():
    load(*((f'2026-{month:02}-15.json', make_file(date(2026, month, 15), 60))
           for month in (1, 2, 12)))
    year = series('2026-01-01', '2026-12-31', 'month')
    assert len(year['buckets']) == 12 and year['buckets'][11]['consumed'] == 24
    assert len(series('2025-11-20', '2027-02-03', 'month')['buckets']) == 16
    assert len(series('2025-11-20', '2027-02-03', 'year')['buckets']) == 3
    with pytest.raises(queries.QueryError):
        series('2020-01-01', '2026-01-01', '15min')


def test_costs(env):
    load(('2026-12-01-15min.json', make_file(date(2026, 12, 1), 15)),
         ('2026-12-02.json', make_file(date(2026, 12, 2), 60)))
    assert series('2026-12-01', '2026-12-02', 'day')['totals']['unpriced_hours'] == 48
    assert prices.update_prices() == 192 and len(env['calls']) == 1
    assert prices.update_prices() == 0 and len(env['calls']) == 1
    totals = series('2026-12-01', '2026-12-02', 'day')['totals']
    assert totals['cost'] == pytest.approx(12) and totals['sent_value'] == pytest.approx(6)
    assert totals['paid_price'] == pytest.approx(100) and totals['unpriced_hours'] == 0


def test_hourly_prices_before_the_change(monkeypatch):
    monkeypatch.undo()
    switch = prices.QUARTERS_SINCE
    items = [{'timestamp': switch - 3600, 'price': 5}, {'timestamp': switch, 'price': 7}]

    class Response:
        """Response of the API"""
        def __enter__(self):
            return self

        def __exit__(self, *_):
            return False

        def read(self):
            """Read the body."""
            return json.dumps({'data': {'lv': items}})
    monkeypatch.setattr(prices.urllib.request, 'urlopen', lambda *_, **__: Response())
    assert prices._fetch(switch - 3600, switch + 900) == [
        (switch - 3600, 5), (switch - 2700, 5), (switch - 1800, 5), (switch - 900, 5), (switch, 7)]


@pytest.mark.parametrize('failures,attempts,succeeds', [
    ([urllib.error.URLError('no address')], 2, True),
    ([TimeoutError(), 503], 3, True),
    ([urllib.error.URLError('no address')] * 3, 3, False),
    ([404], 1, False),
])
def test_prices_are_retried(monkeypatch, failures, attempts, succeeds):
    monkeypatch.undo()
    calls, delays = [], []

    def urlopen(*_, **__):
        calls.append(1)
        if len(calls) > len(failures):
            return io.StringIO('{"data": {"lv": []}}')
        error = failures[len(calls) - 1]
        raise urllib.error.HTTPError('', error, '', {}, None) if isinstance(error, int) else error
    monkeypatch.setattr(prices.urllib.request, 'urlopen', urlopen)
    monkeypatch.setattr(prices.time, 'sleep', delays.append)

    if succeeds:
        assert prices._fetch(0, 900) == []
    else:
        with pytest.raises(prices.PriceError):
            prices._fetch(0, 900)
    assert len(calls) == attempts and delays == [2, 5][:attempts - 1]


def test_weekday_profile():
    load(*((f'2026-12-{day:02}.json', make_file(date(2026, 12, day), 60, value=day))
           for day in (7, 14)), ('2026-12-08.json', make_file(date(2026, 12, 8), 60, count=5)))
    with db.connect() as conn:
        args = conn, 'm1', date(2026, 12, 1), date(2026, 12, 31)
        week = queries.get_profile(*args, 'weekday')['buckets']
        mondays = queries.get_profile(*args, 'hour', [0])['buckets']
    assert week[0]['periods'] == 2 and week[0]['consumed'] == pytest.approx(10.5 * 24)
    assert week[1]['periods'] == 0 and week[1]['consumed'] is None
    assert mondays[3]['consumed'] == pytest.approx(10.5) and mondays[3]['periods'] == 2


@pytest.mark.parametrize('name,content', [
    ('data.json', '[]'),
    ('2026-12-01.json', 'x'),
    ('2026-12-01.json', '{"A-": []}'),
    ('2026-12-01.json', '[{"data": "2026-12-01 10:00:00", "value": "1"}]'),
    ('2026-12-01.json', '[{"data": "2026-12-01 10:00:00", "value": NaN}]'),
    ('2026-12-02.json', make_file(date(2026, 12, 1), 60)),
    ('2026-12-01.json', make_file(date(2026, 12, 1), 15)),
    ('2026-12-01-15min.json', make_file(date(2026, 12, 1), 60)),
])
def test_wrong_files_are_rejected(name, content):
    result = importer.import_files([('m1', name, lambda: content)])
    assert len(result['errors']) == 1 and result['readings'] == 0


def test_null_values_are_missing():
    items = json.loads(make_file(date(2026, 12, 1), 60, sent=None))
    items[3]['value'] = None
    load(('2026-12-01.json', json.dumps(items)))
    assert series('2026-12-01', '2026-12-01', 'day')['missing'][0]['hours'] == 23


def test_sql_is_read_only():
    load(('2026-12-01-15min.json', make_file(date(2026, 12, 1), 15)))
    result = queries.run_sql('SELECT time, time_utc, consumed_kwh FROM data ORDER BY time LIMIT 1')
    assert result['rows'] == [['2026-12-01 00:00', '2026-11-30 22:00', 1.0]]
    assert queries.run_sql('WITH RECURSIVE n(x) AS (SELECT 1 UNION ALL SELECT x+1 FROM n '
                           'LIMIT 20000) SELECT x FROM n')['truncated']
    for query in ('DELETE FROM readings', 'DROP TABLE meters', 'PRAGMA user_version = 1',
                  "ATTACH '/tmp/x.db' AS x", 'SELECT 1; SELECT 2', "SELECT load_extension('x')",
                  "VACUUM INTO '/tmp/y.db'", 'CREATE TABLE x (y)', 'SELEC', '-- nothing'):
        with pytest.raises(queries.QueryError):
            queries.run_sql(query)
    assert queries.run_sql('SELECT count(*) FROM readings')['rows'] == [[192]]


def test_sql_time_limit(monkeypatch):
    monkeypatch.setattr(queries, 'MAX_SQL_SECONDS', 0.2)
    with pytest.raises(queries.QueryError, match='longer than'):
        queries.run_sql('WITH RECURSIVE n(x) AS (SELECT 1 UNION ALL SELECT x+1 FROM n) '
                        'SELECT max(x) FROM n')


def test_api(env):
    for meter in ('m1', 'm2'):
        (env['import'] / meter).mkdir()
        (env['import'] / meter / '2026-12-01.json').write_text(make_file(date(2026, 12, 1), 60))
    (env['import'] / '2026-12-01.json').write_text('[]')

    with TestClient(app, base_url='http://localhost:8090') as client:
        result = client.post('/api/import').json()
        assert result['files'] == 2 and result['meters'] == ['m1', 'm2'] and result['prices'] == 96
        assert len(result['errors']) == 1
        assert client.put('/api/meters/m1', json={'name': ' Home '}).json()[0]['name'] == 'Home'
        assert client.put('/api/meters/x', json={'name': 'x'}).status_code == 404
        client.post('/api/import')
        assert client.get('/api/meters').json()[0] == {
            'id': 'm1', 'name': 'Home', 'neto': False, 'first': '2026-12-01', 'last': '2026-12-01'}

        files = [('files', ('2026-12-02.json', make_file(date(2026, 12, 2), 60)))]
        assert client.post('/api/upload', data={'meter': 'm3'}, files=files).json()['files'] == 1
        assert client.post('/api/upload', data={'meter': '../x'}, files=files).json()['errors']

        params = {'meter': 'm3', 'first': '2026-12-02', 'last': '2026-12-02'}
        assert client.get('/api/series', params=params | {'group': 'hour'}).json()[
            'totals']['consumed'] == 24
        assert client.get('/api/profile', params=params | {'by': 'hour', 'weekday': [2]}).json()[
            'buckets'][0]['periods'] == 1
        assert client.post('/api/sql', json={'query': 'SELECT 1 AS a'}).json()['columns'] == ['a']
        assert client.post('/api/sql', json={'query': 'DROP TABLE x'}).status_code == 400

        evil = {'Origin': 'http://evil.example'}
        assert client.post('/api/import', headers=evil).status_code == 403
        assert client.post('/api/import', headers={'Origin': 'http://localhost:8090'}).is_success
        assert client.get('/api/meters', headers={'Host': 'evil.example'}).status_code == 400


def test_import_without_prices(env, monkeypatch, capsys):
    def fail(*_):
        raise prices.PriceError('Prices could not be retrieved')
    monkeypatch.setattr(prices, '_fetch', fail)
    (env['import'] / 'm1').mkdir()
    (env['import'] / 'm1' / '2026-12-01.json').write_text(make_file(date(2026, 12, 1), 60))
    with pytest.raises(SystemExit):
        cli.main()
    assert 'Prices could not be retrieved' in capsys.readouterr().err
    assert series('2026-12-01', '2026-12-01', 'day')['totals']['consumed'] == 24


TARIFF = {'contract': 'fixed', 'fixed_price': 12.0, 'fixed_fee': 3.1, 'markup': 1.0,
          'dynamic_fee': 1.55, 'grid_price': 4.0, 'grid_fee': 31.0, 'vat': 21,
          'fixed_balancing': False, 'dynamic_balancing': False, 'support': 0}


def get_costs(first, last, *tariffs, today=TODAY):
    """Compare the costs using tariffs given as (valid from, changes)."""
    with db.connect() as conn:
        for valid_from, changes in tariffs:
            costs.save_tariff(conn, 'm1', date.fromisoformat(valid_from), TARIFF | changes)
        return costs.get_costs(conn, 'm1', date.fromisoformat(first),
                               date.fromisoformat(last), today)


def test_costs_of_a_full_month():
    load(*((f'2026-10-{day:02}.json', make_file(date(2026, 10, day), 60)) for day in range(1, 32)))
    prices.update_prices()
    result = get_costs('2026-10-01', '2026-10-31', ('2026-01-01', {}))
    month, = result['months']
    hours = 31 * 24 + 1
    assert month['complete'] and result['contract'] == 'fixed' and month['consumed'] == hours
    fixed, dynamic = month['fixed'], month['dynamic']
    assert fixed['energy'] == pytest.approx(hours * 0.12) and fixed['fee'] == pytest.approx(3.1)
    # Price 100 EUR/MWh is 10 ct/kWh, with the markup 11 ct/kWh
    assert dynamic['energy'] == pytest.approx(hours * 0.11) and dynamic['fee'] == pytest.approx(1.55)
    assert fixed['grid'] == dynamic['grid'] == pytest.approx(hours * 0.04 + 31)
    assert fixed['total'] == pytest.approx((hours * 0.16 + 34.1) * 1.21)
    assert month['difference'] == pytest.approx(-(hours * 0.01 + 1.55) * 1.21)
    assert dynamic['price'] == pytest.approx(11)
    assert result['totals']['fixed'] == pytest.approx(fixed)


def test_costs_when_the_tariff_changes():
    load(*((f'2026-12-{day:02}.json', make_file(date(2026, 12, day), 60)) for day in (1, 2, 3)))
    prices.update_prices()
    result = get_costs('2026-12-01', '2026-12-31', ('2026-12-02', {'vat': 0}),
                       ('2026-12-03', {'fixed_price': 20, 'vat': 0, 'fixed_fee': 0}))
    month, = result['months']
    assert result['days_without_tariff'] == 1 and month['consumed'] == 48
    assert month['fixed']['energy'] == pytest.approx(24 * 0.12 + 24 * 0.2)
    assert month['fixed']['fee'] == pytest.approx(0.1) and month['fixed']['grid'] == \
        pytest.approx(48 * 0.04 + 2)
    assert not month['complete'] and month['fixed']['vat'] == 0


def test_costs_without_fixed_price_or_tariff():
    load(('2026-12-01.json', make_file(date(2026, 12, 1), 60)))
    assert get_costs('2026-12-01', '2026-12-31')['totals'] is None
    result = get_costs('2026-12-01', '2026-12-31', ('2026-12-01', {}))
    assert result['totals'] is None and result['unpriced_hours'] == 24
    prices.update_prices()
    result = get_costs('2026-12-01', '2026-12-31',
                       ('2026-12-01', {'contract': 'dynamic', 'fixed_price': None}))
    assert result['totals']['fixed'] is None and result['totals']['difference'] is None
    assert result['totals']['dynamic']['total'] > 0


def load_days(first, last, value):
    """Import hourly readings of several days."""
    days = [first + timedelta(days=number) for number in range((last - first).days + 1)]
    load(*((f'{day}.json', make_file(day, 60, value=value)) for day in days))
    prices.update_prices()


# Only the grid fee, 10 EUR per month
SUPPORT = {'fixed_price': 0, 'fixed_fee': 0, 'markup': -10, 'dynamic_fee': 0, 'grid_price': 0,
           'grid_fee': 10, 'support': 8}


def test_support_is_saved_until_the_end_of_the_year():
    load_days(date(2025, 11, 1), date(2026, 2, 28), 0)
    tariffs = [('2025-11-01', {**SUPPORT, 'support': 25}), ('2026-02-01', {**SUPPORT, 'support': 4})]
    result = get_costs('2025-11-01', '2026-02-28', *tariffs)
    # The grid fee is covered, but not its VAT. 15 EUR of January are left for February.
    assert [month['fixed']['support'] for month in result['months']] == pytest.approx([10] * 4)
    assert [month['dynamic']['total'] for month in result['months']] == pytest.approx([2.1] * 4)
    assert result['support'] and result['totals']['fixed']['support'] == pytest.approx(40)

    # The rest of the earlier months is used when they are not selected
    month, = get_costs('2026-02-01', '2026-02-28')['months']
    assert month['fixed']['support'] == pytest.approx(10)
    # Days have an equal part of the month
    assert get_costs('2026-02-03', '2026-02-09')['totals']['fixed']['support'] == \
        pytest.approx(2.5)

    # The rest of the previous year is deleted
    month, = get_costs('2026-01-01', '2026-01-31', ('2026-01-01', {**SUPPORT, 'support': 4}))['months']
    assert month['fixed']['support'] == pytest.approx(4)
    assert month['fixed']['total'] == pytest.approx(8.1)


def test_support_smaller_than_the_bill():
    load_days(date(2026, 11, 1), date(2026, 11, 30), 1)
    result = get_costs('2026-11-01', '2026-11-30', ('2026-11-01', {'support': 20}))
    without = get_costs('2026-11-01', '2026-11-30', ('2026-11-01', {}))
    month, before = result['months'][0], without['months'][0]
    for name in ('fixed', 'dynamic'):
        assert month[name]['support'] == pytest.approx(20)
        assert month[name]['total'] == pytest.approx(before[name]['total'] - 20)
        assert month[name]['vat'] == before[name]['vat']
    assert month['difference'] == pytest.approx(before['difference'])
    assert not without['support'] and before['fixed']['support'] == 0


def test_support_without_fixed_price():
    load_days(date(2026, 11, 1), date(2026, 11, 30), 0)
    result = get_costs('2026-11-01', '2026-11-30',
                       ('2026-11-01', {**SUPPORT, 'contract': 'dynamic', 'fixed_price': None}))
    assert result['months'][0]['fixed'] is None
    assert result['totals']['dynamic']['support'] == pytest.approx(8)


def test_tariff_api():
    load(('2026-12-01.json', make_file(date(2026, 12, 1), 60)))
    prices.update_prices()
    with TestClient(app, base_url='http://localhost') as client:
        url = '/api/meters/m1/tariffs/2026-12-01'
        assert client.put(url, json=TARIFF).json() == [TARIFF | {'valid_from': '2026-12-01'}]
        assert len(client.put(url, json=TARIFF | {'fixed_price': 9}).json()) == 1
        assert client.put('/api/meters/x/tariffs/2026-12-01', json=TARIFF).status_code == 404
        for wrong in ({'fixed_price': None}, {'vat': -1}, {'contract': 'x'}, {'support': -1}):
            assert client.put(url, json=TARIFF | wrong).status_code == 422
        params = {'meter': 'm1', 'first': '2026-11-30', 'last': '2026-12-01'}
        buckets = client.get('/api/series', params=params | {'group': 'day'}).json()['buckets']
        assert [bucket['fixed_price'] for bucket in buckets] == [None, 9]
        assert client.get('/api/costs', params=params).json()['totals']['consumed'] == 24
        assert client.delete(url).json() == []


def test_balancing_fee():
    load(*((f'{day}.json', make_file(day, 60))
           for day in (date(2025, 6, 1), date(2026, 6, 1), date(2026, 12, 1), date(2027, 3, 1))))
    prices.update_prices()
    result = get_costs('2025-01-01', '2027-03-31', ('2025-01-01', {'dynamic_balancing': True}),
                       today=date(2027, 4, 1))
    assert [month['dynamic']['balancing'] for month in result['months']] == pytest.approx(
        [0, 24 * 0.00387, 24 * 0.00216, 0])
    assert result['totals']['fixed']['balancing'] == 0
    assert result['months_without_balancing'] == ['2027-03']
    june = result['months'][1]
    assert june['dynamic']['total'] == pytest.approx(
        (24 * (0.11 + 0.04 + 0.00387) + (1.55 + 31) / 30) * 1.21)


def test_balancing_api_and_restart():
    with TestClient(app, base_url='http://localhost') as client:
        assert client.put('/api/balancing/2027-03', json={'price': 0.5}).json()['2027-03'] == 0.5
        client.put('/api/balancing/2026-12', json={'price': 0.25})
        for month in ('2027-13', '2027', 'x'):
            assert client.put(f'/api/balancing/{month}', json={'price': 1}).status_code == 422
    db.init()
    with db.connect() as conn:
        assert costs.get_balancing(conn)['2026-12'] == 0.25


def test_upgrade_of_tariffs():
    load(('2026-12-01.json', make_file(date(2026, 12, 1), 60)))
    with db.connect() as conn:
        costs.save_tariff(conn, 'm1', date(2026, 12, 1), TARIFF)
        conn.execute('ALTER TABLE tariffs DROP COLUMN fixed_balancing')
        conn.execute('ALTER TABLE tariffs DROP COLUMN dynamic_balancing')
        conn.execute('ALTER TABLE tariffs DROP COLUMN support')
    db.init()
    with db.connect() as conn:
        tariff, = costs.get_tariffs(conn, 'm1')
    assert tariff['fixed_price'] == 12 and tariff['fixed_balancing'] is True
    assert tariff['support'] == 0


def compare(first, last, phases=3, amperes=25, today=TODAY):
    """Compare the grid tariff plans."""
    with db.connect() as conn:
        return grid.compare_plans(conn, 'm1', date.fromisoformat(first), date.fromisoformat(last),
                                  phases, amperes, today)


def load_month(year, month, kwh, days=31):
    """Import a month with the same consumption each hour."""
    start = date(year, month, 1)
    all_days = [start + timedelta(days=i) for i in range(31)]
    all_days = [day for day in all_days if day.month == month]
    hours = (db.day_start(all_days[-1] + timedelta(days=1)) - db.day_start(start)) / 3600
    load(*((f'{day}.json', make_file(day, 60, value=kwh / hours)) for day in all_days[:days]))


def test_grid_plans():
    for month, kwh in ((7, 60), (8, 400), (10, 900)):
        load_month(2026, month, kwh)
    result = compare('2026-07-01', '2026-10-31')
    assert [month['cheapest'] for month in result['months']] == ['special', 'basic2027', 'powerful']
    assert [month['consumed'] for month in result['months']] == pytest.approx([60, 400, 900])
    assert result['months'][1]['costs']['basic2027'] == pytest.approx((400 * .03865 + 20.5) * 1.21)
    assert result['months'][2]['costs']['powerful'] == pytest.approx((900 * .0201 + 35) * 1.21)
    assert result['cheapest'] == 'basic2027' and not result['available']
    assert result['switching'] == pytest.approx(
        sum(month['costs'][month['cheapest']] for month in result['months']))
    assert result['switching'] < result['totals']['basic2027']


@pytest.mark.parametrize('phases,amperes,special,powerful', [(1, 16, 26, 207), (3, 16, 65, 500)])
def test_grid_plan_limits(phases, amperes, special, powerful):
    # The limits published by Sadales tīkls are 26, 65 and 208 kWh
    limits = compare('2026-01-01', '2026-01-31', phases, amperes)['limits']
    assert limits == pytest.approx([special, powerful], abs=1)


def test_incomplete_months_are_estimated():
    load_month(2026, 10, 900, days=10)
    load_month(2026, 11, 900, days=6)
    result = compare('2026-10-01', '2026-11-30')
    month, = result['months']
    # October has 25 hours on the 25th
    assert month['estimated'] and month['consumed'] == pytest.approx(900)
    assert result['skipped'] == ['2026-11']
    assert compare('2026-01-01', '2026-02-28')['cheapest'] is None


def test_grid_plan_api():
    load_month(2026, 10, 900)
    with TestClient(app, base_url='http://localhost') as client:
        assert client.get('/api/plans').json()['powerful'] == {'price': 2.01, '1': 0.58, '3': 1.4}
        params = {'meter': 'm1', 'first': '2026-10-01', 'last': '2026-10-31', 'amperes': 25}
        result = client.get('/api/plans/compare', params=params | {'phases': 3}).json()
        assert result['cheapest'] == 'powerful' and result['vat'] == 21
        assert client.get('/api/plans/compare', params=params | {'phases': 2}).status_code == 422


def compare_offers(first='2026-06-01', last='2026-06-30', today=TODAY):
    """Compare the offers, returns the result and the offers by name."""
    with db.connect() as conn:
        result = offers.compare_offers(conn, 'm1', date.fromisoformat(first),
                                       date.fromisoformat(last), today)
    return result, {f"{offer['supplier']} {offer['name']}": offer for offer in result['offers']}


def test_offers():
    # 720 kWh, 1 kWh each hour, the Nord Pool price is 10 ct and the balancing fee 0.387 ct
    load_month(2026, 6, 720)
    prices.update_prices()
    result, found = compare_offers()
    assert result['consumed'] == pytest.approx(720) and result['months'] == 1
    assert len(found) == len(offers.OFFERS)
    balancing = 720 * 0.00387 * 1.21
    assert found['Virši Fiksētā elektrība, 24 months']['cost'] == pytest.approx(
        720 * 0.1335 + 1.98 + balancing)
    assert found['Virši Dinamiskā elektrība']['cost'] == pytest.approx(
        720 * (0.121 + 0.0092) + 1.98 + balancing)
    assert found['Elektrum Dinamiskais']['cost'] == pytest.approx(720 * (0.121 + 0.01498) + 1)
    assert not found['Elektrum Ekonomiskais']['suitable']
    assert found['Elektrum Izdevīgais 600']['suitable']
    all_costs = [offer['cost'] for offer in result['offers']]
    assert all_costs == sorted(all_costs)


def test_offers_by_time_of_day():
    load_month(2026, 6, 720)
    prices.update_prices()
    _, found = compare_offers()
    balancing = 720 * 0.00387 * 1.21
    # June 2026 has 8 weekend days, and 23 and 24 June are on workdays
    for name, hours in (('Naksnīgais', 30 * 6), ('Rosīgais', 20 * 9), ('Brīvdienīgais', 10 * 9),
                        ('Mājīgais', 30 * 8)):
        assert found[f'Ignitis {name}']['cost'] == pytest.approx(
            hours * 0.076 + (720 - hours) * 0.173 + 2 + balancing), name
    assert found['Elektrum Nakts Dinamiskais']['cost'] == pytest.approx(
        30 * 15 * 0.14395 + 30 * 9 * (0.121 + 0.01498) + 3.5)


def test_offer_tiers_and_incomplete_month():
    load_month(2026, 6, 60, days=15)
    prices.update_prices()
    _, found = compare_offers()
    assert found['Elektrum Dinamiskais']['cost'] == pytest.approx(30 * (0.121 + 0.01498) + 2 / 2)
    offer = found['Elektrum Dinamiskais']
    assert offer['monthly'] == pytest.approx(60 * (0.121 + 0.01498) + 2)
    assert (offer['used_price'], offer['used_fee']) == (1.498, 2)


def test_free_days():
    free = ('2026-01-01', '2026-04-03', '2026-04-06', '2026-05-01', '2026-05-04', '2026-06-13',
            '2024-11-18', '2025-05-05', '2029-11-19', '2025-04-18', '2025-04-21', '2026-12-31')
    assert all(offers.is_free_day(date.fromisoformat(day)) for day in free)
    work = ('2026-04-02', '2026-04-07', '2026-05-05', '2026-11-17', '2026-12-23')
    assert not any(offers.is_free_day(date.fromisoformat(day)) for day in work)


def test_current_contract_and_own_offers():
    load_month(2026, 6, 720)
    prices.update_prices()
    assert compare_offers()[0]['current'] is None
    with db.connect() as conn:
        costs.save_tariff(conn, 'm1', date(2026, 1, 1), TARIFF)
    current = compare_offers()[0]['current']
    assert current['cost'] == pytest.approx((720 * TARIFF['fixed_price'] / 100
                                             + TARIFF['fixed_fee']) * 1.21)
    offer = {'supplier': 'virši', 'name': 'Dinamiskā elektrība', 'type': 'dynamic', 'price': 0.5,
             'fee': 1, 'balancing': False}
    with TestClient(app, base_url='http://localhost') as client:
        client.post('/api/offers', json=offer)
        saved, = client.post('/api/offers', json=offer | {'price': 0.4}).json()
        assert client.post('/api/offers', json=offer | {'type': 'schedule'}).status_code == 422
        result, found = compare_offers()
        assert len(result['offers']) == len(offers.OFFERS)
        assert found['virši Dinamiskā elektrība']['cost'] == pytest.approx(720 * 0.125 + 1)
        assert client.delete(f"/api/offers/{saved['id']}").json() == []
        assert client.delete('/api/offers/99').status_code == 404
    assert 'Virši Dinamiskā elektrība' in compare_offers()[1]


def test_change_included_offers():
    load_month(2026, 6, 720)
    prices.update_prices()
    before, _ = compare_offers()
    fields = ('supplier', 'name', 'type', 'price', 'fee', 'balancing', 'note', 'exit_fee',
              'min_usage', 'max_usage', 'tiers', 'schedule')
    with TestClient(app, base_url='http://localhost') as client:
        # Each included offer can be saved without changing the result
        for offer in offers.OFFERS:
            response = client.post('/api/offers', json={name: offer[name] for name in fields})
            assert response.status_code == 200, offer
        after, found = compare_offers()
        same = fields + ('cost', 'suitable', 'used_price', 'used_fee')
        key = lambda offer: (offer['supplier'], offer['name'])
        clean = lambda result: json.loads(json.dumps(
            [{name: offer[name] for name in same} for offer in sorted(result['offers'], key=key)]))
        assert clean(after) == clean(before)
        assert all(offer['replaces'] for offer in after['offers'])

        night = found['Ignitis Naksnīgais']
        values = {name: night[name] for name in fields} | {'name': 'Night'}
        values['schedule'] = [{'days': 'all', 'hours': [22, 6], 'type': 'fixed', 'price': 5}]
        assert client.put(f"/api/offers/{night['id']}", json=values).status_code == 200
        _, found = compare_offers()
        assert len(found) == len(offers.OFFERS) + 1
        assert found['Ignitis Night']['cost'] == pytest.approx(
            240 * 0.05 + 480 * 0.173 + 2 + 720 * 0.00387 * 1.21)
        assert 'id' not in found['Ignitis Naksnīgais'] and not found['Ignitis Night']['replaces']

        taken = values | {'supplier': 'Virši', 'name': 'Dinamiskā elektrība'}
        assert client.put(f"/api/offers/{night['id']}", json=taken).status_code == 400
        assert client.put('/api/offers/999', json=values | {'name': 'x'}).status_code == 404
        tier = {'from': 50, 'price': 1, 'fee': 1}
        for wrong in ({'min_usage': 5, 'max_usage': 1}, {'tiers': [tier, tier]}, {'name': ' '},
                      {'schedule': [values['schedule'][0] | {'hours': [5, 5]}]},
                      {'schedule': [values['schedule'][0] | {'hours': [5, 25]}]}):
            assert client.post('/api/offers', json=values | wrong).status_code == 422, wrong


def test_upgrade_of_offers():
    with db.connect() as conn:
        conn.execute('DROP TABLE offers')
        conn.execute("CREATE TABLE offers (id INTEGER PRIMARY KEY, supplier TEXT NOT NULL COLLATE "
                     "NOCASE, name TEXT NOT NULL COLLATE NOCASE, type TEXT NOT NULL CHECK (type IN "
                     "('fixed', 'dynamic')), price REAL NOT NULL, fee REAL NOT NULL, balancing "
                     "INTEGER NOT NULL, note TEXT NOT NULL, UNIQUE (supplier, name))")
        conn.execute("INSERT INTO offers VALUES (1, 'A', 'B', 'fixed', 10, 1, 1, '')")
    db.init()
    with db.connect() as conn:
        offer, = offers.get_own_offers(conn)
    assert (offer['price'], offer['tiers'], offer['schedule'], offer['exit_fee']) == (10, [], [], None)


def load_neto_year():
    """Import months with the consumption and the sent electricity as (month, A+, A-)."""
    for month, consumed, sent in ((3, 300, 100), (4, 100, 400), (5, 200, 100), (6, 450, 0)):
        hours = (db.day_start(date(2026, month + 1, 1)) - db.day_start(date(2026, month, 1))) / 3600
        days = [date(2026, month, 1) + timedelta(days=i) for i in range(int(hours + 1) // 24)]
        load(*((f'{day}.json', make_file(day, 60, consumed / hours, sent / hours)) for day in days))
    with db.connect() as conn:
        conn.execute("UPDATE meters SET neto = 1")


def test_neto_from_readings():
    load_neto_year()
    with db.connect() as conn:
        months = neto.get_months(conn, 'm1')
        assert [month['balance'] for month in months] == pytest.approx([0, 300, 200, 0])
        assert [month['payable'] for month in months] == pytest.approx([200, 0, 0, 250])
        assert not any(month['official'] or month['uncertain'] for month in months)
        assert list(neto.get_shares(conn, 'm1').values()) == pytest.approx([2 / 3, 0, 0, 5 / 9])
        conn.execute('UPDATE meters SET neto = 0')
        assert neto.get_shares(conn, 'm1') == {}
        assert neto.get_summary(conn, 'm1') == {'neto': False, 'months': []}


def test_neto_file():
    load_neto_year()
    rows = [{'month': '2026-02', 'A+': 5, 'A-': 9, 'balance': 4, 'payable': 0},
            {'month': '2026-04', 'A+': 100, 'A-': 410.5, 'balance': 310.5, 'payable': 0}]
    assert load(('neto.json', json.dumps(rows)))['errors'] == []
    with db.connect() as conn:
        months = neto.get_months(conn, 'm1')
        # The balance is deleted in March and continues from the data of the portal in May
        assert [month['balance'] for month in months] == pytest.approx([4, 0, 310.5, 210.5, 0])
        assert [month['official'] for month in months] == [True, False, True, False, False]
        assert neto.is_neto(conn, 'm1')
        conn.execute('UPDATE meters SET neto = 0')
    load(('neto.json', json.dumps(rows)))
    with db.connect() as conn:
        assert not neto.is_neto(conn, 'm1')
    for wrong in ('{}x', '{"a": 1}', '[{"month": "2026-13", "A+": 1, "A-": 1, "balance": 1, "payable": 1}]',
                  '[{"month": "2026-12", "A+": 1, "A-": 1, "balance": null, "payable": 1}]'):
        result = importer.import_files([('m1', 'neto.json', lambda content=wrong: content)])
        assert len(result['errors']) == 1, wrong


def test_neto_summary():
    load_neto_year()
    with db.connect() as conn:
        summary = neto.get_summary(conn, 'm1', date(2026, 6, 1))
        assert summary['expires'] == '2027-03-01' and summary['needed'] is None
        assert neto.get_summary(conn, 'm1', date(2027, 2, 28))['expires'] == '2027-03-01'
        # A new year starts without the electricity saved before it
        conn.execute("INSERT INTO neto VALUES ('m1', '2027-02', 0, 9, 9, 0)")
        assert neto.get_summary(conn, 'm1', date(2027, 2, 28))['balance'] == 9
        assert neto.get_summary(conn, 'm1', date(2027, 3, 1))['balance'] == 0


def test_neto_costs_and_offers():
    load_neto_year()
    prices.update_prices()
    result = get_costs('2026-03-01', '2026-06-30',
                       ('2026-01-01', {'fixed_balancing': True, 'vat': 0}))
    assert result['neto'] and result['totals']['consumed'] == pytest.approx(1050)
    assert result['totals']['paid'] == pytest.approx(450)
    march, april, _, june = result['months']
    assert april['paid'] == 0 and april['fixed']['energy'] == 0 and april['fixed']['price'] is None
    assert april['fixed']['grid'] == pytest.approx(100 * 0.04 + 31)
    assert march['fixed']['energy'] == pytest.approx(200 * 0.12)
    assert march['dynamic']['energy'] == pytest.approx(200 * 0.11)
    assert june['fixed']['balancing'] == pytest.approx(250 * 0.00387)
    assert june['fixed']['price'] == pytest.approx(12)

    result, found = compare_offers('2026-06-01', '2026-06-30')
    assert result['neto'] and result['consumed'] == pytest.approx(450)
    assert result['paid'] == pytest.approx(250) and result['average_usage'] == pytest.approx(250)
    assert found['Virši Fiksētā elektrība, 24 months']['cost'] == pytest.approx(
        250 * 0.1335 + 1.98 + 250 * 0.00387)
    assert result['current']['cost'] == pytest.approx(250 * 0.12 + 3.1 + 250 * 0.00387)


def test_neto_setting():
    load(('2026-12-01.json', make_file(date(2026, 12, 1), 60)))
    with TestClient(app, base_url='http://localhost') as client:
        assert client.get('/api/meters').json()[0]['neto'] is False
        assert client.put('/api/meters/m1', json={'name': 'A', 'neto': True}).json()[0]['neto']
        assert client.put('/api/meters/m1', json={'name': 'B'}).json()[0]['neto']
        summary = client.get('/api/neto', params={'meter': 'm1'}).json()
        assert summary['uncertain'] and summary['months'][0]['payable'] == pytest.approx(12)


def test_neto_needed_a_year_ago():
    load_month(2026, 2, 672, days=28)
    with db.connect() as conn:
        conn.execute('UPDATE meters SET neto = 1')
        # 19 to 28 February, 1 kWh consumed and 0.5 kWh sent each hour
        assert neto.get_summary(conn, 'm1', date(2027, 2, 19))['needed'] == pytest.approx(120)
        assert neto.get_summary(conn, 'm1', date(2027, 1, 19))['needed'] is None
