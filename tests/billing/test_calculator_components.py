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


class TestDemandRatchetRate:
    def test_urdb_ratchet_rate_is_billed(self) -> None:
        """A rate with URDB's lowercase ratchet fields bills without an error.

        Only checks that a bill comes back. The size of the demand charge on a
        ratchet rate is a separate question.
        """
        builder = (
            UrdbRateBuilder(validate_pysam=False)
            .basic_info("Test Ratchet Rate", "Test Utility", "Commercial")
            .simple_flat_rate(0.10)
        )
        builder.add_flat_demand_tier(0, None, 10.0)
        builder.set_flat_demand_months([0] * 12)
        rate = builder.to_pysam_dict()
        rate["lookbackmonths"] = [True] * 12
        rate["lookbackpercent"] = 0.5
        rate["lookbackrange"] = 0

        calc = UtilityBillCalculator()
        records = [{"bldg_id": 1, "upgrade": 0, "load_array": np.full(8760, 40.0)}]
        df = calc.calculate_batch_bills(records, rate)

        row = df.row(0, named=True)
        assert row["error"] is None
        assert row["electricity_annual_demand_charge"] > 0

    @staticmethod
    def _ratchet_rate(marked_months: list[bool]) -> dict:
        """$10 per kW of monthly peak, with a 50% ratchet on the marked months."""
        builder = (
            UrdbRateBuilder(validate_pysam=False)
            .basic_info("Test Ratchet Rate", "Test Utility", "Commercial")
            .simple_flat_rate(0.10)
        )
        builder.add_flat_demand_tier(0, None, 10.0)
        builder.set_flat_demand_months([0] * 12)
        rate = builder.to_pysam_dict()
        rate["lookbackmonths"] = marked_months
        rate["lookbackpercent"] = 0.5
        rate["lookbackrange"] = 0
        return rate

    @staticmethod
    def _load_with_monthly_peaks(peaks_kw: list[float]) -> np.ndarray:
        """A 30 kW load with one hour at the given peak in each month."""
        days = [31, 28, 31, 30, 31, 30, 31, 31, 30, 31, 30, 31]
        load = np.full(8760, 30.0)
        first_hour = 0
        for peak, n_days in zip(peaks_kw, days):
            load[first_hour + 10] = peak
            first_hour += n_days * 24
        return load

    ALL_MONTHS = [True] * 12
    JUNE_TO_SEPTEMBER = [5 <= month <= 8 for month in range(12)]

    @pytest.mark.parametrize(
        "peaks_kw, marked_months, billed_kw",
        [
            # Floor of 50 kW (half of February's 100): the four months under
            # 50 kW are billed on 50 kW. 730 kW of peaks becomes 765 kW.
            (
                [90, 100, 80, 60, 40, 40, 55, 60, 45, 40, 50, 70],
                ALL_MONTHS,
                765,
            ),
            # The high month is the last one. The year before is taken to be
            # the same, so December still lifts January to November.
            ([40] * 11 + [100], ALL_MONTHS, 100 + 11 * 50),
            # Only summer peaks set the floor: July's 90 kW gives 45 kW, and
            # January's 100 kW gives nothing. The ten 40 kW months are billed
            # on 45 kW.
            (
                [100, 40, 40, 40, 40, 40, 90, 40, 40, 40, 40, 40],
                JUNE_TO_SEPTEMBER,
                100 + 90 + 10 * 45,
            ),
            # The high month is not a marked month, so there is no floor.
            ([100] + [40] * 11, JUNE_TO_SEPTEMBER, 100 + 11 * 40),
        ],
    )
    def test_ratchet_demand_charge_matches_hand_bill(
        self, peaks_kw, marked_months, billed_kw
    ) -> None:
        """Each month is billed on the larger of its own peak and the floor."""
        calc = UtilityBillCalculator()
        records = [
            {
                "bldg_id": 1,
                "upgrade": 0,
                "load_array": self._load_with_monthly_peaks(peaks_kw),
            }
        ]
        df = calc.calculate_batch_bills(records, self._ratchet_rate(marked_months))

        row = df.row(0, named=True)
        assert row["error"] is None
        assert row["electricity_annual_demand_charge"] == pytest.approx(
            billed_kw * 10.0
        )
