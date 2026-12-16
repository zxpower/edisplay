"""
NETO accounting: electricity sent to the grid is subtracted from the consumption of the month,
the rest is saved for the next months until the end of February
"""

from datetime import date, datetime

from .db import TIME_ZONE, day_start


def is_neto(conn, meter):
    """Check if the meter has NETO accounting."""
    row = conn.execute('SELECT neto FROM meters WHERE id = ?', (meter,)).fetchone()
    return bool(row and row['neto'])


def get_months(conn, meter):
    """
    Get the NETO accounting of each month. The data of the portal is used if it is imported,
    other months are calculated from the readings.

    :return: list of {month, consumed, sent, balance, payable, official, uncertain} in kWh,
             uncertain is True if the balance at the start is not known
    """
    official = {row['month']: dict(row) for row in conn.execute(
        'SELECT month, consumed, sent, balance, payable FROM neto WHERE meter = ?', (meter,))}
    readings = {row['month']: row for row in conn.execute("""
        SELECT strftime('%Y-%m', start, 'unixepoch', 'localtime') AS month,
               coalesce(sum(consumed), 0) AS consumed, coalesce(sum(sent), 0) AS sent
        FROM energy WHERE meter = ? GROUP BY month
    """, (meter,))}

    result = []
    balance, uncertain = 0, True
    for month in sorted(official | readings):
        if month in official:
            values = official[month]
            uncertain = False
        else:
            if month.endswith('-03'):
                balance, uncertain = 0, False
            consumed, sent = readings[month]['consumed'], readings[month]['sent']
            rest = consumed - sent - balance
            values = {'month': month, 'consumed': consumed, 'sent': sent,
                      'balance': max(-rest, 0), 'payable': max(rest, 0)}
        balance = values['balance']
        result.append({**values, 'official': month in official, 'uncertain': uncertain})
    return result


def get_shares(conn, meter):
    """
    Get the part of the consumption that has to be paid for in each month

    :return: numbers from 0 to 1 by month, empty if the meter does not have NETO accounting
    """
    if not is_neto(conn, meter):
        return {}
    return {month['month']: min(month['payable'] / month['consumed'], 1) if month['consumed'] else 0
            for month in get_months(conn, meter)}


def get_summary(conn, meter, today=None):
    """
    Get the months, the saved electricity and when it will be deleted

    :return: needed is the electricity used above the sent one in the remaining time of the
             previous NETO year, None if the readings are missing
    """
    if not is_neto(conn, meter):
        return {'neto': False, 'months': []}
    today = today or datetime.now(TIME_ZONE).date()
    months = get_months(conn, meter)
    expires = date(today.year + (today.month >= 3), 3, 1)
    # The saved electricity of an earlier NETO year is already deleted
    current = [month for month in months if month['month'] >= f'{expires.year - 1}-03']

    first = day_start(date(today.year - 1, today.month, min(today.day, 28)))
    last = day_start(date(expires.year - 1, 3, 1))
    row = conn.execute("""
        SELECT sum(consumed) - sum(coalesce(sent, 0)) AS needed, sum(interval) AS seconds
        FROM energy WHERE meter = ? AND start >= ? AND start < ?
    """, (meter, first, last)).fetchone()
    complete = last > first and (row['seconds'] or 0) >= 0.95 * (last - first)
    return {
        'neto': True,
        'months': months,
        'balance': current[-1]['balance'] if current else 0,
        'uncertain': bool(current and current[-1]['uncertain']),
        'expires': expires.isoformat(),
        'needed': max(row['needed'], 0) if complete else None
    }
