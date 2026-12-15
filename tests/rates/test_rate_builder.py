"""
Tests for UrdbRateBuilder fixed-charge units, TOU demand, and flat (monthly)
demand support, including conversion to PySAM ElectricityRates parameters.
"""

from __future__ import annotations

import pytest

from buildstock_rate_impact_calculator.rates.rate_builder import (
    FixedChargeUnits,
    RateValidationError,
    UrdbRateBuilder,
)


def _base_builder() -> UrdbRateBuilder:
    """Builder with the minimum required fields: name, utility, one energy tier."""
    return (
        UrdbRateBuilder(validate_pysam=False)
        .basic_info("Test Rate", "Test Utility", "Residential")
        .simple_flat_rate(0.10)
    )


# ── Fixed charge units ────────────────────────────────────────────────────────


def test_fixed_charge_monthly_passthrough():
    rate = _base_builder().fixed_charge(12.5, FixedChargeUnits.MONTHLY).to_pysam_dict()
    assert rate["fixedchargefirstmeter"] == 12.5
    assert rate["fixedchargeunits"] == "$/month"

    params = UrdbRateBuilder.prepare_for_pysam(rate)
    assert params["ur_monthly_fixed_charge"] == pytest.approx(12.5)


def test_fixed_charge_daily_converts_to_monthly():
    rate = _base_builder().fixed_charge(1.0, "$/day").to_pysam_dict()
    assert rate["fixedchargeunits"] == "$/day"

    params = UrdbRateBuilder.prepare_for_pysam(rate)
    assert params["ur_monthly_fixed_charge"] == pytest.approx(365 / 12)


def test_monthly_fixed_charge_delegates_to_fixed_charge():
    rate = _base_builder().monthly_fixed_charge(7.0).to_pysam_dict()
    assert rate["fixedchargefirstmeter"] == 7.0
    assert rate["fixedchargeunits"] == "$/month"


def test_fixed_charge_rejects_unknown_units():
    with pytest.raises(ValueError):
        _base_builder().fixed_charge(5.0, "$/fortnight")


# ── TOU energy periods ────────────────────────────────────────────────────────


def test_multi_period_energy_tou_mat():
    builder = (
        UrdbRateBuilder(validate_pysam=False)
        .basic_info("TOU Rate", "Test Utility", "Commercial")
        .add_energy_tier(0, None, 0.08)
        .add_energy_tier(1, None, 0.15)
        .add_energy_tier(2, None, 0.30)
    )
    # Period 1 in summer afternoons, period 2 in summer evenings
    weekday = [[0] * 24 for _ in range(12)]
    for m in (5, 6, 7):  # Jun-Aug
        for h in range(12, 17):
            weekday[m][h] = 1
        for h in range(17, 21):
            weekday[m][h] = 2
    builder.set_tou_schedule(weekday)

    params = UrdbRateBuilder.prepare_for_pysam(builder.to_pysam_dict())

    rates_by_period = {row[0]: row[4] for row in params["ur_ec_tou_mat"]}
    assert rates_by_period == {
        1: pytest.approx(0.08),
        2: pytest.approx(0.15),
        3: pytest.approx(0.30),
    }
    # PySAM schedules are 1-based
    assert params["ur_ec_sched_weekday"][6][13] == 2
    assert params["ur_ec_sched_weekday"][6][18] == 3
    assert params["ur_ec_sched_weekday"][0][0] == 1


# ── TOU demand charges ────────────────────────────────────────────────────────


def test_tou_demand_periods_and_schedules():
    builder = (
        _base_builder()
        .enable_demand_charges()
        .add_demand_tier(0, None, 0.0)
        .add_demand_tier(1, None, 12.0)
        .add_demand_tier(2, None, 20.0)
    )
    weekday = [[0] * 24 for _ in range(12)]
    for m in range(12):
        for h in range(16, 21):
            weekday[m][h] = 1 if m < 6 else 2
    builder.set_demand_schedule(weekday)

    params = UrdbRateBuilder.prepare_for_pysam(builder.to_pysam_dict())

    assert params["ur_dc_enable"] == 1
    demand_rates = {row[0]: row[3] for row in params["ur_dc_tou_mat"]}
    assert demand_rates == {
        1: pytest.approx(0.0),
        2: pytest.approx(12.0),
        3: pytest.approx(20.0),
    }
    assert params["ur_dc_sched_weekday"][0][17] == 2
    assert params["ur_dc_sched_weekday"][11][17] == 3
    assert params["ur_dc_sched_weekday"][0][0] == 1
    # PySAM fills a $0 flat demand table when only TOU demand is present
    assert all(row[3] == 0 for row in params["ur_dc_flat_mat"])


# ── Flat (monthly) demand charges ─────────────────────────────────────────────


