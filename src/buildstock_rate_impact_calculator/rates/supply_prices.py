"""Which rates are delivery-only, and the supply price that goes with them.

In states with retail choice, many URDB rates cover delivery only. The rate
file does not say so reliably, and it does not hold the supply price. Two
tables fill that in:

* ``delivery_only_tariffs.csv``: the rates that cover delivery only, by state
  and URDB label, each with the supply price class it takes (``small``,
  ``medium``, ``large`` or ``all``).
* ``supply_prices.csv``: the monthly supply price of each utility and class.

A small third file, ``supply_class_schedules.csv``, names the rate schedules
each class covers. It only settles which class a building moves to when two
classes cover the same sizes (BGE's ``medium`` for Schedules G and GS, and
``medium_gl`` for GL and P).

A fourth file, ``bundled_or_unknown_tariffs.csv``, lists the rates that were
looked at and are not known to be delivery-only: ``bundled`` (the price already
holds supply) or ``unknown`` (it could not be told). It changes no price. With
it, :func:`find_supply_status` can tell a complete bill from one that may be too
low.

A fifth file, ``supply_charges_by_rate.csv``, holds supply charges that go with
the rate, not with its class, some of them on part of the use only (Delmarva's
transmission in Maryland). They come on top of the class price.

BRIC ships a copy of these tables (``data/supply/``) and uses it by default.
Every function here takes the tables as an input, so a user can pass their own
files instead: the tables are data, and the steps below are the workflow.

The tables and the rules come from ComStock's ``utility_bills`` measure, branch
``utility-bills/supply-and-rate-eligibility`` (``resources/supply/`` and
``measure.rb``): the same two file layouts, and the same rule for the price
class of a building (:func:`supply_class_for`).

Typical use, together with the supply charge of the bill calculator::

    tables = load_supply_tables()
    price = find_supply_price(tables, "NY", 13573, label, peak_kw=80, year=2024)
    record = {"bldg_id": 1, "upgrade": 0, "load_array": load, **price.record_keys()}
"""

import csv
from dataclasses import dataclass, field
from importlib.resources import files
from pathlib import Path
from typing import Any

_DATA_PKG = "buildstock_rate_impact_calculator.data"
_TARIFFS_FILE = "delivery_only_tariffs.csv"
_PRICES_FILE = "supply_prices.csv"
_SCHEDULES_FILE = "supply_class_schedules.csv"
_STATUS_FILE = "bundled_or_unknown_tariffs.csv"
_CHARGES_FILE = "supply_charges_by_rate.csv"

# What the status table may say. A delivery-only rate needs a supply class, so
# it belongs in the list of delivery-only rates instead.
_STATUSES = ("bundled", "unknown")

PathLike = str | Path
ClassKey = tuple[str, str, str]  # (state, utility EIA id, supply class)


@dataclass
class SupplyClass:
    """One supply price class of one utility: its size limits and its prices."""

    min_kw: float | None
    max_kw: float | None
    # year -> month (1 to 12) -> price
    usd_per_kwh: dict[int, dict[int, float]] = field(default_factory=dict)
    usd_per_kw_month: dict[int, dict[int, float]] = field(default_factory=dict)
    # Rate schedule codes the class covers, such as {"GL"}; may be empty
    schedule_codes: frozenset[str] = frozenset()

    @property
    def sized_by_demand(self) -> bool:
        return self.min_kw is not None or self.max_kw is not None

    def holds(self, peak_kw: float) -> bool:
        """Whether a building with this peak falls inside the class's limits."""
        above_min = self.min_kw is None or peak_kw >= self.min_kw
        below_max = self.max_kw is None or peak_kw < self.max_kw
        return above_min and below_max

    def prices_for(self, year: int) -> tuple[list[float], list[float], int] | None:
        """The 12 monthly prices of a year, with missing months carried forward.

        A month with no price in the year takes the same month of the latest
        earlier year that has one. A later year is never used.

        Returns:
            The prices per kWh, the prices per kW and the number of months
            taken from an earlier year; or ``None`` if a month has no price in
            the year or any year before it.
        """
        per_kwh, per_kw, carried = [], [], 0
        for month in range(1, 13):
            priced = [
                y
                for y, months in self.usd_per_kwh.items()
                if y <= year and month in months
            ]
            if not priced:
                return None
            source = max(priced)
            carried += source != year
            per_kwh.append(self.usd_per_kwh[source][month])
            per_kw.append(self.usd_per_kw_month.get(source, {}).get(month, 0.0))
        return per_kwh, per_kw, carried


