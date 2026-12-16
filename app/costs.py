"""
Comparison of a fixed price and the Nord Pool price, including the grid fees
"""

from bisect import bisect_right
from calendar import monthrange
from collections import defaultdict
from datetime import date, datetime

from .db import BALANCING_SINCE, TIME_ZONE, local_date
from .neto import get_shares
from .queries import get_covered, get_missing, get_rows

# Prices are in ct/kWh and fees in EUR per month, all without VAT
FIELDS = ('contract', 'fixed_price', 'fixed_fee', 'markup', 'dynamic_fee',
          'grid_price', 'grid_fee', 'vat', 'fixed_balancing', 'dynamic_balancing', 'support')


def get_tariffs(conn, meter):
    """Get the tariffs of a meter, ordered by the date from which they are valid."""
    return [{
        **row,
        **{name: bool(row[name]) for name in ('fixed_balancing', 'dynamic_balancing')}
    } for row in conn.execute(
        f"SELECT valid_from, {', '.join(FIELDS)} FROM tariffs WHERE meter = ? ORDER BY valid_from",
        (meter,)
    )]


def save_tariff(conn, meter, valid_from, values):
    """Add or replace a tariff."""
    conn.execute(
        f"INSERT OR REPLACE INTO tariffs (meter, valid_from, {', '.join(FIELDS)}) "
        f"VALUES (?, ?{', ?' * len(FIELDS)})",
        (meter, valid_from.isoformat(), *(values[field] for field in FIELDS))
    )


def get_balancing(conn):
    """Get the balancing capacity fee of each month, ct/kWh."""
    return {row['month']: row['price']
            for row in conn.execute('SELECT month, price FROM balancing ORDER BY month')}


def find_tariff(tariffs, day):
    """Get the tariff valid on a day."""
    index = bisect_right([tariff['valid_from'] for tariff in tariffs], day.isoformat())
    return tariffs[index - 1] if index else None


class Costs:
    """
    Costs of one period in EUR, the energy is split by the tariff that was valid
    """

    def __init__(self):
        self.consumed = 0
        self.paid = 0
        self.support = 0
        self.parts = defaultdict(float)
        self.has_fixed = True

    def add_energy(self, tariff, consumed, share, price, balancing):
        """
        Add a reading, the price is in EUR/MWh and the balancing fee in ct/kWh

        :param share: part of the consumption to pay for, less than 1 with NETO accounting.
                      Grid fees are paid for all the consumption.
        """
        paid = consumed * share
        self.consumed += consumed
        self.paid += paid
        self._add('dynamic_energy', paid * (price / 10 + tariff['markup']) / 100, tariff)
        self._add('grid', consumed * tariff['grid_price'] / 100, tariff)
        for option in ('fixed', 'dynamic'):
            if tariff[f'{option}_balancing']:
                self._add(f'{option}_balancing', paid * balancing / 100, tariff)
        if tariff['fixed_price'] is None:
            self.has_fixed = False
        else:
            self._add('fixed_energy', paid * tariff['fixed_price'] / 100, tariff)

    def add_day(self, tariff, day):
        """Add the part of the monthly fees for one day."""
        days = monthrange(day.year, day.month)[1]
        self._add('dynamic_fee', tariff['dynamic_fee'] / days, tariff)
        self._add('fixed_fee', tariff['fixed_fee'] / days, tariff)
        self._add('grid', tariff['grid_fee'] / days, tariff)
        self.support += tariff['support'] / days

    def add(self, other):
        """Add the costs of another period."""
        self.consumed += other.consumed
        self.paid += other.paid
        self.support += other.support
        self.has_fixed = self.has_fixed and other.has_fixed
        for name, value in other.parts.items():
            self.parts[name] += value

    def get_amount(self, name):
        """Get the amount without VAT that can be covered by the state support."""
        return sum(self.parts[part]
                   for part in (f'{name}_energy', f'{name}_fee', f'{name}_balancing', 'grid'))

    def apply_support(self, shares):
        """Subtract the covered part of the amount, VAT is paid for the full amount."""
        for name, share in shares.items():
            self.parts[f'{name}_support'] = self.get_amount(name) * share

    def _add(self, name, value, tariff):
        self.parts[name] += value
        self.parts[f'{name}_vat'] += value * tariff['vat'] / 100

    def _get_option(self, name):
        names = f'{name}_energy', f'{name}_fee', f'{name}_balancing', 'grid'
        energy, fee, balancing, grid = (self.parts[part] for part in names)
        vat = sum(self.parts[f'{part}_vat'] for part in names)
        support = self.parts[f'{name}_support']
        return {
            'energy': energy, 'fee': fee, 'balancing': balancing, 'grid': grid, 'vat': vat,
            'support': support,
            'total': energy + fee + balancing + grid + vat - support,
            'price': energy / self.paid * 100 if self.paid else None
        }

    def as_dict(self):
        """Get both options, the difference is positive if Nord Pool is more expensive."""
        dynamic = self._get_option('dynamic')
        fixed = self._get_option('fixed') if self.has_fixed else None
        return {
            'consumed': self.consumed,
            'paid': self.paid,
            'fixed': fixed,
            'dynamic': dynamic,
            'difference': dynamic['total'] - fixed['total'] if fixed else None
        }


