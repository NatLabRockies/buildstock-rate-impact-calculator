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


# ── Time-of-use demand periods with different tier limits ─────────────────────

_NO_LIMIT = 1e38  # how PySAM writes "no upper limit" in ur_dc_tou_mat


def _tou_demand_rate(on_peak_limits: list[list[float | None]]) -> dict:
    """An off-peak period with one price, then one on-peak period per list.

    Period 0 (off-peak): $2 per kW, no tiers.
    Each on-peak period: $10 per kW up to its first limit, then $8, then $6...
    On-peak hours are 12:00 to 18:00; the on-peak periods take turns by month.
    """
    builder = _base_builder().enable_demand_charges().add_demand_tier(0, None, 2.0)
    for index, limits in enumerate(on_peak_limits):
        for tier, limit in enumerate(limits):
            builder.add_demand_tier(index + 1, limit, 10.0 - 2.0 * tier)
    weekday = [
        [1 + month % len(on_peak_limits) if 12 <= hour < 18 else 0 for hour in range(24)]
        for month in range(12)
    ]
    builder.set_demand_schedule(weekday)
    return builder.to_pysam_dict()


def _demand_tiers_in_pysam(rate: dict) -> dict[int, list[tuple[float, float]]]:
    """(limit, price) of each tier, by PySAM period number (1 = our period 0)."""
    params = UrdbRateBuilder.prepare_for_pysam(rate)
    tiers: dict[int, list[tuple[float, float]]] = {}
    for period, _tier, limit, price in params["ur_dc_tou_mat"]:
        tiers.setdefault(int(period), []).append((limit, price))
    return tiers


def test_one_tier_demand_period_gets_the_limits_of_the_other_periods():
    """The off-peak period is split at 100 kW too, at its one price."""
    tiers = _demand_tiers_in_pysam(_tou_demand_rate([[100, None]]))
    assert tiers[1] == [(100, 2.0), (pytest.approx(_NO_LIMIT), 2.0)]
    assert tiers[2] == [(100, 10.0), (pytest.approx(_NO_LIMIT), 8.0)]


def test_one_tier_demand_period_gets_every_limit():
    """Three tiers on-peak give three tiers off-peak."""
    tiers = _demand_tiers_in_pysam(_tou_demand_rate([[100, 500, None]]))
    assert tiers[1] == [(100, 2.0), (500, 2.0), (pytest.approx(_NO_LIMIT), 2.0)]


def test_demand_periods_without_tiers_are_converted_as_before():
    """No period has tiers, so there are no limits to copy."""
    tiers = _demand_tiers_in_pysam(_tou_demand_rate([[None]]))
    assert tiers[1] == [(pytest.approx(_NO_LIMIT), 2.0)]
    assert tiers[2] == [(pytest.approx(_NO_LIMIT), 10.0)]


def test_one_tier_demand_period_is_left_when_the_other_periods_disagree():
    """Limits of 100 kW and 200 kW give no single set of limits to copy."""
    tiers = _demand_tiers_in_pysam(_tou_demand_rate([[100, None], [200, None]]))
    assert tiers[1] == [(pytest.approx(_NO_LIMIT), 2.0)]


def test_matching_demand_tier_limits_does_not_change_the_rate_passed_in():
    rate = _tou_demand_rate([[100, None]])
    UrdbRateBuilder.prepare_for_pysam(rate)
    assert len(rate["demandratestructure"][0]) == 1
