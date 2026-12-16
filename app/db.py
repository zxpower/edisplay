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
    name TEXT,
    neto INTEGER NOT NULL DEFAULT 0
);

-- NETO accounting of the portal, kWh. The balance is the electricity saved at the end of the
-- month.
CREATE TABLE IF NOT EXISTS neto (
    meter TEXT NOT NULL REFERENCES meters (id),
    month TEXT NOT NULL,
    consumed REAL NOT NULL,
    sent REAL NOT NULL,
    balance REAL NOT NULL,
    payable REAL NOT NULL,
    PRIMARY KEY (meter, month)
) WITHOUT ROWID;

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

-- Prices in ct/kWh and fees in EUR per month without VAT, valid until the next tariff
CREATE TABLE IF NOT EXISTS tariffs (
    meter TEXT NOT NULL REFERENCES meters (id),
    valid_from TEXT NOT NULL,
    contract TEXT NOT NULL CHECK (contract IN ('fixed', 'dynamic')),
    fixed_price REAL,
    fixed_fee REAL NOT NULL,
    markup REAL NOT NULL,
    dynamic_fee REAL NOT NULL,
    grid_price REAL NOT NULL,
    grid_fee REAL NOT NULL,
    vat REAL NOT NULL,
    -- 1 if the supplier charges the balancing capacity fee in addition to the price
    fixed_balancing INTEGER NOT NULL DEFAULT 1,
    dynamic_balancing INTEGER NOT NULL DEFAULT 1,
    -- State support for protected users, EUR per month, 0 if the meter does not have it
    support REAL NOT NULL DEFAULT 0,
    PRIMARY KEY (meter, valid_from)
) WITHOUT ROWID;

-- Balancing capacity fee for the consumed electricity, ct/kWh without VAT
CREATE TABLE IF NOT EXISTS balancing (
    month TEXT PRIMARY KEY,
    price REAL NOT NULL
);

-- Offers of suppliers added by the user, ct/kWh and EUR per month with VAT. The price of a
-- dynamic offer is the markup.
CREATE TABLE IF NOT EXISTS offers (
    id INTEGER PRIMARY KEY,
    supplier TEXT NOT NULL COLLATE NOCASE,
    name TEXT NOT NULL COLLATE NOCASE,
    type TEXT NOT NULL CHECK (type IN ('fixed', 'dynamic')),
    price REAL NOT NULL,
    fee REAL NOT NULL,
    balancing INTEGER NOT NULL,
    note TEXT NOT NULL,
    exit_fee REAL,
    min_usage REAL,
    max_usage REAL,
    -- JSON lists with other prices by the monthly consumption and by the time of day
    tiers TEXT NOT NULL DEFAULT '[]',
    schedule TEXT NOT NULL DEFAULT '[]',
    UNIQUE (supplier, name)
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

# Portfolio volume component of "balansēšanas jaudas uzturēšanas maksa", published by AST two
# months ahead. The fee was introduced in July 2025.
BALANCING_SINCE = '2025-07'
BALANCING = {
    **{f'2025-{month:02}': 0.3 for month in range(7, 13)},
    '2026-01': 0.274, '2026-02': 0.266, '2026-03': 0.266, '2026-04': 0.27, '2026-05': 0.264,
    '2026-06': 0.387, '2026-07': 0.247, '2026-08': 0.122, '2026-09': 0.169, '2026-10': 0.201,
    '2026-11': 0.169, '2026-12': 0.216, '2027-01': 0.081, '2027-02': 0.013
}

# Columns missing in the databases created by earlier versions
ADDED_COLUMNS = {
    'meters': {'neto': 'INTEGER NOT NULL DEFAULT 0'},
    'tariffs': {
        'fixed_balancing': 'INTEGER NOT NULL DEFAULT 1',
        'dynamic_balancing': 'INTEGER NOT NULL DEFAULT 1',
        'support': 'REAL NOT NULL DEFAULT 0'
    },
    'offers': {
        'exit_fee': 'REAL',
        'min_usage': 'REAL',
        'max_usage': 'REAL',
        'tiers': "TEXT NOT NULL DEFAULT '[]'",
        'schedule': "TEXT NOT NULL DEFAULT '[]'"
    }
}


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
        for table, columns in ADDED_COLUMNS.items():
            existing = {row['name'] for row in conn.execute(f'PRAGMA table_info({table})')}
            for column, definition in columns.items():
                if column not in existing:
                    conn.execute(f'ALTER TABLE {table} ADD COLUMN {column} {definition}')
        # Values changed by the user are kept
        conn.executemany('INSERT OR IGNORE INTO balancing VALUES (?, ?)', BALANCING.items())


def day_start(day: date):
    """Get the timestamp of the midnight in Latvia."""
    return int(datetime(day.year, day.month, day.day, tzinfo=TIME_ZONE).timestamp())


def next_day(day: date):
    """Get the following day."""
    return day + timedelta(days=1)


def local_date(timestamp):
    """Get the date in Latvia."""
    return datetime.fromtimestamp(timestamp, TIME_ZONE).date()
