"""
Nord Pool day-ahead prices of Latvia from the public API of Elering
"""

import json
import urllib.parse
import urllib.request
from datetime import datetime, timezone

from .db import connect, day_start, local_date, next_day

URL = 'https://dashboard.elering.ee/api/nps/price'
MAX_DAYS = 31

# Prices were hourly before 2025-10-01 00:00 CET
QUARTERS_SINCE = int(datetime(2025, 9, 30, 22, tzinfo=timezone.utc).timestamp())


class PriceError(Exception):
    """
    Prices can not be retrieved
    """


def _fetch(start, end):
    """
    Retrieve the prices

    :return: list of (start, price) for each 15 minutes
    """
    times = {name: datetime.fromtimestamp(value, timezone.utc).strftime('%Y-%m-%dT%H:%M:%S.000Z')
             for name, value in (('start', start), ('end', end - 1))}
    request = urllib.request.Request(f'{URL}?{urllib.parse.urlencode(times)}',
                                     headers={'User-Agent': 'edisplay'})
    try:
        with urllib.request.urlopen(request, timeout=30) as response:
            items = json.load(response)['data'].get('lv', [])
        prices = [(int(item['timestamp']), float(item['price'])) for item in items]
    except (OSError, ValueError, KeyError, TypeError, AttributeError) as error:
        raise PriceError(f'Prices could not be retrieved: {error}') from error

    return [(quarter, price)
            for timestamp, price in prices
            for quarter in ([timestamp] if timestamp >= QUARTERS_SINCE
                            else range(timestamp, timestamp + 3600, 900))]


def update_prices():
    """
    Retrieve the prices that are missing for the imported readings

    :return: number of new prices
    """
    with connect() as conn:
        missing = conn.execute("""
            SELECT DISTINCT e.start FROM energy e
            WHERE (SELECT count(*) FROM prices p
                   WHERE p.start >= e.start AND p.start < e.start + e.interval) < e.interval / 900
        """).fetchall()
    days = sorted({local_date(row['start']) for row in missing})

    total = 0
    while days:
        chunk = [day for day in days if (day - days[0]).days < MAX_DAYS]
        days = days[len(chunk):]
        prices = _fetch(day_start(chunk[0]), day_start(next_day(chunk[-1])))
        with connect() as conn:
            before = conn.total_changes
            conn.executemany('INSERT OR IGNORE INTO prices VALUES (?, ?)', prices)
            total += conn.total_changes - before
    return total