@dataclass
class RateCharge:
    """A supply charge of one rate, on top of its class price."""

    first_kwh: float | None  # the price per kWh covers this much a month; None: all
    above_kw: float | None  # the price per kW covers the peak above this; None: all
    # (year, month) -> ($ per kWh, $ per kW)
    prices: dict[tuple[int, int], tuple[float, float]] = field(default_factory=dict)

    def for_year(self, year: int) -> dict[str, Any] | None:
        """The charge as the bill calculator takes it, or ``None`` if a month has none.

        A month with no price in the year takes the same month of the latest
        earlier year, as the class prices do.
        """
        months = []
        for month in range(1, 13):
            years = [y for y, m in self.prices if m == month and y <= year]
            if not years:
                return None
            months.append(self.prices[(max(years), month)])
        return {
            "usd_per_kwh": [per_kwh for per_kwh, _ in months],
            "first_kwh": self.first_kwh,
            "usd_per_kw_month": [per_kw for _, per_kw in months],
            "above_kw": self.above_kw,
        }


@dataclass
class SupplyTables:
    """The supply tables, read into memory."""

    # (state, URDB label) -> supply class of the rate
    delivery_only: dict[tuple[str, str], str]
    classes: dict[ClassKey, SupplyClass]
    # (state, URDB label) -> "bundled" or "unknown"
    other_status: dict[tuple[str, str], str] = field(default_factory=dict)
    # (state, URDB label) -> the rate's own supply charge
    charges_by_rate: dict[tuple[str, str], RateCharge] = field(default_factory=dict)


@dataclass
class SupplyPrice:
    """What the tables say about one rate for one building.

    ``delivery_only`` tells whether the rate is in the list of delivery-only
    rates. When it is and a price was found, ``usd_per_kwh`` and
    ``usd_per_kw_month`` hold the 12 monthly prices. When it is and no price
    was found, they are ``None``: the rate cannot be billed in full.
    ``months_from_earlier_years`` counts the months whose price was carried
    forward from an earlier year, because the year asked for has none.
    ``extra_charge`` is the rate's own supply charge on top of that price, if it
    has one.
    """

    delivery_only: bool
    supply_class: str | None = None
    usd_per_kwh: list[float] | None = None
    usd_per_kw_month: list[float] | None = None
    months_from_earlier_years: int = 0
    extra_charge: dict[str, Any] | None = None

    @property
    def has_price(self) -> bool:
        return self.usd_per_kwh is not None

    @property
    def missing_price(self) -> bool:
        """A delivery-only rate with no supply price: its bill would be too low."""
        return self.delivery_only and not self.has_price

    def record_keys(self) -> dict[str, Any]:
        """The supply price as the keys a load record takes; empty if none."""
        if not self.has_price:
            return {}
        keys: dict[str, Any] = {
            "supply_usd_per_kwh": self.usd_per_kwh,
            "supply_usd_per_kw_month": self.usd_per_kw_month,
        }
        if self.extra_charge is not None:
            keys["supply_extra_charge"] = self.extra_charge
        return keys


def _utility_id(eiaid: str | float) -> str:
    """One spelling for a utility's EIA id, whether it came as 4176 or "4176"."""
    return str(int(float(eiaid)))


def _number(text: str | None) -> float | None:
    return float(text) if text not in (None, "") else None


def _open_table(path: PathLike | None, bundled_name: str):
    if path is not None:
        return Path(path).open("r", encoding="utf-8", newline="")
    bundled = files(_DATA_PKG).joinpath("supply", bundled_name)
    return bundled.open("r", encoding="utf-8", newline="")


def _read_charges(path: PathLike | None) -> dict[tuple[str, str], RateCharge]:
    charges: dict[tuple[str, str], RateCharge] = {}
    with _open_table(path, _CHARGES_FILE) as fh:
        for row in csv.DictReader(fh):
            key = (row["state"], row["label"])
            limits = _number(row["first_kwh"]), _number(row["above_kw"])
            charge = charges.setdefault(key, RateCharge(*limits))
            if limits != (charge.first_kwh, charge.above_kw):
                raise ValueError(
                    f"rate {row['label']} ({row['state']}) has more than one "
                    "first_kwh or above_kw; a rate can have one of each"
                )
            charge.prices[(int(row["year"]), int(row["month"]))] = (
                _number(row["usd_per_kwh"]) or 0.0,
                _number(row["usd_per_kw_month"]) or 0.0,
            )
    return charges


