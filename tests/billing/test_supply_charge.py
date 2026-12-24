"""Supply charge on delivery-only rates.

A rate that covers delivery only leaves out the cost of the electricity
itself. ``UtilityBillCalculator.calculate_batch_bills`` takes that supply price
on the load record (12 monthly values) and adds the charge to the bill.

The example used in most tests: a building that draws a flat 10 kW all year,
on a delivery rate of 5 cents per kWh with no other charge.
"""

import ast

import numpy as np
import pytest

from buildstock_rate_impact_calculator.billing.calculator import UtilityBillCalculator
from buildstock_rate_impact_calculator.billing.supply import monthly_supply_charges
from buildstock_rate_impact_calculator.rates.rate_builder import UrdbRateBuilder

DAYS = (31, 28, 31, 30, 31, 30, 31, 31, 30, 31, 30, 31)
# kWh of a flat 10 kW load in each month: 10 kW x 24 hours x the days.
MONTHLY_KWH = [10 * 24 * d for d in DAYS]
# Supply price in $/kWh: 12 cents in January to March, 10 cents in July to
# September, 8 cents in the other months.
SUPPLY_USD_PER_KWH = [0.12] * 3 + [0.08] * 3 + [0.10] * 3 + [0.08] * 3
SUPPLY_BY_HAND = sum(k * p for k, p in zip(MONTHLY_KWH, SUPPLY_USD_PER_KWH))  # $8,313.60
DELIVERY_BY_HAND = 87_600 * 0.05  # $4,380


def _delivery_rate() -> dict:
    return (
        UrdbRateBuilder(validate_pysam=False)
        .basic_info("Test Delivery Rate", "Test Utility", "Commercial")
        .simple_flat_rate(0.05)
        .to_pysam_dict()
    )


def _record(**extra) -> dict:
    return {"bldg_id": 1, "upgrade": 0, "load_array": np.full(8760, 10.0), **extra}


def _bill(records: list, rate: dict | None = None):
    return UtilityBillCalculator().calculate_batch_bills(records, rate or _delivery_rate())


# ── The arithmetic on its own ────────────────────────────────────────────────


def test_supply_energy_charge_is_each_months_kwh_times_its_price():
    energy, demand = monthly_supply_charges(np.full(8760, 10.0), SUPPLY_USD_PER_KWH)
    assert energy == pytest.approx([k * p for k, p in zip(MONTHLY_KWH, SUPPLY_USD_PER_KWH)])
    assert demand == [0.0] * 12


def test_supply_demand_charge_is_each_months_peak_times_its_price():
    """A peak of 40 kW in one hour of March only, on top of a flat 10 kW."""
    load = np.full(8760, 10.0)
    load[(31 + 28) * 24 + 100] = 40.0  # an hour in March
    _, demand = monthly_supply_charges(load, None, [2.0] * 12)
    assert demand == pytest.approx([20.0, 20.0, 80.0] + [20.0] * 9)


def test_supply_prices_must_have_12_months():
    with pytest.raises(ValueError, match="12 monthly values"):
        monthly_supply_charges(np.full(8760, 10.0), [0.10] * 11)


@pytest.mark.parametrize("key", ["supply_usd_per_kwh", "supply_usd_per_kw_month"])
@pytest.mark.parametrize("bad", [float("nan"), float("inf"), float("-inf")])
def test_supply_price_that_is_not_a_number_stops_the_run(key, bad):
    """One such month would turn the whole annual bill into NaN or infinity."""
    with pytest.raises(ValueError, match=f"{key} has a price .* in month 12"):
        _bill([_record(**{key: [0.10] * 11 + [bad]})])


# ── Through the bill calculator ──────────────────────────────────────────────


def test_bill_with_supply_is_delivery_plus_supply():
    row = _bill([_record(supply_usd_per_kwh=SUPPLY_USD_PER_KWH)]).row(0, named=True)
    assert row["error"] is None
    assert row["electricity_annual_supply_energy_charge"] == pytest.approx(SUPPLY_BY_HAND)
    assert row["electricity_annual_supply_demand_charge"] == 0.0
    assert row["electricity_annual_bill"] == pytest.approx(
        DELIVERY_BY_HAND + SUPPLY_BY_HAND, rel=1e-6
    )
    # The rate's own energy charge is still the delivery part alone.
    assert row["electricity_annual_energy_charge"] == pytest.approx(DELIVERY_BY_HAND, rel=1e-6)


