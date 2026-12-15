"""
Comparison of the offers of electricity suppliers, based on the past consumption

All prices in this module are in ct/kWh and EUR per month with VAT, as they are advertised.
"""

from calendar import monthrange
from collections import defaultdict
from datetime import date, datetime, timedelta

from .costs import find_tariff, get_balancing, get_tariffs
from .db import BALANCING_SINCE, TIME_ZONE, local_date
from .grid import DEFAULT_VAT
from .queries import get_rows

# Offers for households published on https://www.energija24.lv/
OFFERS_DATE = '2026-12-16'

UNKNOWN_BALANCING = 'Not known if the balancing fee is included, so it is added.'


def _offer(supplier, name, kind, price, fee, balancing=True, **other):
    """
    Create an offer

    :param kind: fixed, dynamic (the price is the markup) or schedule (with other prices in
                 the periods of the schedule)
    :param balancing: True if the balancing capacity fee is charged separately
    """
    return {
        'supplier': supplier, 'name': name, 'type': kind, 'price': price, 'fee': fee,
        'balancing': balancing, 'exit_fee': 0, 'min_usage': None, 'max_usage': None,
        'tiers': [], 'schedule': [], 'note': '', **other
    }


def _period(days, hours, kind, price):
    """Create a period of a schedule, days are all, work or free."""
    return {'days': days, 'hours': hours, 'type': kind, 'price': price}


def _tier(usage, price, fee):
    """Create the prices valid from the monthly consumption in kWh."""
    return {'from': usage, 'price': price, 'fee': fee}


OFFERS = [
    _offer('Alexela', 'Garantētā, 24 months', 'fixed', 13.2, 1.97, exit_fee=40),
    _offer('Alexela', 'Garantētā, 12 months', 'fixed', 14.6, 1.97, exit_fee=20),
    _offer('Alexela', 'Elastīgais', 'fixed', 16.9, 1.97, note='The price can change each month.'),
    _offer('Alexela', 'Biržas cena', 'dynamic', 0.87, 1.97),
    _offer('Elektro VM', 'Fiksēts, 12 months', 'fixed', 18.15, 1.21),
    _offer('Elektro VM', 'Dinamiskais', 'dynamic', 1.4375, 1.21, False),
    _offer('Elektrum', 'Stabilais, 12 months', 'fixed', 17.061, 1.5, False, exit_fee=40),
    _offer('Elektrum', 'Saules enerģija, 24 months', 'fixed', 14.496, 3.5, False, exit_fee=79.99),
    _offer('Elektrum', 'Ekonomiskais', 'fixed', 15.851, 0, False, max_usage=200,
           note='The price can change twice a year.'),
    _offer('Elektrum', 'Izdevīgais 200', 'fixed', 15.113, 1, False, min_usage=200,
           note='The price can change twice a year.'),
    _offer('Elektrum', 'Izdevīgais 600', 'fixed', 14.774, 3, False, min_usage=600,
           note='The price can change twice a year.'),
    _offer('Elektrum', 'Dinamiskais', 'dynamic', 1.498, 1, False, tiers=[
        _tier(0, 0, 2.5), _tier(50, 1.498, 2), _tier(150, 1.498, 1.5), _tier(400, 1.498, 1)
    ], note='The prices depend on the consumption of the month.'),
    _offer('Elektrum', 'Nakts Dinamiskais', 'schedule', 14.395, 3.5, False,
           schedule=[_period('all', (22, 7), 'dynamic', 1.498)],
           note='Nord Pool price 22–07. Its markup is not known, the one of Dinamiskais is '
                'assumed. Available until 29 December 2026.'),
    _offer('Elementary', 'FIX, 12 months', 'fixed', 20.57, 0, exit_fee=None,
           note=UNKNOWN_BALANCING),
    _offer('Elementary', 'Dinamiskais', 'dynamic', 1.452, 0, exit_fee=None,
           tiers=[_tier(0, 1.452, 2.42), _tier(50, 1.452, 0)], note=UNKNOWN_BALANCING),
    _offer('Enefit', 'Fiksētais Zaļais, 6 months', 'fixed', 20, 2, exit_fee=18),
    _offer('Enefit', 'Fiksētais Zaļais, 12 months', 'fixed', 17.2, 2, exit_fee=36),
    _offer('Enefit', 'Fiksētais Zaļais, 18 months', 'fixed', 16.25, 2, exit_fee=54),
    _offer('Enefit', 'Fiksētais Zaļais, 24 months', 'fixed', 15.45, 2, exit_fee=72),
    _offer('Enefit', 'Fiksētais Zaļais Plus, 18 months', 'fixed', 15.4, 3.5, exit_fee=54),
    _offer('Enefit', 'Fiksētais Zaļais Plus, 24 months', 'fixed', 14.4, 3.5, exit_fee=72),
    _offer('Enefit', 'Dinamiskais', 'dynamic', 1.089, 2),
    _offer('Ignitis', 'Mierpilnais, 12 months', 'fixed', 14.64, 2),
    _offer('Ignitis', 'Mierpilnais, 24 months', 'fixed', 13.92, 2),
    _offer('Ignitis', 'Aktīvais', 'dynamic', 0.968, 2),
    _offer('Ignitis', 'Naksnīgais', 'schedule', 17.3, 2,
           schedule=[_period('all', (0, 6), 'fixed', 7.6)], note='7.60 ct every day 00–06.'),
    _offer('Ignitis', 'Rosīgais', 'schedule', 17.3, 2,
           schedule=[_period('work', (8, 17), 'fixed', 7.6)], note='7.60 ct on workdays 08–17.'),
    _offer('Ignitis', 'Brīvdienīgais', 'schedule', 17.3, 2,
           schedule=[_period('free', (9, 18), 'fixed', 7.6)],
           note='7.60 ct on weekends and public holidays 09–18.'),
    _offer('Ignitis', 'Mājīgais', 'schedule', 17.3, 2,
           schedule=[_period('all', (2, 6), 'fixed', 7.6), _period('all', (12, 16), 'fixed', 7.6)],
           note='7.60 ct every day 02–06 and 12–16.'),
    _offer('Tet', 'Stabilais+, 12 months', 'fixed', 18.587, 2, exit_fee=40, note=UNKNOWN_BALANCING),
    _offer('Tet', 'Stabilais+, 24 months', 'fixed', 16.461, 2, exit_fee=64,
           note=f'{UNKNOWN_BALANCING} The discount of 5 € in the first three months is not included.'),
    _offer('Tet', 'Dinamiskais+', 'dynamic', 0.944, 2, note=UNKNOWN_BALANCING),
    _offer('Virši', 'Fiksētā elektrība, 12 months', 'fixed', 14.7, 1.98, exit_fee=34),
    _offer('Virši', 'Fiksētā elektrība, 24 months', 'fixed', 13.35, 1.98, exit_fee=68),
    _offer('Virši', 'Dinamiskā elektrība', 'dynamic', 0.92, 1.98)
]


