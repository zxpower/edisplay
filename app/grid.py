"""
Comparison of the tariff plans of Sadales tīkls
"""

from calendar import monthrange
from collections import defaultdict
from datetime import date, datetime

from .costs import find_tariff, get_tariffs
from .db import TIME_ZONE, day_start, local_date, next_day
from .queries import get_rows

# Values without VAT: ct/kWh and EUR per month for each ampere of a connection with 1 or 3 phases
PLANS = {
    'basic': {'price': 3.962, 1: 0.34, 3: 0.82},
    'basic2027': {'price': 3.865, 1: 0.34, 3: 0.82},
    'special': {'price': 15.848, 1: 0.14, 3: 0.33},
    'powerful': {'price': 2.01, 1: 0.58, 3: 1.4}
}

# Plans available from January 2027
COMPARED = ('special', 'basic2027', 'powerful')
AVAILABLE_FROM = date(2027, 1, 1)

# Consumption of an incomplete month is estimated if it has at least this many days of readings
MIN_DAYS = 7
DEFAULT_VAT = 21


def _get_months(rows, today):
    """
    Get the consumption of each month, incomplete months are estimated from the average

    :return: list of {month, consumed, estimated} and list of the months with too few readings
    """
    sums = defaultdict(lambda: [0, 0])
    for row in rows:
        day = local_date(row['start'])
        if row['consumed'] is not None and day < today:
            month = sums[day.replace(day=1)]
            month[0] += row['consumed']
            month[1] += row['interval']

    months, skipped = [], []
    for start, (consumed, seconds) in sorted(sums.items()):
        end = next_day(start.replace(day=monthrange(start.year, start.month)[1]))
        expected = day_start(end) - day_start(start)
        if seconds < min(expected, MIN_DAYS * 86400):
            skipped.append(start.isoformat()[:7])
            continue
        months.append({
            'month': start.isoformat()[:7],
            'consumed': consumed * expected / seconds,
            'estimated': seconds < expected
        })
    return months, skipped


def compare_plans(conn, meter, first, last, phases, amperes, today=None):
    """
    Calculate the grid fees of each month with each plan, using the rates of 2027

    :return: costs in EUR with VAT, the cheapest plan and the limits in kWh per month
             between the plans
    """
    today = today or datetime.now(TIME_ZONE).date()
    tariffs = get_tariffs(conn, meter)
    tariff = find_tariff(tariffs, today) or (tariffs[0] if tariffs else {'vat': DEFAULT_VAT})
    tax = 1 + tariff['vat'] / 100

    months, skipped = _get_months(get_rows(conn, meter, first, last), today)
    for month in months:
        month['costs'] = {
            name: (month['consumed'] * PLANS[name]['price'] / 100 + PLANS[name][phases] * amperes) * tax
            for name in COMPARED
        }
        month['cheapest'] = min(COMPARED, key=month['costs'].get)

    totals = {name: sum(month['costs'][name] for month in months) for name in COMPARED}
    special, basic, powerful = (PLANS[name] for name in COMPARED)
    return {
        'months': months,
        'skipped': skipped,
        'totals': totals,
        'cheapest': min(COMPARED, key=totals.get) if months else None,
        'switching': sum(min(month['costs'].values()) for month in months),
        'limits': [(b[phases] - a[phases]) * amperes / (a['price'] - b['price']) * 100
                   for a, b in ((special, basic), (basic, powerful))],
        'vat': tariff['vat'],
        'available': today >= AVAILABLE_FROM
    }