def test_charges_add_up_to_the_annual_bill():
    """Fixed + energy + demand + minimum + the two supply charges = the bill.

    Delivery here has a $20 monthly charge and a $4 per kW demand charge too.
    """
    rate = (
        UrdbRateBuilder(validate_pysam=False)
        .basic_info("Test Delivery Rate", "Test Utility", "Commercial")
        .simple_flat_rate(0.05)
        .fixed_charge(20.0, "$/month")
        .simple_demand_charge(4.0)
        .to_pysam_dict()
    )
    record = _record(
        supply_usd_per_kwh=SUPPLY_USD_PER_KWH, supply_usd_per_kw_month=[3.0] * 12
    )
    row = _bill([record], rate).row(0, named=True)
    parts = (
        "electricity_annual_fixed_charge",
        "electricity_annual_energy_charge",
        "electricity_annual_demand_charge",
        "electricity_annual_min_charge",
        "electricity_annual_supply_energy_charge",
        "electricity_annual_supply_demand_charge",
    )
    assert row["electricity_annual_demand_charge"] == pytest.approx(480.0)
    assert sum(row[p] for p in parts) == pytest.approx(
        row["electricity_annual_bill"], rel=1e-6
    )


def test_monthly_bills_and_average_price_include_supply():
    row = _bill([_record(supply_usd_per_kwh=SUPPLY_USD_PER_KWH)]).row(0, named=True)
    monthly = ast.literal_eval(row["electricity_monthly_bills"])
    by_hand = [k * (0.05 + p) for k, p in zip(MONTHLY_KWH, SUPPLY_USD_PER_KWH)]
    assert monthly == pytest.approx(by_hand, rel=1e-6)
    assert row["electricity_average_rate_ct_kwh"] == pytest.approx(
        (DELIVERY_BY_HAND + SUPPLY_BY_HAND) / 87_600 * 100, rel=1e-6
    )


def test_supply_price_per_kw_is_added_too():
    """$3 per kW of each month's peak: 10 kW x $3 x 12 months = $360."""
    row = _bill(
        [_record(supply_usd_per_kwh=SUPPLY_USD_PER_KWH, supply_usd_per_kw_month=[3.0] * 12)]
    ).row(0, named=True)
    assert row["electricity_annual_supply_demand_charge"] == pytest.approx(360.0)
    assert row["electricity_annual_bill"] == pytest.approx(
        DELIVERY_BY_HAND + SUPPLY_BY_HAND + 360.0, rel=1e-6
    )


def test_bill_without_supply_is_unchanged():
    """No supply price: the same bill and the same columns as before."""
    df = _bill([_record()])
    assert "electricity_annual_supply_energy_charge" not in df.columns
    assert "electricity_annual_supply_demand_charge" not in df.columns
    assert df.row(0, named=True)["electricity_annual_bill"] == pytest.approx(
        DELIVERY_BY_HAND, rel=1e-6
    )


def test_only_the_records_with_a_supply_price_get_supply():
    """Two buildings on one rate, one with a supply price and one without."""
    with_supply = _record(supply_usd_per_kwh=SUPPLY_USD_PER_KWH)
    without = {**_record(), "bldg_id": 2}
    rows = {r["bldg_id"]: r for r in _bill([with_supply, without]).iter_rows(named=True)}
    assert rows[1]["electricity_annual_bill"] == pytest.approx(
        DELIVERY_BY_HAND + SUPPLY_BY_HAND, rel=1e-6
    )
    assert rows[2]["electricity_annual_bill"] == pytest.approx(DELIVERY_BY_HAND, rel=1e-6)
    assert rows[2]["electricity_annual_supply_energy_charge"] is None


def test_supply_on_a_few_buildings_late_in_a_long_run():
    """150 buildings, only the last 30 with a supply price.

    The result table is built from the rows in the order they finish. The
    supply columns must still come out as numbers when the first rows are
    empty there.
    """
    records = [{**_record(), "bldg_id": i} for i in range(150)]
    for record in records[120:]:
        record["supply_usd_per_kwh"] = SUPPLY_USD_PER_KWH
    df = UtilityBillCalculator().calculate_batch_bills(
        records, _delivery_rate(), max_workers=1
    )
    supply = df["electricity_annual_supply_energy_charge"]
    assert supply.null_count() == 120
    assert supply.drop_nulls().to_list() == pytest.approx([SUPPLY_BY_HAND] * 30)


def test_supply_prices_are_not_copied_into_the_results():
    """Other extra keys of a record become result columns; the prices do not."""
    df = _bill([_record(supply_usd_per_kwh=SUPPLY_USD_PER_KWH, weight=2.5)])
    assert "weight" in df.columns
    assert "supply_usd_per_kwh" not in df.columns
    assert "supply_usd_per_kw_month" not in df.columns