def test_flat_demand_only():
    builder = _base_builder()
    builder.add_flat_demand_tier(0, None, 15.0)  # summer
    builder.add_flat_demand_tier(1, None, 0.0)  # rest of year
    months = [1, 1, 1, 1, 1, 0, 0, 0, 0, 1, 1, 1]  # Jun-Sep = period 0
    builder.set_flat_demand_months(months)

    params = UrdbRateBuilder.prepare_for_pysam(builder.to_pysam_dict())

    assert params["ur_dc_enable"] == 1
    flat_by_month = {row[0]: row[3] for row in params["ur_dc_flat_mat"]}
    assert flat_by_month[5] == pytest.approx(15.0)  # June (0-based)
    assert flat_by_month[0] == pytest.approx(0.0)  # January
    # PySAM fills an empty TOU demand structure when only flat demand is present
    assert params["ur_dc_tou_mat"][0][3] == 0


def test_unused_flat_demand_fields_removed():
    built = UrdbRateBuilder.from_dict(_base_builder().to_pysam_dict()).build()
    assert "flatdemandstructure" not in built
    assert "flatdemandmonths" not in built

    params = UrdbRateBuilder.prepare_for_pysam(_base_builder().to_pysam_dict())
    assert params["ur_dc_enable"] == 0


def test_flat_demand_months_must_reference_existing_periods():
    builder = _base_builder()
    builder.add_flat_demand_tier(0, None, 10.0)
    builder.set_flat_demand_months([1] * 12)  # period 1 has no tiers

    errors = builder.validate()
    assert any("flatdemandmonths references period 1" in e for e in errors)
    with pytest.raises(RateValidationError):
        builder.build()


def test_set_flat_demand_months_requires_12_entries():
    with pytest.raises(ValueError):
        _base_builder().set_flat_demand_months([0] * 11)


# ── Energy tiers with a blank unit ────────────────────────────────────────────

# PySAM's code for the unit of an energy tier's size, column 3 of ur_ec_tou_mat.
_PYSAM_KWH = 0
_PYSAM_KWH_PER_KW = 1


def _two_tier_rate(first_unit: str | None, last_unit: str | None) -> dict:
    """One period, two energy tiers: the first 150, then the rest.

    A unit of None leaves the "unit" key out of the tier, the way URDB rate
    files often do for the last tier.
    """
    rate = _base_builder().to_pysam_dict()
    first = {"max": 150, "rate": 0.05637, "adj": 0.00765}
    last = {"rate": 0.03972, "adj": 0.00765}
    if first_unit is not None:
        first["unit"] = first_unit
    if last_unit is not None:
        last["unit"] = last_unit
    rate["energyratestructure"] = [[first, last]]
    return rate


def _tier_units_in_pysam(rate: dict) -> list[int]:
    params = UrdbRateBuilder.prepare_for_pysam(rate)
    return [int(row[3]) for row in params["ur_ec_tou_mat"]]


def test_blank_tier_unit_takes_the_unit_of_the_other_tier():
    """kWh/kW on the first tier, nothing on the last: both reach PySAM as kWh/kW."""
    units = _tier_units_in_pysam(_two_tier_rate("kWh/kW", None))
    assert units == [_PYSAM_KWH_PER_KW, _PYSAM_KWH_PER_KW]


def test_empty_string_tier_unit_is_filled_too():
    """A unit written as an empty string counts as blank."""
    units = _tier_units_in_pysam(_two_tier_rate("kWh/kW", ""))
    assert units == [_PYSAM_KWH_PER_KW, _PYSAM_KWH_PER_KW]


@pytest.mark.parametrize(
    "first_unit, last_unit",
    [
        (None, None),  # no unit anywhere
        ("kWh", None),  # the named unit is plain kWh
        ("kWh", "kWh"),  # nothing blank
    ],
)
def test_plain_kwh_tiers_are_converted_as_before(first_unit, last_unit):
    units = _tier_units_in_pysam(_two_tier_rate(first_unit, last_unit))
    assert units == [_PYSAM_KWH, _PYSAM_KWH]


def test_blank_tier_unit_is_left_when_the_other_tiers_disagree():
    """A period that names both kWh and kWh/kW gives no single unit to copy."""
    rate = _two_tier_rate("kWh/kW", None)
    rate["energyratestructure"][0].insert(
        1, {"max": 300, "unit": "kWh", "rate": 0.05, "adj": 0.0}
    )
    units = _tier_units_in_pysam(rate)
    assert units == [_PYSAM_KWH_PER_KW, _PYSAM_KWH, _PYSAM_KWH]


def test_blank_tier_unit_is_filled_period_by_period():
    """Each period is looked at on its own."""
    rate = _two_tier_rate("kWh/kW", None)
    rate["energyratestructure"].append([{"rate": 0.08, "adj": 0.0}])
    params = UrdbRateBuilder.prepare_for_pysam(rate)
    units_by_period = {}
    for row in params["ur_ec_tou_mat"]:
        units_by_period.setdefault(int(row[0]), []).append(int(row[3]))
    assert units_by_period[1] == [_PYSAM_KWH_PER_KW, _PYSAM_KWH_PER_KW]
    assert units_by_period[2] == [_PYSAM_KWH]


