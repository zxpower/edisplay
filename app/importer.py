"""
Import of the JSON files saved by hourly.py of the e-st.lv scraper
"""

import json
import math
import os
import re
from datetime import date, datetime, timezone
from itertools import pairwise
from pathlib import Path

from .db import connect, day_start, next_day

FILE_NAME = re.compile(r'(\d{4}-\d{2}-\d{2})(-15min)?\.json')
METER_ID = re.compile(r'[A-Za-z0-9_-]{1,64}')


class ImportFileError(Exception):
    """
    File can not be imported
    """


def import_dir():
    """Get the directory with a subdirectory for each meter."""
    return Path(os.environ.get('EDISPLAY_IMPORT', '/import'))


def parse_file(name, content):
    """
    Parse and check a file

    :param name: file name, e.g. 2026-11-01.json or 2026-11-01-15min.json
    :param content: file content
    :return: list of (kind, start, interval, value)
    """
    match = FILE_NAME.fullmatch(name)
    if not match:
        raise ImportFileError('the name must look like 2026-11-01.json or 2026-11-01-15min.json')

    interval = 900 if match[2] else 3600
    try:
        day = date.fromisoformat(match[1])
        data = json.loads(content)
        # Meters without generation have only a list of the consumption
        series = data if isinstance(data, dict) else {'A+': data}
        readings = {kind: [(_parse_time(item['data']), item['value']) for item in items]
                    for kind, items in series.items()}
    except (ValueError, KeyError, TypeError) as error:
        raise ImportFileError('the content is not in the expected format') from error

    if 'A+' not in readings or set(readings) - {'A+', 'A-'}:
        raise ImportFileError('the content is not in the expected format')

    first, last = day_start(day), day_start(next_day(day))
    rows = []
    for kind, items in readings.items():
        ends = sorted(end for end, _ in items)
        if len(ends) > 1 and min(b - a for a, b in pairwise(ends)) != interval:
            raise ImportFileError(f'the readings are not {interval // 60} minutes apart')

        for end, value in items:
            # The portal marks the end of the interval
            start = end - interval
            if not first <= start < last or start % interval:
                raise ImportFileError('the readings do not match the date in the name')
            if value is None:
                continue
            if isinstance(value, bool) or not isinstance(value, (int, float)) \
                    or not math.isfinite(value):
                raise ImportFileError('the content is not in the expected format')
            rows.append((kind, start, interval, value))
    return rows


def _parse_time(value):
    """Convert UTC time to a timestamp."""
    return int(datetime.strptime(value, '%Y-%m-%d %H:%M:%S').replace(tzinfo=timezone.utc)
               .timestamp())


def import_files(files):
    """
    Import files, existing readings are replaced

    :param files: iterable of (meter, file name, function that returns the content)
    :return: summary of the import
    """
    result = {'files': 0, 'readings': 0, 'meters': [], 'errors': []}
    meters = set()

    with connect() as conn:
        for meter, name, read in files:
            try:
                if not METER_ID.fullmatch(meter):
                    raise ImportFileError('the meter number is not valid')
                rows = parse_file(name, read())
            except (ImportFileError, OSError) as error:
                result['errors'].append(f'{name}: {error}')
                continue

            conn.execute('INSERT OR IGNORE INTO meters (id) VALUES (?)', (meter,))
            conn.executemany('INSERT OR REPLACE INTO readings VALUES (?, ?, ?, ?, ?)',
                             [(meter, *row) for row in rows])
            meters.add(meter)
            result['files'] += 1
            result['readings'] += len(rows)

        for meter in meters:
            _rebuild_energy(conn, meter)

    result['meters'] = sorted(meters)
    return result


def import_directory():
    """
    Import all files from the import directory

    :return: summary of the import
    """
    directory = import_dir()
    if not directory.is_dir():
        raise ImportFileError(f'Directory {directory} does not exist')

    result = import_files(
        (path.parent.name, path.name, path.read_bytes) for path in sorted(directory.glob('*/*.json'))
    )
    loose = len(list(directory.glob('*.json')))
    if loose:
        result['errors'].append(f'{loose} files are not in a directory of a meter')
    return result


def _rebuild_energy(conn, meter):
    """
    Choose between hourly and 15 minute readings, so no hour is counted twice

    15 minute readings are used, unless an hourly reading exists and they do not cover
    the whole hour.
    """
    conn.execute('DELETE FROM energy WHERE meter = ?', (meter,))
    conn.execute("""
        WITH quarters AS (
            SELECT kind, start / 3600 * 3600 AS hour, count(*) AS amount
            FROM readings WHERE meter = :meter AND interval = 900
            GROUP BY kind, hour
        ),
        hourly AS (
            SELECT DISTINCT r.start AS hour
            FROM readings r
            LEFT JOIN quarters q ON q.kind = r.kind AND q.hour = r.start
            WHERE r.meter = :meter AND r.interval = 3600 AND coalesce(q.amount, 0) < 4
        )
        INSERT INTO energy
        SELECT meter, start, interval,
               max(CASE WHEN kind = 'A+' THEN value END),
               max(CASE WHEN kind = 'A-' THEN value END)
        FROM readings
        WHERE meter = :meter
          AND (interval = 3600) = (start / 3600 * 3600 IN (SELECT hour FROM hourly))
        GROUP BY meter, start, interval
    """, {'meter': meter})