def test_wrong_number_of_supply_months_stops_the_run():
    with pytest.raises(ValueError, match="12 monthly values"):
        _bill([_record(supply_usd_per_kwh=[0.10] * 6)])


def test_supply_equals_raising_every_energy_price_by_the_supply_price():
    """Supply billed apart gives the same bill as supply written into the rate.

    Rate with two blocks (first 5,000 kWh a month, then the rest). A flat
    supply price of 9 cents is either passed with the record, or added to both
    blocks as URDB's "adj".
    """
    rate = _delivery_rate()
    rate["energyratestructure"] = [
        [{"max": 5000, "unit": "kWh", "rate": 0.06}, {"unit": "kWh", "rate": 0.04}]
    ]
    apart = _bill([_record(supply_usd_per_kwh=[0.09] * 12)], rate).row(0, named=True)

    for tier in rate["energyratestructure"][0]:
        tier["adj"] = 0.09
    in_rate = _bill([_record()], rate).row(0, named=True)

    assert apart["electricity_annual_bill"] == pytest.approx(
        in_rate["electricity_annual_bill"], rel=1e-6
    )


# ── An extra charge of the rate, on part of the use ──────────────────────────

# Delmarva (Maryland), rate SGS-S, September 2026
PART_OF_USE = {
    "usd_per_kwh": [0.018205] * 12,
    "first_kwh": 3500,
    "usd_per_kw_month": [5.59105] * 12,
    "above_kw": 20,
}


def _january(peak_kw: float, kwh: float) -> np.ndarray:
    """A load with this peak and this many kWh in January, and nothing after."""
    load = np.zeros(8760)
    load[0] = peak_kw
    load[1:744] = (kwh - peak_kw) / 743
    return load


def test_extra_charge_covers_only_the_part_inside_its_limits():
    energy, demand = monthly_supply_charges(
        _january(100, 36_500), extra_charge=PART_OF_USE
    )
    assert energy[0] == pytest.approx(3500 * 0.018205)  # $63.72, not $664
    assert demand[0] == pytest.approx((100 - 20) * 5.59105)  # $447.28, not $559


def test_small_month_pays_on_its_own_kwh_and_no_kw():
    energy, demand = monthly_supply_charges(
        _january(15, 2_000), extra_charge=PART_OF_USE
    )
    assert energy[0] == pytest.approx(2000 * 0.018205)
    assert demand[0] == 0


def test_extra_charge_without_limits_covers_all_of_the_use():
    prices = {k: PART_OF_USE[k] for k in ("usd_per_kwh", "usd_per_kw_month")}
    load = _january(100, 36_500)
    extra = monthly_supply_charges(load, extra_charge=prices)
    plain = monthly_supply_charges(load, *prices.values())
    assert extra[0] == pytest.approx(plain[0])
    assert extra[1] == pytest.approx(plain[1])


def test_extra_charge_is_added_to_the_bill_and_the_supply_columns():
    price = {"supply_usd_per_kwh": SUPPLY_USD_PER_KWH}
    without = _bill([_record(**price)]).row(0, named=True)
    extra = {"usd_per_kwh": [0.02] * 12, "first_kwh": 3500, "above_kw": 4}
    extra["usd_per_kw_month"] = [5.0] * 12
    row = _bill([_record(**price, supply_extra_charge=extra)]).row(0, named=True)
    # A steady 10 kW is above 3,500 kWh in every month: 12 x 3,500 x $0.02 = $840,
    # and 12 x (10 - 4) x $5 = $360.
    assert row["electricity_annual_supply_energy_charge"] == pytest.approx(
        SUPPLY_BY_HAND + 840
    )
    assert row["electricity_annual_supply_demand_charge"] == pytest.approx(360)
    assert row["electricity_annual_bill"] == pytest.approx(
        without["electricity_annual_bill"] + 1200
    )
    assert "supply_extra_charge" not in row


@pytest.mark.parametrize(
    "bad",
    [
        {"usd_per_kwh": [0.02] * 11},
        {"usd_per_kwh": [0.02] * 12, "first_kwh": -1},
        {"usd_per_kw_month": [5.0] * 12, "above_kw": float("nan")},
        {"usd_per_kwh": [0.02] * 12, "first_kw": 20},  # not a key it knows
    ],
)
def test_wrong_extra_charge_stops_the_run(bad):
    with pytest.raises(ValueError, match="supply_extra_charge"):
        _bill([_record(supply_extra_charge=bad)])
