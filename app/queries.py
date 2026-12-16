"""
Queries for the charts and the SQL page
"""

import sqlite3
import time
from bisect import bisect_right
from collections import defaultdict
from datetime import date, datetime

from .db import TIME_ZONE, day_start, db_path, local_date, next_day

GROUPS = ('15min', 'hour', 'day', 'month', 'year')
MAX_BUCKETS = 12000
MAX_SQL_ROWS = 10000
MAX_SQL_SECONDS = 10


class QueryError(Exception):
    """
    Query can not be executed
    """


def get_meters(conn):
    """
    Get the meters with the dates of the first and the last reading
    """
    rows = conn.execute("""
        SELECT m.id, m.name, m.neto, min(e.start) AS first, max(e.start) AS last
        FROM meters m LEFT JOIN energy e ON e.meter = m.id
        GROUP BY m.id ORDER BY coalesce(m.name, m.id)
    """)
    return [{
        'id': row['id'],
        'name': row['name'],
        'neto': bool(row['neto']),
        'first': row['first'] and local_date(row['first']).isoformat(),
        'last': row['last'] and local_date(row['last']).isoformat()
    } for row in rows]


def get_rows(conn, meter, first, last):
    """Get the readings between two dates, including the last one."""
    if first > last:
        raise QueryError('The first date must not be after the last date')
    return conn.execute("""
        SELECT start, interval, consumed, sent, price FROM energy_priced
        WHERE meter = ? AND start >= ? AND start < ? ORDER BY start
    """, (meter, day_start(first), day_start(next_day(last)))).fetchall()