def _sum_months(rows, tariffs, balancing, shares):
    """
    Sum the costs of the readings by month

    :return: costs by the first day of the month, seconds without a price, days without a
             tariff, months without the balancing fee
    """
    months = defaultdict(Costs)
    days = {}
    unpriced = 0
    without_tariff = set()
    without_balancing = set()
    for row in rows:
        if row['consumed'] is None:
            continue
        day = local_date(row['start'])
        tariff = days.get(day) or find_tariff(tariffs, day)
        if tariff is None:
            without_tariff.add(day)
            continue
        if row['price'] is None:
            unpriced += row['interval']
            continue
        costs = months[day.replace(day=1)]
        name = day.isoformat()[:7]
        if name >= BALANCING_SINCE and name not in balancing \
                and (tariff['fixed_balancing'] or tariff['dynamic_balancing']):
            without_balancing.add(name)
        costs.add_energy(tariff, row['consumed'], shares.get(name, 1), row['price'],
                         balancing.get(name, 0))
        if day not in days:
            costs.add_day(tariff, day)
        days[day] = tariff
    return months, unpriced, without_tariff, without_balancing


def _get_support_shares(months):
    """
    Get the part of each month that is covered by the state support for protected users

    The support can not be larger than the amount without VAT. The rest is used in the next
    months and is deleted at the end of the year.

    :param months: costs of the full months since the start of a year
    :return: numbers from 0 to 1 for both options by month
    """
    result = {}
    saved = {}
    year = None
    for start, costs in sorted(months.items()):
        if start.year != year:
            year, saved = start.year, {'fixed': 0, 'dynamic': 0}
        result[start] = {}
        for name in saved:
            # Without a fixed price only the costs of Nord Pool are known
            known = name if costs.has_fixed else 'dynamic'
            amount = max(costs.get_amount(known), 0)
            available = saved[name] + costs.support
            used = min(available, amount)
            saved[name] = available - used
            result[start][name] = used / amount if amount else 0
    return result


def get_costs(conn, meter, first, last, today=None):
    """
    Compare the costs of each month between two dates

    Only the consumed electricity is included. Readings without a Nord Pool price or a
    tariff are left out of both options. Monthly fees and the state support are counted for
    the days with readings.
    """
    today = today or datetime.now(TIME_ZONE).date()
    tariffs = get_tariffs(conn, meter)
    balancing = get_balancing(conn)
    shares = get_shares(conn, meter)
    rows = get_rows(conn, meter, first, last)

    months, unpriced, without_tariff, without_balancing = \
        _sum_months(rows, tariffs, balancing, shares)

    if any(tariff['support'] for tariff in tariffs):
        # The support depends on the full months and on the rest of the earlier ones
        full = get_rows(conn, meter, date(first.year, 1, 1),
                        last.replace(day=monthrange(last.year, last.month)[1]))
        support = _get_support_shares(_sum_months(full, tariffs, balancing, shares)[0])
        for start, costs in months.items():
            costs.apply_support(support[start])

    totals = Costs()
    for costs in months.values():
        totals.add(costs)

    covered = get_covered(rows)
    result = []
    for start, costs in sorted(months.items()):
        end = date(start.year, start.month, monthrange(start.year, start.month)[1])
        result.append({
            'month': start.isoformat()[:7],
            'complete': first <= start and end <= last and end < today
                        and not get_missing(covered, start, end, today)
                        and not any(start <= day <= end for day in without_tariff),
            **costs.as_dict()
        })

    current = find_tariff(tariffs, min(last, today))
    return {
        'contract': current and current['contract'],
        'neto': bool(shares),
        'support': totals.support > 0,
        'months': result,
        'totals': totals.as_dict() if months else None,
        'missing': get_missing(covered, max(first, min(covered, default=first)), last, today),
        'unpriced_hours': unpriced / 3600,
        'days_without_tariff': len(without_tariff),
        'months_without_balancing': sorted(without_balancing)
    }