def test_filling_a_blank_tier_unit_does_not_change_the_rate_passed_in():
    rate = _two_tier_rate("kWh/kW", None)
    UrdbRateBuilder.prepare_for_pysam(rate)
    assert "unit" not in rate["energyratestructure"][0][1]


# ── Demand ratchet (look-back) fields from URDB ───────────────────────────────


def _urdb_ratchet_rate(percent: float = 0.5) -> dict:
    """A flat-demand rate with a demand ratchet, written the way URDB writes it.

    URDB rate files use lowercase names for the ratchet fields, and give the
    percent as a fraction (0.5 = 50%).
    """
    builder = _base_builder()
    builder.add_flat_demand_tier(0, None, 10.0)
    builder.set_flat_demand_months([0] * 12)
    rate = builder.to_pysam_dict()
    rate["lookbackmonths"] = [True] * 12
    rate["lookbackpercent"] = percent
    rate["lookbackrange"] = 0
    return rate


def test_urdb_lowercase_lookback_fields_are_accepted():
    """A ratchet rate straight from URDB is not refused."""
    params = UrdbRateBuilder.prepare_for_pysam(_urdb_ratchet_rate())
    assert params["ur_dc_enable"] == 1


def test_urdb_lowercase_lookback_fields_reach_pysam():
    """The ratchet is handed to PySAM, not dropped on the way."""
    params = UrdbRateBuilder.prepare_for_pysam(_urdb_ratchet_rate(percent=0.5))

    assert params["ur_enable_billing_demand"]
    percentages = params["ur_billing_demand_lookback_percentages"]
    assert len(percentages) == 12
    assert all(row[0] == pytest.approx(50.0) for row in percentages)


def test_rate_without_lookback_fields_has_no_billing_demand():
    """A rate with no ratchet is converted as before."""
    rate = _urdb_ratchet_rate()
    for field in ("lookbackmonths", "lookbackpercent", "lookbackrange"):
        del rate[field]

    params = UrdbRateBuilder.prepare_for_pysam(rate)
    assert not params.get("ur_enable_billing_demand")


@pytest.mark.parametrize(
    "bad_months",
    [
        [True] * 11,  # wrong length
        [1] * 12,  # not booleans
        "all",  # not a list
    ],
)
def test_urdb_lowercase_lookback_months_format_is_checked(bad_months):
    rate = _urdb_ratchet_rate()
    rate["lookbackmonths"] = bad_months
    with pytest.raises(RateValidationError):
        UrdbRateBuilder.prepare_for_pysam(rate)


# ── Demand ratchet: what PySAM is given ───────────────────────────────────────
# ur_billing_demand_lookback_percentages has one row per month:
# [percent, 1 if the month's own peak counts in full].

_JUNE_TO_SEPTEMBER = [5 <= month <= 8 for month in range(12)]


def test_ratchet_counts_each_months_own_peak():
    """Every month is billed on at least its own peak, not on a share of it."""
    params = UrdbRateBuilder.prepare_for_pysam(_urdb_ratchet_rate())
    rows = params["ur_billing_demand_lookback_percentages"]
    assert [row[1] for row in rows] == [1] * 12


def test_ratchet_percent_goes_to_the_marked_months_only():
    """Only the peaks of the months the rate marks can set the floor."""
    rate = _urdb_ratchet_rate(percent=0.8)
    rate["lookbackmonths"] = _JUNE_TO_SEPTEMBER

    params = UrdbRateBuilder.prepare_for_pysam(rate)

    percents = [row[0] for row in params["ur_billing_demand_lookback_percentages"]]
    expected = [80.0 if marked else 0.0 for marked in _JUNE_TO_SEPTEMBER]
    assert percents == pytest.approx(expected)


def test_ratchet_looks_back_11_months_when_the_rate_gives_no_range():
    """URDB gives a range of 0 next to marked months; PySAM must not get 0."""
    params = UrdbRateBuilder.prepare_for_pysam(_urdb_ratchet_rate())
    assert params["ur_billing_demand_lookback_period"] == 11


def test_ratchet_keeps_a_range_the_rate_gives():
    rate = _urdb_ratchet_rate()
    rate["lookbackrange"] = 3
    params = UrdbRateBuilder.prepare_for_pysam(rate)
    assert params["ur_billing_demand_lookback_period"] == 3


def test_zero_percent_ratchet_is_left_off():
    """Ratchet fields with a percent of 0 do not switch a ratchet on."""
    params = UrdbRateBuilder.prepare_for_pysam(_urdb_ratchet_rate(percent=0.0))
    assert not params.get("ur_enable_billing_demand")