def _get_bucket_starts(first, last, group):
    """Get the start of each bucket and the end of the last one."""
    end = day_start(next_day(last))
    if group in ('15min', 'hour'):
        return [*range(day_start(first), end, 900 if group == '15min' else 3600), end]

    starts = []
    day = first
    while day <= last:
        starts.append(day_start(day))
        if group == 'day':
            day = next_day(day)
        elif group == 'month':
            day = date(day.year + day.month // 12, day.month % 12 + 1, 1)
        else:
            day = date(day.year + 1, 1, 1)
    return [*starts, end]


class Sums:
    """
    Sums of the readings of one period
    """

    def __init__(self):
        self.consumed = self.sent = self.cost = self.sent_value = None
        self.seconds = self.priced_seconds = self.price_sum = self.priced_consumed = 0

    def add(self, row):
        """Add a reading."""
        self.consumed = _add(self.consumed, row['consumed'])
        self.sent = _add(self.sent, row['sent'])
        self.seconds += row['interval']
        if row['price'] is not None:
            self.priced_seconds += row['interval']
            self.price_sum += row['price'] * row['interval']
            self.cost = _add(self.cost, _multiply(row['consumed'], row['price']))
            self.sent_value = _add(self.sent_value, _multiply(row['sent'], row['price']))
            self.priced_consumed += row['consumed'] or 0

    def as_dict(self):
        """Energy in kWh, money in EUR, price in EUR/MWh as the average of the period."""
        return {
            'consumed': self.consumed,
            'sent': self.sent,
            'cost': self.cost,
            'sent_value': self.sent_value,
            'price': self.price_sum / self.priced_seconds if self.priced_seconds else None
        }


def _add(total, value):
    return total if value is None else (total or 0) + value


def _multiply(energy, price):
    return None if energy is None else energy * price / 1000


def get_covered(rows):
    """
    Get the covered seconds of each day. If a day has readings of the energy sent to the
    grid, only the intervals with both readings are counted.
    """
    days = defaultdict(list)
    for row in rows:
        days[local_date(row['start'])].append(row)

    covered = {}
    for day, items in days.items():
        has_sent = any(row['sent'] is not None for row in items)
        covered[day] = sum(row['interval'] for row in items if row['consumed'] is not None
                           and (row['sent'] is not None or not has_sent))
    return covered


def get_missing(covered, first, last, today):
    """
    Get the finished days without all readings, days without any readings are merged

    :return: list of {from, to, hours, expected}, hours is 0 if there are no readings
    """
    missing = []
    day = first
    while day <= last and day < today:
        expected = (day_start(next_day(day)) - day_start(day)) / 3600
        hours = covered.get(day, 0) / 3600
        if hours < expected:
            previous = missing[-1] if missing else None
            if previous and not hours and not previous['hours'] and next_day(previous['to']) == day:
                previous['to'] = day
                previous['expected'] += expected
            else:
                missing.append({'from': day, 'to': day, 'hours': hours, 'expected': expected})
        day = next_day(day)
    return missing


def get_series(conn, meter, first, last, group, today=None):
    """
    Get the energy, costs and prices of each period between two dates

    :param group: one of GROUPS
    """
    today = today or datetime.now(TIME_ZONE).date()
    rows = get_rows(conn, meter, first, last)

    # Hourly readings can not be split
    hourly_only = group == '15min' and any(row['interval'] == 3600 for row in rows)
    if hourly_only:
        group = 'hour'

    if group in ('15min', 'hour') and \
            (last - first).days * (96 if group == '15min' else 24) > MAX_BUCKETS:
        raise QueryError('The period is too long for this grouping, choose a larger one')

    starts = _get_bucket_starts(first, last, group)
    buckets = [Sums() for _ in starts[1:]]
    totals = Sums()
    for row in rows:
        buckets[bisect_right(starts, row['start']) - 1].add(row)
        totals.add(row)

    finished = day_start(today)
    return {
        'group': group,
        'hourly_only': hourly_only,
        'buckets': [{
            'time': datetime.fromtimestamp(start, TIME_ZONE).strftime('%Y-%m-%dT%H:%M'),
            'complete': bucket.seconds >= min(end, finished) - start,
            **bucket.as_dict()
        } for start, end, bucket in zip(starts, starts[1:], buckets)],
        'totals': {
            **totals.as_dict(),
            'paid_price': totals.cost / totals.priced_consumed * 1000
                          if totals.priced_consumed else None,
            'unpriced_hours': (totals.seconds - totals.priced_seconds) / 3600
        },
        'missing': get_missing(get_covered(rows), first, last, today)
    }


def get_profile(conn, meter, first, last, by, weekdays=None):
    """
    Get the average day by hour or the average week by weekday, periods with missing
    readings are not included

    :param by: hour or weekday
    :param weekdays: included weekdays, 0 is Monday
    """
    rows = get_rows(conn, meter, first, last)
    covered = get_covered(rows)

    periods = defaultdict(Sums)
    for row in rows:
        day = local_date(row['start'])
        if weekdays and day.weekday() not in weekdays:
            continue
        periods[row['start'] // 3600 * 3600 if by == 'hour' else day_start(day)].add(row)

    averages = defaultdict(list)
    for start, sums in periods.items():
        moment = datetime.fromtimestamp(start, TIME_ZONE)
        if by == 'hour':
            complete = sums.seconds == 3600
        else:
            day = moment.date()
            complete = covered[day] == day_start(next_day(day)) - start
        if complete:
            averages[moment.hour if by == 'hour' else moment.weekday()].append(sums.as_dict())

    def average(items, name):
        values = [item[name] for item in items if item[name] is not None]
        return sum(values) / len(values) if values else None

    return {
        'by': by,
        'buckets': [{
            'key': key,
            'periods': len(averages[key]),
            **{name: average(averages[key], name)
               for name in ('consumed', 'sent', 'cost', 'sent_value', 'price')}
        } for key in range(24 if by == 'hour' else 7)]
    }


def _authorize(action, argument, function, _database, _source):
    """Allow only reading."""
    if action in (sqlite3.SQLITE_SELECT, sqlite3.SQLITE_READ, sqlite3.SQLITE_RECURSIVE):
        return sqlite3.SQLITE_OK
    if action == sqlite3.SQLITE_FUNCTION and function != 'load_extension':
        return sqlite3.SQLITE_OK
    return sqlite3.SQLITE_DENY


def run_sql(query):
    """
    Run a read-only SQL query
    """
    conn = sqlite3.connect(f'{db_path().resolve().as_uri()}?mode=ro', uri=True, timeout=10)
    try:
        conn.setlimit(sqlite3.SQLITE_LIMIT_LENGTH, 10_000_000)
        conn.set_authorizer(_authorize)
        deadline = time.monotonic() + MAX_SQL_SECONDS
        conn.set_progress_handler(lambda: time.monotonic() > deadline, 10000)

        cursor = conn.execute(query)
        if cursor.description is None:
            raise QueryError('Only SELECT queries are supported')
        rows = cursor.fetchmany(MAX_SQL_ROWS + 1)
        return {
            'columns': [column[0] for column in cursor.description],
            'rows': [[value.hex() if isinstance(value, bytes) else value for value in row]
                     for row in rows[:MAX_SQL_ROWS]],
            'truncated': len(rows) > MAX_SQL_ROWS
        }
    except sqlite3.Error as error:
        message = str(error)
        if message == 'interrupted':
            message = f'The query took longer than {MAX_SQL_SECONDS} seconds'
        elif message == 'not authorized':
            message = 'Only SELECT queries are supported'
        raise QueryError(message) from error
    finally:
        conn.close()