def _get_easter(year):
    """Get the date of Easter Sunday."""
    a, b, c = year % 19, year // 100, year % 100
    h = (19 * a + b - b // 4 - (b - (b + 8) // 25 + 1) // 3 + 15) % 30
    k = (32 + 2 * (b % 4) + 2 * (c // 4) - h - c % 4) % 7
    m = (a + 11 * h + 22 * k) // 451
    month, day = divmod(h + k - 7 * m + 114, 31)
    return date(year, month, day + 1)


def is_free_day(day):
    """Check if the day is a weekend or a public holiday in Latvia."""
    if day.weekday() >= 5:
        return True
    if (day.month, day.day) in ((1, 1), (5, 1), (5, 4), (6, 23), (6, 24), (11, 18),
                                (12, 24), (12, 25), (12, 26), (12, 31)):
        return True
    if day - _get_easter(day.year) in (timedelta(-2), timedelta(1)):
        return True
    # 4 May and 18 November are moved to Monday if they are on a weekend
    return day.weekday() == 0 and any(
        (moved.month, moved.day) in ((5, 4), (11, 18))
        for moved in (day - timedelta(1), day - timedelta(2)))


def get_own_offers(conn):
    """Get the offers added by the user."""
    return [
        _offer(row['supplier'], row['name'], row['type'], row['price'], row['fee'],
               bool(row['balancing']), exit_fee=None, note=row['note'], id=row['id'])
        for row in conn.execute('SELECT * FROM offers ORDER BY supplier, name')
    ]


class Usage:
    """Consumption of a month, grouped by the hour and the type of the day"""

    def __init__(self):
        self.groups = defaultdict(lambda: [0, 0])
        self.days = set()

    def add(self, row, day, hour, is_free):
        """Add a reading."""
        group = self.groups[hour, is_free]
        group[0] += row['consumed']
        # Nord Pool prices are in EUR/MWh
        group[1] += row['consumed'] * row['price'] / 1000
        self.days.add(day)

    @property
    def consumed(self):
        """Get the consumption in kWh."""
        return sum(consumed for consumed, _ in self.groups.values())


def _get_usage(conn, meter, first, last, today):
    months = defaultdict(Usage)
    free_days = {}
    unpriced = 0
    for row in get_rows(conn, meter, first, last):
        day = local_date(row['start'])
        if row['consumed'] is None or day >= today:
            continue
        if row['price'] is None:
            unpriced += row['interval']
            continue
        if day not in free_days:
            free_days[day] = is_free_day(day)
        hour = datetime.fromtimestamp(row['start'], TIME_ZONE).hour
        months[day.replace(day=1)].add(row, day, hour, free_days[day])
    return months, unpriced / 3600


def _in_period(period, hour, is_free):
    if period['days'] != 'all' and (period['days'] == 'free') != is_free:
        return False
    first, last = period['hours']
    return first <= hour < last if first < last else hour >= first or hour < last


def _get_energy_cost(offer, price, usage, tax):
    """Get the cost of the electricity of a month in EUR."""
    total = 0
    for (hour, is_free), (consumed, market) in usage.groups.items():
        rule = next((period for period in offer['schedule'] if _in_period(period, hour, is_free)),
                    {'type': offer['type'], 'price': price})
        total += consumed * rule['price'] / 100
        if rule['type'] == 'dynamic':
            total += market * tax
    return total


def _get_cost(offer, months, balancing, tax):
    total = 0
    for start, usage in months.items():
        days = monthrange(start.year, start.month)[1]
        part = len(usage.days) / days
        prices = offer
        for tier in offer['tiers']:
            if usage.consumed / part >= tier['from']:
                prices = tier
        total += _get_energy_cost(offer, prices['price'], usage, tax) + prices['fee'] * part
        if offer['balancing']:
            total += usage.consumed * balancing.get(start.isoformat()[:7], 0) / 100 * tax
    return total


def _get_current(tariff):
    """Get the current contract as an offer."""
    if tariff is None:
        return None
    tax = 1 + tariff['vat'] / 100
    prefix, price = ('fixed', 'fixed_price') if tariff['contract'] == 'fixed' else ('dynamic', 'markup')
    return _offer('', 'Your current contract', prefix, tariff[price] * tax,
                  tariff[f'{prefix}_fee'] * tax, tariff[f'{prefix}_balancing'], exit_fee=None)


def compare_offers(conn, meter, first, last, today=None):
    """
    Calculate the costs of the past consumption with the current offers, without grid fees

    Own offers replace the included ones with the same supplier and name.

    :return: offers with the cost in EUR with VAT, the cheapest first
    """
    today = today or datetime.now(TIME_ZONE).date()
    tariff = find_tariff(get_tariffs(conn, meter), today)
    tax = 1 + (tariff['vat'] if tariff else DEFAULT_VAT) / 100
    balancing = get_balancing(conn)
    months, unpriced = _get_usage(conn, meter, first, last, today)

    length = sum(len(usage.days) / monthrange(start.year, start.month)[1]
                 for start, usage in months.items())
    consumed = sum(usage.consumed for usage in months.values())
    average = consumed / length if length else 0

    def calculate(offer):
        cost = _get_cost(offer, months, balancing, tax)
        return {
            **offer,
            'cost': cost,
            'monthly': cost / length if length else None,
            'average_price': cost / consumed * 100 if consumed else None,
            'suitable': (offer['min_usage'] is None or average >= offer['min_usage'])
                        and (offer['max_usage'] is None or average <= offer['max_usage'])
        }

    own = get_own_offers(conn)
    replaced = {(offer['supplier'].lower(), offer['name'].lower()) for offer in own}
    offers = own + [offer for offer in OFFERS
                    if (offer['supplier'].lower(), offer['name'].lower()) not in replaced]
    current = _get_current(tariff)
    return {
        'offers': sorted(map(calculate, offers), key=lambda offer: offer['cost']) if months else [],
        'current': calculate(current) if current and months else None,
        'consumed': consumed,
        'average_usage': average,
        'months': length,
        'unpriced_hours': unpriced,
        'months_without_balancing': [name for name in (month.isoformat()[:7] for month in sorted(months))
                                     if name >= BALANCING_SINCE and name not in balancing],
        'offers_date': OFFERS_DATE
    }