def load_supply_tables(
    tariffs_csv: PathLike | None = None,
    prices_csv: PathLike | None = None,
    *,
    schedules_csv: PathLike | None = None,
    status_csv: PathLike | None = None,
    charges_csv: PathLike | None = None,
) -> SupplyTables:
    """Read the supply tables.

    Args:
        tariffs_csv: A list of delivery-only rates, with the columns ``state``,
            ``label`` and ``supply_class``. Default: the copy shipped with BRIC.
        prices_csv: Monthly supply prices, with the columns ``state``,
            ``eiaid``, ``supply_class``, ``class_min_kw``, ``class_max_kw``,
            ``year``, ``month``, ``supply_usd_per_kwh`` and
            ``supply_usd_per_kw_month``. Default: the copy shipped with BRIC.
        schedules_csv: The rate schedule codes of each class, with the columns
            ``state``, ``eiaid``, ``supply_class`` and ``schedule_codes``
            (codes separated by ``;``). Default: the copy shipped with BRIC,
            but only together with BRIC's own prices; with a user's own
            prices and no file here, the classes carry no codes.
        status_csv: Rates sorted as bundled or unknown, with the columns
            ``state``, ``label`` and ``supply_status``. Default: the copy
            shipped with BRIC.
        charges_csv: Supply charges that go with a rate, with the columns
            ``state``, ``label``, ``year``, ``month``, ``usd_per_kwh``,
            ``first_kwh``, ``usd_per_kw_month`` and ``above_kw``. An empty limit
            means all of the use. Default: the copy shipped with BRIC, but only
            together with BRIC's own prices, because a user's own prices may
            already hold these charges.

    Returns:
        The tables, for :func:`find_supply_price` and :func:`find_supply_status`.

    Raises:
        ValueError: If a ``supply_status`` is not ``bundled`` or ``unknown``, or
            if a rate's charges have more than one limit of a kind.
    """
    delivery_only: dict[tuple[str, str], str] = {}
    with _open_table(tariffs_csv, _TARIFFS_FILE) as fh:
        for row in csv.DictReader(fh):
            delivery_only[(row["state"], row["label"])] = row["supply_class"]

    classes: dict[ClassKey, SupplyClass] = {}
    with _open_table(prices_csv, _PRICES_FILE) as fh:
        for row in csv.DictReader(fh):
            per_kwh = _number(row["supply_usd_per_kwh"])
            if per_kwh is None:
                continue
            key = (row["state"], _utility_id(row["eiaid"]), row["supply_class"])
            if key not in classes:
                classes[key] = SupplyClass(
                    min_kw=_number(row.get("class_min_kw")),
                    max_kw=_number(row.get("class_max_kw")),
                )
            year, month = int(row["year"]), int(row["month"])
            classes[key].usd_per_kwh.setdefault(year, {})[month] = per_kwh
            per_kw = _number(row.get("supply_usd_per_kw_month")) or 0.0
            classes[key].usd_per_kw_month.setdefault(year, {})[month] = per_kw

    if schedules_csv is not None or prices_csv is None:
        with _open_table(schedules_csv, _SCHEDULES_FILE) as fh:
            for row in csv.DictReader(fh):
                key = (row["state"], _utility_id(row["eiaid"]), row["supply_class"])
                if key in classes:
                    codes = (row.get("schedule_codes") or "").split(";")
                    classes[key].schedule_codes = frozenset(
                        c.strip().upper() for c in codes if c.strip()
                    )

    other_status: dict[tuple[str, str], str] = {}
    with _open_table(status_csv, _STATUS_FILE) as fh:
        for row in csv.DictReader(fh):
            status = row["supply_status"]
            if status not in _STATUSES:
                raise ValueError(
                    f"supply_status of rate {row['label']} ({row['state']}) is "
                    f"{status!r}; it must be one of {', '.join(_STATUSES)}"
                )
            other_status[(row["state"], row["label"])] = status

    charges_by_rate = {}
    if charges_csv is not None or prices_csv is None:
        charges_by_rate = _read_charges(charges_csv)
    return SupplyTables(
        delivery_only=delivery_only,
        classes=classes,
        other_status=other_status,
        charges_by_rate=charges_by_rate,
    )


