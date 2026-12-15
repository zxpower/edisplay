"""
SQLite storage
"""

import os
import sqlite3
import time
from contextlib import contextmanager
from datetime import date, datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

TIME_ZONE = ZoneInfo('Europe/Riga')

# SQLite uses the time zone of the process for its 'localtime' modifier
os.environ['TZ'] = TIME_ZONE.key
time.tzset()

# All times are Unix timestamps of the start of the interval
SCHEMA = """
CREATE TABLE IF NOT EXISTS meters (
    id TEXT PRIMARY KEY,
    name TEXT
);

-- Imported readings, kind is A+ (consumed) or A- (sent to grid), values in kWh
CREATE TABLE IF NOT EXISTS readings (
    meter TEXT NOT NULL REFERENCES meters (id),
    kind TEXT NOT NULL CHECK (kind IN ('A+', 'A-')),
    start INTEGER NOT NULL,
    interval INTEGER NOT NULL CHECK (interval IN (900, 3600)),
    value REAL NOT NULL,
    PRIMARY KEY (meter, kind, start, interval)
) WITHOUT ROWID;

-- Readings without overlaps between hourly and 15 minute data, rebuilt after every import
CREATE TABLE IF NOT EXISTS energy (
    meter TEXT NOT NULL REFERENCES meters (id),
    start INTEGER NOT NULL,
    interval INTEGER NOT NULL,
    consumed REAL,
    sent REAL,
    PRIMARY KEY (meter, start)
) WITHOUT ROWID;

-- Nord Pool day-ahead price of Latvia for each 15 minutes, EUR/MWh without VAT
CREATE TABLE IF NOT EXISTS prices (
    start INTEGER PRIMARY KEY,
    price REAL NOT NULL
);

CREATE VIEW IF NOT EXISTS energy_priced AS
SELECT e.*, (
    SELECT avg(p.price) FROM prices p WHERE p.start >= e.start AND p.start < e.start + e.interval
) AS price
FROM energy e;

-- Readable version of the data for the SQL page
CREATE VIEW IF NOT EXISTS data AS
SELECT
    e.meter,
    coalesce(m.name, e.meter) AS name,
    strftime('%Y-%m-%d %H:%M', e.start, 'unixepoch', 'localtime') AS time,
    strftime('%Y-%m-%d %H:%M', e.start, 'unixepoch') AS time_utc,
    e.interval / 60 AS minutes,
    e.consumed AS consumed_kwh,
    e.sent AS sent_kwh,
    e.price AS price_eur_mwh,
    e.consumed * e.price / 1000 AS cost_eur,
    e.sent * e.price / 1000 AS sent_value_eur
FROM energy_priced e
JOIN meters m ON m.id = e.meter;
"""


def db_path():
    """Get the path of the database file."""
    return Path(os.environ.get('EDISPLAY_DB', '/data/edisplay.db'))


@contextmanager
def connect():
    """
    Open the database, commit on success and roll back on error
    """
    conn = sqlite3.connect(db_path(), timeout=30)
    conn.row_factory = sqlite3.Row
    try:
        with conn:
            yield conn
    finally:
        conn.close()


def init():
    """
    Create the database if it does not exist
    """
    db_path().parent.mkdir(parents=True, exist_ok=True)
    with connect() as conn:
        conn.executescript(SCHEMA)


def day_start(day: date):
    """Get the timestamp of the midnight in Latvia."""
    return int(datetime(day.year, day.month, day.day, tzinfo=TIME_ZONE).timestamp())


def next_day(day: date):
    """Get the following day."""
    return day + timedelta(days=1)


def local_date(timestamp):
    """Get the date in Latvia."""
    return datetime.fromtimestamp(timestamp, TIME_ZONE).date()
