"""Phase 1: bill-component and peak-demand extraction from PySAM.

``UtilityBillCalculator._calc_one`` must surface PySAM's charge
decomposition (fixed / energy / demand / minimum) and the annual peak
demand on every results row, so downstream aggregation can report bill
composition without re-running PySAM.
"""

from __future__ import annotations

import numpy as np
import pytest

from buildstock_rate_impact_calculator.billing.calculator import UtilityBillCalculator
from buildstock_rate_impact_calculator.rates.rate_builder import UrdbRateBuilder

COMPONENT_COLUMNS = (
    "electricity_annual_fixed_charge",
    "electricity_annual_energy_charge",
    "electricity_annual_demand_charge",
    "electricity_annual_min_charge",
    "electricity_peak_demand_kw",
)


@pytest.fixture
def flat_rate_config() -> dict:
    """Minimal real URDB rate: $0.10/kWh flat energy + $5/month fixed."""
    return (
        UrdbRateBuilder(validate_pysam=False)
        .basic_info("Test Flat Rate", "Test Utility", "Residential")
        .simple_flat_rate(0.10)
        .fixed_charge(5.0, "$/month")
        .to_pysam_dict()
    )


class TestComponentExtraction:
    def test_components_present_and_sum_to_annual_bill(
        self, flat_rate_config: dict
    ) -> None:
        calc = UtilityBillCalculator()
        records = [{"bldg_id": 1, "upgrade": 0, "load_array": np.ones(8760)}]
        df = calc.calculate_batch_bills(records, flat_rate_config)
        assert df.height == 1
        row = df.row(0, named=True)
        assert row["error"] is None
        for col in COMPONENT_COLUMNS:
            assert col in df.columns
            assert row[col] is not None
        component_sum = (
            row["electricity_annual_fixed_charge"]
            + row["electricity_annual_energy_charge"]
            + row["electricity_annual_demand_charge"]
            + row["electricity_annual_min_charge"]
        )
        assert component_sum == pytest.approx(row["electricity_annual_bill"], abs=0.05)
        # Constant 1 kW load → 1 kW peak
        assert row["electricity_peak_demand_kw"] == pytest.approx(1.0)

    def test_error_row_has_null_components(self, flat_rate_config: dict) -> None:
        calc = UtilityBillCalculator()
        records = [{"bldg_id": 1, "upgrade": 0, "load_array": np.ones(10)}]
        df = calc.calculate_batch_bills(records, flat_rate_config)
        assert df.height == 1
        row = df.row(0, named=True)
        assert row["error"] is not None
        for col in COMPONENT_COLUMNS:
            assert row[col] is None

    def test_empty_batch_schema_includes_components(
        self, flat_rate_config: dict
    ) -> None:
        calc = UtilityBillCalculator()
        df = calc.calculate_batch_bills([], flat_rate_config)
        assert df.height == 0
        import polars as pl

        for col in COMPONENT_COLUMNS:
            assert col in df.columns
            assert df.schema[col] == pl.Float64


class TestBlankEnergyTierUnit:
    def test_blank_unit_next_to_per_kw_tier_matches_hand_bill(self) -> None:
        """A blank unit after a kWh/kW tier is billed as kWh/kW.

        Rate: the first 150 kWh per kW of demand at 6.402 cents, the rest at
        4.737 cents. Only the first tier names its unit. Load: a flat 10 kW.

        By hand: the first tier holds 150 x 10 = 1,500 kWh a month, 18,000 kWh
        a year. The year's use is 10 x 8,760 = 87,600 kWh, so 69,600 kWh fall
        in the last tier.
        """
        rate = (
            UrdbRateBuilder(validate_pysam=False)
            .basic_info("Test Per-kW Tier Rate", "Test Utility", "Commercial")
            .simple_flat_rate(0.10)
            .to_pysam_dict()
        )
        rate["energyratestructure"] = [
            [
                {"max": 150, "unit": "kWh/kW", "rate": 0.05637, "adj": 0.00765},
                {"rate": 0.03972, "adj": 0.00765},
            ]
        ]

        calc = UtilityBillCalculator()
        records = [{"bldg_id": 1, "upgrade": 0, "load_array": np.full(8760, 10.0)}]
        df = calc.calculate_batch_bills(records, rate)

        row = df.row(0, named=True)
        assert row["error"] is None
        by_hand = 18_000 * 0.06402 + 69_600 * 0.04737
        assert row["electricity_annual_energy_charge"] == pytest.approx(
            by_hand, rel=1e-3
        )


class TestLastEnergyTierMarkedKwh:
    def test_open_last_kwh_tier_after_per_kw_tier_matches_hand_bill(self) -> None:
        """ "The rest" marked kWh after a kWh/kW tier is billed in full.

        Rate: the first 300 kWh per kW of demand at 10 cents (unit kWh/kW),
        the rest at 6 cents (unit kWh, no upper limit). Load: a flat 10 kW.

        By hand: the first tier holds 300 x 10 = 3,000 kWh a month, 36,000 kWh
        a year. The year's use is 10 x 8,760 = 87,600 kWh, so 51,600 kWh fall
        in the last tier.
        """
        rate = (
            UrdbRateBuilder(validate_pysam=False)
            .basic_info("Test Per-kW Tier Rate", "Test Utility", "Commercial")
            .simple_flat_rate(0.10)
            .to_pysam_dict()
        )
        rate["energyratestructure"] = [
            [
                {"max": 300, "unit": "kWh/kW", "rate": 0.10},
                {"unit": "kWh", "rate": 0.06},
            ]
        ]

        calc = UtilityBillCalculator()
        records = [{"bldg_id": 1, "upgrade": 0, "load_array": np.full(8760, 10.0)}]
        df = calc.calculate_batch_bills(records, rate)

        row = df.row(0, named=True)
        assert row["error"] is None
        by_hand = 36_000 * 0.10 + 51_600 * 0.06  # $6,696
        assert row["electricity_annual_energy_charge"] == pytest.approx(
            by_hand, rel=1e-3
        )