def find_supply_status(tables: SupplyTables, state: str, label: str) -> str:
    """Whether a rate's own price holds the electricity supply.

    Args:
        tables: From :func:`load_supply_tables`.
        state: Two-letter state the building is billed in.
        label: URDB label of the rate.

    Returns:
        One of four answers:

        * ``"delivery_only"``: supply is billed apart. :func:`find_supply_price`
          gives its price. A rate in both tables gets this answer.
        * ``"bundled"``: the price already holds supply; the bill is complete.
        * ``"unknown"``: looked at, but it could not be told. The bill may be
          too low.
        * ``"not_sorted"``: in neither table.
    """
    if (state, label) in tables.delivery_only:
        return "delivery_only"
    return tables.other_status.get((state, label), "not_sorted")


def supply_class_for(
    classes: dict[str, SupplyClass], tariff_class: str, peak_kw: float
) -> str | None:
    """The supply class of one building on a delivery-only rate.

    The rate's own class stands, unless the utility sets its classes by demand:

    * A building outside the limits of the rate's class moves to the class
      whose limits hold its peak. If several do, the one that shares a rate
      schedule code with the rate's class, then the first by name.
    * A building in a class with no limits moves to a class that starts above
      0 kW and that its peak reaches (for example hourly-priced service from
      100 kW). If several do, the one that starts highest, then the first by
      name.

    Args:
        classes: The classes of the building's utility, by class name.
        tariff_class: The class the rate takes in the list of delivery-only rates.
        peak_kw: The building's highest hourly load in the year, in kW.

    Returns:
        The class name, or ``None`` if the utility has no class to give.
    """
    if not classes:
        return None
    own = classes.get(tariff_class)
    sized = {name: c for name, c in classes.items() if c.sized_by_demand}

    if own is not None and own.sized_by_demand:
        if own.holds(peak_kw):
            return tariff_class
        # A shared schedule code first, then the name, so the pick does not
        # depend on the order of the rows.
        holding = [name for name in sized if sized[name].holds(peak_kw)]
        if not holding:
            return tariff_class

        def shares_no_code(name: str) -> bool:
            return not own.schedule_codes & sized[name].schedule_codes

        return min(holding, key=lambda name: (shares_no_code(name), name))

    reached = [
        (c.min_kw, name)
        for name, c in sized.items()
        if (c.min_kw or 0) > 0 and c.holds(peak_kw)
    ]
    if reached:
        # The highest start first, then the name, as above.
        return min(reached, key=lambda c: (-c[0], c[1]))[1]
    return tariff_class if own is not None else None


def find_supply_price(
    tables: SupplyTables,
    state: str,
    eiaid: str | int,
    label: str,
    peak_kw: float,
    year: int,
) -> SupplyPrice:
    """Look up whether a rate is delivery-only, and its supply price.

    Args:
        tables: From :func:`load_supply_tables`.
        state: Two-letter state the building is billed in.
        eiaid: EIA id of the building's electric utility.
        label: URDB label of the rate.
        peak_kw: The building's highest hourly load in the year, in kW.
        year: The year whose 12 monthly prices to use. A month with no price
            in that year takes the same month of the latest earlier year that
            has one.

    Returns:
        A :class:`SupplyPrice`. For a rate that is not in the list,
        ``delivery_only`` is False. For a listed rate with no price for the
        utility and class, in some month of the year and every year before,
        ``missing_price`` is True.
    """
    tariff_class = tables.delivery_only.get((state, label))
    if tariff_class is None:
        return SupplyPrice(delivery_only=False)

    utility = _utility_id(eiaid)
    # Only classes with a price for every month, from the year or an earlier
    # one, take part.
    classes, prices = {}, {}
    for (st, util, name), c in tables.classes.items():
        if st == state and util == utility:
            found = c.prices_for(year)
            if found is not None:
                classes[name], prices[name] = c, found
    supply_class = supply_class_for(classes, tariff_class, peak_kw)
    if supply_class not in prices:
        return SupplyPrice(delivery_only=True, supply_class=supply_class)
    per_kwh, per_kw, carried = prices[supply_class]
    charge = tables.charges_by_rate.get((state, label))
    return SupplyPrice(
        delivery_only=True,
        supply_class=supply_class,
        usd_per_kwh=per_kwh,
        usd_per_kw_month=per_kw,
        months_from_earlier_years=carried,
        extra_charge=charge.for_year(year) if charge is not None else None,
    )
