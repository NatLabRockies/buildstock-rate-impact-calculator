"""Supply charge for electric rates that cover delivery only.

In states with retail choice, a utility's rate often covers only the wires
(delivery). The electricity itself (supply) is bought apart, from the
utility's default service or from another supplier, and is not in the rate.
This module bills that supply part from monthly prices, so it can be added to
the delivery bill.

The method is the one ComStock's ``utility_bills`` measure uses on its branch
``utility-bills/supply-and-rate-eligibility`` (``resources/calc_elec_bill.py``):
each month's kWh times that month's price per kWh, plus each month's peak kW
times that month's price per kW, on the calendar months PySAM uses (hour 0 is
January 1, 365 days).
"""

import math
from typing import List, Optional, Sequence, Tuple

import numpy as np

DAYS_PER_MONTH = (31, 28, 31, 30, 31, 30, 31, 31, 30, 31, 30, 31)
HOURS_PER_MONTH = tuple(24 * days for days in DAYS_PER_MONTH)


def twelve_prices(prices: Optional[Sequence[float]], name: str) -> List[float]:
    """Return 12 monthly prices as floats; ``None`` means no charge (zeros).

    Raises:
        ValueError: If ``prices`` is given and does not hold 12 values, or if
            one of them is not a finite number (NaN or infinity).
    """
    if prices is None:
        return [0.0] * 12
    values = [float(p) for p in prices]
    if len(values) != 12:
        raise ValueError(
            f"{name} needs 12 monthly values (January to December), got {len(values)}"
        )
    for month, value in enumerate(values, start=1):
        if not math.isfinite(value):
            raise ValueError(
                f"{name} has a price that is not a number: {value} in month {month}"
            )
    return values


def monthly_supply_charges(
    hourly_kwh: Sequence[float],
    usd_per_kwh: Optional[Sequence[float]] = None,
    usd_per_kw_month: Optional[Sequence[float]] = None,
) -> Tuple[List[float], List[float]]:
    """Bill supply for one year of hourly load.

    Args:
        hourly_kwh: 8,760 hourly values, starting January 1 at 00:00.
        usd_per_kwh: 12 monthly supply prices in $/kWh.
        usd_per_kw_month: 12 monthly supply prices in $/kW, charged on each
            month's highest hourly load. Most supply prices have none.

    Returns:
        ``(energy, demand)``: the supply energy charge and the supply demand
        charge of each month, in dollars, 12 values each.
    """
    load = np.asarray(hourly_kwh, dtype=float)
    per_kwh = twelve_prices(usd_per_kwh, "supply_usd_per_kwh")
    per_kw = twelve_prices(usd_per_kw_month, "supply_usd_per_kw_month")
    energy: List[float] = []
    demand: List[float] = []
    start = 0
    for month, hours in enumerate(HOURS_PER_MONTH):
        month_load = load[start : start + hours]
        energy.append(float(month_load.sum()) * per_kwh[month])
        demand.append(float(month_load.max()) * per_kw[month])
        start += hours
    return energy, demand
