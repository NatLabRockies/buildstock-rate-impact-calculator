"""Tests for the supply tables and the supply price lookup (issue #19)."""

import csv
from importlib.resources import files

import pytest

from buildstock_rate_impact_calculator.rates.supply_prices import (
    SupplyClass,
    SupplyTables,
    find_supply_price,
    find_supply_status,
    load_supply_tables,
    supply_class_for,
)

YEAR = 2024
SMALL = [0.10] * 12
MEDIUM = [0.08] * 12
HOURLY = [0.05] * 12


def _write(path, header, rows):
    with path.open("w", encoding="utf-8", newline="") as fh:
        writer = csv.writer(fh)
        writer.writerow(header)
        writer.writerows(rows)
    return path


@pytest.fixture
def tables(tmp_path):
    """A user's own two files: three made-up utilities in a made-up state."""
    tariffs = _write(
        tmp_path / "my_tariffs.csv",
        ["state", "label", "supply_class"],
        [
            ["XX", "rate_small", "small"],  # utility 111
            ["XX", "rate_medium", "medium"],  # utility 111
            ["XX", "rate_any_size", "small"],  # utility 222
            ["XX", "rate_short_year", "all"],  # utility 333
            ["XX", "rate_unpriced_class", "large"],  # utility 111 has no large class
            ["XX", "rate_late_prices", "all"],  # utility 444
        ],
    )
    header = [
        "state", "eiaid", "supply_class", "class_min_kw", "class_max_kw",
        "year", "month", "supply_usd_per_kwh", "supply_usd_per_kw_month",
    ]  # fmt: skip
    rows = []
    for month in range(1, 13):
        # Utility 111 sets its classes by size: under 25 kW, and 25 to 200 kW.
        rows.append(["XX", 111, "small", "", 25, YEAR, month, SMALL[month - 1], ""])
        rows.append(["XX", 111, "medium", 25, 200, YEAR, month, MEDIUM[month - 1], 2.5])
        # Utility 222: one class for everyone, and hourly pricing from 100 kW.
        rows.append(["XX", 222, "small", "", "", YEAR, month, SMALL[month - 1], ""])
        rows.append(["XX", 222, "large", 100, "", YEAR, month, HOURLY[month - 1], ""])
        # Utility 333 has no price for December.
        if month < 12:
            rows.append(["XX", 333, "all", "", "", YEAR, month, 0.07, ""])
        # Utility 444: a full year before, and no price yet for October to
        # December. The year after has a December price only.
        rows.append(["XX", 444, "all", "", "", YEAR - 1, month, 0.06, 1.0])
        if month < 10:
            rows.append(["XX", 444, "all", "", "", YEAR, month, 0.07, 2.0])
    rows.append(["XX", 444, "all", "", "", YEAR + 1, 12, 0.09, 3.0])
    prices = _write(tmp_path / "my_prices.csv", header, rows)
    return load_supply_tables(tariffs, prices)


def test_classes_that_start_at_the_same_kw_are_picked_by_name():
    """A rate with no size limits, and two classes that both start at 100 kW."""
    classes = {
        "all": SupplyClass(min_kw=None, max_kw=None),
        "small": SupplyClass(min_kw=100, max_kw=None),
        "medium": SupplyClass(min_kw=100, max_kw=None),
        "early": SupplyClass(min_kw=50, max_kw=None),
    }
    assert supply_class_for(classes, "all", 150) == "medium"
    assert supply_class_for(classes, "all", 60) == "early"
    assert supply_class_for(classes, "all", 10) == "all"


def test_a_year_needs_the_months_1_to_12():
    """Twelve prices are not enough when one is for a "month 13"."""
    months = {m: 0.10 for m in (*range(1, 12), 13)}
    tables = SupplyTables(
        delivery_only={("XX", "rate"): "all"},
        classes={("XX", "111", "all"): SupplyClass(None, None, {YEAR: months})},
    )
    price = find_supply_price(tables, "XX", 111, "rate", 10, YEAR)
    assert price.missing_price is True


class TestLookupOnAUsersOwnTables:
    def test_rate_not_in_the_list_is_not_delivery_only(self, tables):
        price = find_supply_price(tables, "XX", 111, "some_bundled_rate", 10, YEAR)
        assert price.delivery_only is False
        assert price.missing_price is False
        assert price.record_keys() == {}

    def test_listed_rate_gets_the_12_prices_of_its_class(self, tables):
        price = find_supply_price(tables, "XX", 111, "rate_small", 10, YEAR)
        assert price.delivery_only is True
        assert price.supply_class == "small"
        assert price.usd_per_kwh == SMALL
        assert price.usd_per_kw_month == [0.0] * 12  # blank in the file

    def test_price_per_kw_is_read_when_the_class_has_one(self, tables):
        price = find_supply_price(tables, "XX", 111, "rate_medium", 40, YEAR)
        assert price.usd_per_kwh == MEDIUM
        assert price.usd_per_kw_month == [2.5] * 12

    def test_record_keys_are_the_two_supply_inputs_of_a_load_record(self, tables):
        price = find_supply_price(tables, "XX", 111, "rate_medium", 40, YEAR)
        assert price.record_keys() == {
            "supply_usd_per_kwh": MEDIUM,
            "supply_usd_per_kw_month": [2.5] * 12,
        }

    def test_building_outside_its_rates_class_moves_to_the_class_of_its_size(
        self, tables
    ):
        too_big = find_supply_price(tables, "XX", 111, "rate_small", 40, YEAR)
        too_small = find_supply_price(tables, "XX", 111, "rate_medium", 10, YEAR)
        assert (too_big.supply_class, too_big.usd_per_kwh) == ("medium", MEDIUM)
        assert (too_small.supply_class, too_small.usd_per_kwh) == ("small", SMALL)

    def test_building_that_fits_no_class_keeps_its_rates_class(self, tables):
        price = find_supply_price(tables, "XX", 111, "rate_medium", 900, YEAR)
        assert price.supply_class == "medium"

    def test_class_without_limits_gives_way_to_a_class_the_peak_reaches(self, tables):
        below = find_supply_price(tables, "XX", 222, "rate_any_size", 99, YEAR)
        reached = find_supply_price(tables, "XX", 222, "rate_any_size", 100, YEAR)
        assert (below.supply_class, below.usd_per_kwh) == ("small", SMALL)
        assert (reached.supply_class, reached.usd_per_kwh) == ("large", HOURLY)

    def test_full_year_has_no_month_from_an_earlier_year(self, tables):
        price = find_supply_price(tables, "XX", 111, "rate_small", 10, YEAR)
        assert price.months_from_earlier_years == 0

    def test_month_without_a_price_takes_the_latest_earlier_year(self, tables):
        price = find_supply_price(tables, "XX", 444, "rate_late_prices", 10, YEAR)
        assert price.usd_per_kwh == [0.07] * 9 + [0.06] * 3
        # The price per kW comes from the same year as the price per kWh.
        assert price.usd_per_kw_month == [2.0] * 9 + [1.0] * 3
        assert price.months_from_earlier_years == 3

    def test_a_later_year_is_never_used(self, tables):
        # December of the year after is in the table, and is not taken.
        price = find_supply_price(tables, "XX", 444, "rate_late_prices", 10, YEAR)
        assert price.usd_per_kwh[11] == 0.06
        after = find_supply_price(tables, "XX", 444, "rate_late_prices", 10, YEAR + 1)
        assert after.usd_per_kwh == [0.07] * 9 + [0.06] * 2 + [0.09]

    def test_month_with_no_price_in_any_year_so_far_is_a_missing_price(self, tables):
        price = find_supply_price(tables, "XX", 333, "rate_short_year", 10, YEAR)
        assert price.delivery_only is True
        assert price.missing_price is True
        assert price.record_keys() == {}

    def test_year_before_the_table_is_a_missing_price(self, tables):
        price = find_supply_price(tables, "XX", 111, "rate_small", 10, YEAR - 1)
        assert price.missing_price is True

    def test_year_after_the_table_takes_the_latest_year(self, tables):
        price = find_supply_price(tables, "XX", 111, "rate_small", 10, YEAR + 1)
        assert price.usd_per_kwh == SMALL
        assert price.months_from_earlier_years == 12

    def test_rate_whose_own_class_has_no_price(self, tables):
        # The rate is listed as "large", and utility 111 has no large class.
        # A building that no class starting above 0 kW reaches has no price.
        # One that reaches such a class is priced by its size, as any other.
        unpriced = find_supply_price(tables, "XX", 111, "rate_unpriced_class", 10, YEAR)
        by_size = find_supply_price(tables, "XX", 111, "rate_unpriced_class", 40, YEAR)
        assert unpriced.delivery_only is True
        assert unpriced.missing_price is True
        assert (by_size.supply_class, by_size.usd_per_kwh) == ("medium", MEDIUM)

    @pytest.mark.parametrize("eiaid", [111, "111", 111.0, "111.0"])
    def test_utility_id_is_found_however_it_is_written(self, tables, eiaid):
        price = find_supply_price(tables, "XX", eiaid, "rate_small", 10, YEAR)
        assert price.usd_per_kwh == SMALL


class TestSupplyClassFor:
    def test_utility_with_no_classes_gives_none(self):
        assert supply_class_for({}, "small", 10) is None

    def test_pick_does_not_depend_on_the_order_of_the_classes(self):
        # Two classes with the same limits both hold a 100 kW building.
        small = SupplyClass(min_kw=None, max_kw=500)
        medium = SupplyClass(min_kw=None, max_kw=500)
        large = SupplyClass(min_kw=500, max_kw=None)
        one_way = {"small": small, "medium": medium, "large": large}
        other_way = {"large": large, "medium": medium, "small": small}
        assert supply_class_for(one_way, "large", 100) == "medium"
        assert supply_class_for(other_way, "large", 100) == "medium"

    def test_highest_starting_class_wins_when_the_peak_reaches_several(self):
        classes = {
            "all": SupplyClass(min_kw=None, max_kw=None),
            "medium": SupplyClass(min_kw=100, max_kw=None),
            "large": SupplyClass(min_kw=400, max_kw=None),
        }
        assert supply_class_for(classes, "all", 50) == "all"
        assert supply_class_for(classes, "all", 250) == "medium"
        assert supply_class_for(classes, "all", 600) == "large"

    def test_shared_schedule_code_wins_over_the_name(self):
        # Two classes over the same 25 to 600 kW, for different schedules. A
        # 100 kW building on a rate of the large class, which covers GL and P,
        # takes the medium class that covers GL too, not the first by name.
        classes = {
            "medium": SupplyClass(25, 600, schedule_codes=frozenset({"G", "GS"})),
            "medium_gl": SupplyClass(25, 600, schedule_codes=frozenset({"GL", "P"})),
            "large": SupplyClass(600, None, schedule_codes=frozenset({"GL", "P"})),
        }
        assert supply_class_for(classes, "large", 100) == "medium_gl"

    def test_without_schedule_codes_the_name_decides(self):
        classes = {
            "medium": SupplyClass(25, 600),
            "medium_gl": SupplyClass(25, 600),
            "large": SupplyClass(600, None),
        }
        assert supply_class_for(classes, "large", 100) == "medium"


class TestScheduleCodesFile:
    def test_codes_are_read_for_the_classes_in_the_prices(self, tmp_path):
        tariffs = _write(tmp_path / "t.csv", ["state", "label", "supply_class"], [])
        prices = _write(
            tmp_path / "p.csv",
            ["state", "eiaid", "supply_class", "class_min_kw", "class_max_kw",
             "year", "month", "supply_usd_per_kwh", "supply_usd_per_kw_month"],
            [["XX", 111, "small", "", 25, YEAR, m, 0.1, ""] for m in range(1, 13)],
        )  # fmt: skip
        schedules = _write(
            tmp_path / "s.csv",
            ["state", "eiaid", "supply_class", "schedule_codes"],
            [["XX", 111, "small", "gs; GST"], ["XX", 111, "large", "LP"]],
        )
        tables = load_supply_tables(tariffs, prices, schedules_csv=schedules)
        assert tables.classes[("XX", "111", "small")].schedule_codes == {"GS", "GST"}
        assert ("XX", "111", "large") not in tables.classes

    def test_users_own_prices_carry_no_codes_unless_given(self, tables):
        assert all(not c.schedule_codes for c in tables.classes.values())


class TestSupplyStatusOnAUsersOwnTables:
    HEADER = ["state", "label", "supply_status"]

    @pytest.fixture
    def files_given(self, tmp_path, tables):
        """The two files of the ``tables`` fixture, and a status file."""
        status = _write(
            tmp_path / "my_status.csv",
            self.HEADER,
            [
                ["XX", "rate_bundled", "bundled"],
                ["XX", "rate_unknown", "unknown"],
                ["XX", "rate_small", "bundled"],  # also in the delivery-only list
            ],
        )
        return tmp_path / "my_tariffs.csv", tmp_path / "my_prices.csv", status

    @pytest.fixture
    def with_status(self, files_given):
        tariffs, prices, status = files_given
        return load_supply_tables(tariffs, prices, status_csv=status)

    def test_each_rate_gets_one_of_four_answers(self, with_status):
        labels = ["rate_medium", "rate_bundled", "rate_unknown", "rate_never_seen"]
        assert [find_supply_status(with_status, "XX", label) for label in labels] == [
            "delivery_only", "bundled", "unknown", "not_sorted",
        ]  # fmt: skip

    def test_a_rate_is_found_by_its_state_and_label(self, with_status):
        for label in ("rate_medium", "rate_bundled", "rate_unknown"):
            assert find_supply_status(with_status, "YY", label) == "not_sorted"

    def test_a_rate_in_both_tables_is_delivery_only(self, with_status):
        assert find_supply_status(with_status, "XX", "rate_small") == "delivery_only"
        price = find_supply_price(with_status, "XX", 111, "rate_small", 10, YEAR)
        assert price.usd_per_kwh == SMALL

    def test_the_status_file_changes_no_supply_price(self, tables, with_status):
        for label in ("rate_small", "rate_medium", "rate_bundled", "rate_unknown"):
            args = ("XX", 111, label, 40, YEAR)
            assert find_supply_price(with_status, *args) == find_supply_price(
                tables, *args
            )

    @pytest.mark.parametrize("wrong", ["delivery_only", "Bundled", ""])
    def test_any_other_status_is_an_error(self, tmp_path, files_given, wrong):
        tariffs, prices, _ = files_given
        bad = _write(tmp_path / "bad.csv", self.HEADER, [["XX", "rate", wrong]])
        with pytest.raises(ValueError, match="supply_status of rate rate"):
            load_supply_tables(tariffs, prices, status_csv=bad)

    def test_tables_made_without_a_status_table_still_work(self):
        tables = SupplyTables(delivery_only={("XX", "rate"): "all"}, classes={})
        assert find_supply_status(tables, "XX", "rate") == "delivery_only"
        assert find_supply_status(tables, "XX", "other") == "not_sorted"


class TestStatusTableShippedWithBric:
    @pytest.fixture(scope="class")
    def shipped(self):
        return load_supply_tables()

    @pytest.fixture(scope="class")
    def rows(self):
        path = files("buildstock_rate_impact_calculator.data").joinpath(
            "supply", "bundled_or_unknown_tariffs.csv"
        )
        with path.open("r", encoding="utf-8", newline="") as fh:
            return list(csv.DictReader(fh))

    def test_each_rate_is_listed_once_per_state(self, shipped, rows):
        assert len(rows) > 80
        assert len(shipped.other_status) == len(rows)

    def test_no_rate_is_in_both_tables(self, shipped):
        assert not shipped.other_status.keys() & shipped.delivery_only.keys()

    def test_status_evidence_holds_short_codes_only(self, rows):
        # Notes written while sorting the rates stay out of the shipped table.
        assert {r["status_evidence"] for r in rows} <= {
            "price", "sibling", "supply_test", "text_in_band",
            "eia_no_delivery_only_sales", "no_eia_reference", "by_hand",
        }  # fmt: skip

    def test_new_york_example(self, shipped):
        nyseg, con_ed = "5d309ad95457a3aa1ebef21a", "5cd1ec805457a3192454e9d1"
        assert find_supply_status(shipped, "NY", nyseg) == "bundled"
        assert find_supply_status(shipped, "NY", con_ed) == "unknown"
        assert find_supply_status(shipped, "PA", nyseg) == "not_sorted"

    @pytest.mark.parametrize(
        ("state", "label"),
        [
            ("OR", "5cd05aa75457a3906054e9d5"),  # PacifiCorp, Schedule 28
            # The five taken out of the delivery-only list: supply is inside
            ("CT", "5d5ecf5c5457a3a755f1ab36"),  # Eversource, Rate 55
            ("DE", "5a8330175457a3ef3c914215"),  # Delmarva, medium off-peak
            ("NJ", "60cb6add5457a32424f53d23"),  # Atlantic City Electric, AGS
            ("NY", "5d8e4c485457a3092c1dcd3f"),  # Rochester G&E, SC 2
            ("NY", "5d8e4d165457a3d5431dcd3e"),  # Rochester G&E, SC 3
        ],
    )
    def test_rates_sorted_by_hand_are_bundled(self, shipped, state, label):
        assert find_supply_status(shipped, state, label) == "bundled"


class TestChargesByRateOnAUsersOwnTables:
    HEADER = [
        "state", "label", "year", "month",
        "usd_per_kwh", "first_kwh", "usd_per_kw_month", "above_kw",
    ]  # fmt: skip

    @pytest.fixture
    def with_charges(self, tmp_path, tables):
        """The two files of the ``tables`` fixture, and a charge on one rate."""
        rows = [
            ["XX", "rate_small", year, month, 0.01 * k, 3500, 5.0 * k, 20]
            for k, year in enumerate((YEAR - 1, YEAR), start=1)
            for month in range(1, 13)
            if year < YEAR or month < 10  # none yet for October to December
        ]
        charges = _write(tmp_path / "my_charges.csv", self.HEADER, rows)
        return load_supply_tables(
            tmp_path / "my_tariffs.csv", tmp_path / "my_prices.csv", charges_csv=charges
        )

    def test_only_its_own_rate_gets_the_charge(self, tables, with_charges):
        args = ("XX", 111, "rate_small", 10, YEAR)
        price = find_supply_price(with_charges, *args)
        assert price.extra_charge["first_kwh"] == 3500
        assert price.extra_charge["above_kw"] == 20
        assert price.record_keys()["supply_extra_charge"] == price.extra_charge
        # The class price itself does not change.
        assert price.usd_per_kwh == find_supply_price(tables, *args).usd_per_kwh
        other = find_supply_price(with_charges, "XX", 111, "rate_medium", 40, YEAR)
        assert other.extra_charge is None
        assert "supply_extra_charge" not in other.record_keys()

    def test_month_without_a_charge_takes_the_latest_earlier_year(self, with_charges):
        price = find_supply_price(with_charges, "XX", 111, "rate_small", 10, YEAR)
        assert price.extra_charge["usd_per_kwh"] == [0.02] * 9 + [0.01] * 3
        assert price.extra_charge["usd_per_kw_month"] == [10.0] * 9 + [5.0] * 3

    def test_users_own_prices_get_no_charges_unless_given(self, tables):
        assert tables.charges_by_rate == {}

    def test_two_limits_for_one_rate_are_an_error(self, tmp_path):
        rows = [["XX", "rate", YEAR, m, 0.01, 3000 + m, "", ""] for m in (1, 2)]
        bad = _write(tmp_path / "bad.csv", self.HEADER, rows)
        with pytest.raises(ValueError, match="more than one"):
            load_supply_tables(charges_csv=bad)


class TestDelmarvaMarylandTransmission:
    """September 2026 prices of P.S.C. Md. No. 12, leaves 47, 47b, 50 and 51."""

    @pytest.fixture(scope="class")
    def shipped(self):
        return load_supply_tables()

    @pytest.mark.parametrize(
        ("label", "per_kwh", "first_kwh", "per_kw", "above_kw"),
        [
            ("5d3f522a5457a3dc0edc8c3d", 0.018205, 3500, 5.59105, 20),  # SGS-S, Type I
            ("5d3f55225457a3d71ddc8c3e", 0.018205, 3500, 5.59105, 20),  # SGS-S, Type II
            ("5d3f583a5457a3f84fdc8c3e", 0, None, 4.834258, None),  # LGS-S
            ("5d3f5e785457a3dc0edc8c3e", 0, None, 5.015114, None),  # GS-P
            ("559c0d855457a3b563271883", 0.009334, None, 0, None),  # TN
        ],
    )
    def test_each_rate_has_the_charge_of_its_own_page(
        self, shipped, label, per_kwh, first_kwh, per_kw, above_kw
    ):
        extra = find_supply_price(shipped, "MD", 5027, label, 100, 2026).extra_charge
        assert extra["usd_per_kwh"][8] == pytest.approx(per_kwh)
        assert extra["usd_per_kw_month"][8] == pytest.approx(per_kw)
        assert (extra["first_kwh"], extra["above_kw"]) == (first_kwh, above_kw)

    def test_all_its_delivery_only_rates_have_a_charge_in_every_priced_year(
        self, shipped
    ):
        delmarva = {
            (state, label) for state, label in shipped.charges_by_rate if state == "MD"
        }
        assert delmarva == set(shipped.charges_by_rate)
        assert delmarva <= shipped.delivery_only.keys()
        for state, label in delmarva:
            for year in range(2018, 2028):
                price = find_supply_price(shipped, state, 5027, label, 100, year)
                assert price.has_price and price.extra_charge is not None


class TestZonePricesOnAUsersOwnTables:
    @pytest.fixture
    def zone_files(self, tmp_path):
        """Utility 111 prices its medium class by zone; its small class has none."""
        prices = _write(
            tmp_path / "my_zone_prices.csv",
            ["state", "eiaid", "supply_class", "zone", "year", "month",
             "supply_usd_per_kwh", "supply_usd_per_kw_month"],
            [["XX", 111, "medium", "City", y, m, usd, 9.0]
             for y, usd in ((YEAR - 1, 0.11), (YEAR, 0.12))
             for m in range(1, 13) if y < YEAR or m < 12],
        )  # fmt: skip
        counties = _write(
            tmp_path / "my_zone_counties.csv",
            ["state", "eiaid", "county_fips", "zone"],
            [["XX", 111, "01003", "City"], ["XX", 111, "01005", "Hills"]],
        )
        return {"zone_prices_csv": prices, "zone_counties_csv": counties}

    @pytest.fixture
    def zoned(self, tmp_path, tables, zone_files):
        return load_supply_tables(
            tmp_path / "my_tariffs.csv", tmp_path / "my_prices.csv", **zone_files
        )

    @pytest.mark.parametrize("county", ["G0100030", "01003", "1003", 1003])
    def test_county_in_a_zone_gets_the_zones_price(self, zoned, county):
        args = ("XX", 111, "rate_medium", 40, YEAR)
        price = find_supply_price(zoned, *args, county=county)
        assert price.zone == "City"
        # December has no price in the year: it takes the zone's own from before.
        assert price.usd_per_kwh == [0.12] * 11 + [0.11]
        assert price.months_from_earlier_years == 1
        assert price.usd_per_kw_month == [9.0] * 12

    @pytest.mark.parametrize(
        ("label", "peak_kw", "county"),
        [
            ("rate_medium", 40, None),  # no county given
            ("rate_medium", 40, "01009"),  # a county in no zone
            ("rate_medium", 40, "01005"),  # a zone with no price
            ("rate_small", 10, "01003"),  # a class with no price by zone
        ],
    )
    def test_otherwise_the_class_price_stands(
        self, tables, zoned, label, peak_kw, county
    ):
        args = ("XX", 111, label, peak_kw, YEAR)
        price = find_supply_price(zoned, *args, county=county)
        assert price == find_supply_price(tables, *args)
        assert price.zone is None

    def test_county_that_cannot_be_read_is_an_error(self, zoned):
        with pytest.raises(ValueError, match="GISJOIN"):
            find_supply_price(
                zoned, "XX", 111, "rate_medium", 40, YEAR, county="Kings County"
            )

    def test_users_own_prices_get_no_zones_unless_given(self, tables):
        assert tables.zone_prices == {}
        assert tables.zone_of_county == {}

    def test_one_zone_file_without_the_other_is_an_error(self, zone_files):
        with pytest.raises(ValueError, match="both"):
            load_supply_tables(zone_prices_csv=zone_files["zone_prices_csv"])


class TestConEdisonZones:
    """The medium class in July 2026: "SC-9 - General Large Low Tension [NYC]"."""

    LABEL = "5cd1fb5c5457a3c52754e9d4"

    @pytest.fixture(scope="class")
    def shipped(self):
        return load_supply_tables()

    @pytest.mark.parametrize(
        ("county", "zone", "per_kwh", "per_kw"),
        [
            ("G3600050", "New York City", 0.102842, 14.32),  # Bronx
            ("G3600470", "New York City", 0.102842, 14.32),  # Kings
            ("G3600610", "New York City", 0.102842, 14.32),  # New York
            ("G3600810", "New York City", 0.102842, 14.32),  # Queens
            ("G3600850", "New York City", 0.102842, 14.32),  # Richmond
            ("G3601190", "Westchester", 0.102405, 5.23),
            (None, None, 0.102551, 8.26),  # the average of the three NYISO zones
        ],
    )
    def test_each_county_gets_its_zones_price(
        self, shipped, county, zone, per_kwh, per_kw
    ):
        price = find_supply_price(
            shipped, "NY", 4226, self.LABEL, 100, 2026, county=county
        )
        assert price.zone == zone
        assert price.usd_per_kwh[6] == pytest.approx(per_kwh)
        assert price.usd_per_kw_month[6] == pytest.approx(per_kw)

    def test_zones_have_the_same_months_as_the_class(self, shipped):
        for (state, utility, name, _), own in shipped.zone_prices.items():
            both = shipped.classes[(state, utility, name)]
            months = {y: set(m) for y, m in own.usd_per_kwh.items()}
            assert months == {y: set(m) for y, m in both.usd_per_kwh.items()}
        zones = {(s, u, zone) for s, u, _, zone in shipped.zone_prices}
        assert zones == {
            (s, u, zone) for (s, u, _), zone in shipped.zone_of_county.items()
        }


class TestTablesShippedWithBric:
    """Flags that go up when the shipped tables change in a way that needs a look."""

    @pytest.fixture(scope="class")
    def shipped(self):
        return load_supply_tables()

    @pytest.fixture(scope="class")
    def listed(self):
        path = files("buildstock_rate_impact_calculator.data").joinpath(
            "supply", "delivery_only_tariffs.csv"
        )
        with path.open("r", encoding="utf-8", newline="") as fh:
            return list(csv.DictReader(fh))

    def test_each_rate_is_listed_once_per_state(self, shipped, listed):
        assert len(listed) > 200
        assert len(shipped.delivery_only) == len(listed)

    def test_rates_that_already_hold_supply_get_none_added(self, shipped):
        # Their rate files say the price includes the utility's own supply.
        rates = [
            ("CT", 4176, "5d5ecf5c5457a3a755f1ab36"),  # Eversource, Rate 55
            ("DE", 5027, "5a8330175457a3ef3c914215"),  # Delmarva, medium off-peak
            ("NJ", 963, "60cb6add5457a32424f53d23"),  # Atlantic City Electric, AGS
            ("NY", 16183, "5d8e4c485457a3092c1dcd3f"),  # Rochester G&E, SC 2
            ("NY", 16183, "5d8e4d165457a3d5431dcd3e"),  # Rochester G&E, SC 3
        ]
        prices = [find_supply_price(shipped, *rate, 100, YEAR) for rate in rates]
        assert not any(p.delivery_only or p.has_price for p in prices)

    def test_no_rate_was_given_its_class_by_a_tie(self, listed):
        assert [
            r["label"] for r in listed if r["class_evidence"] == "rate_schedule_tie"
        ] == []

    def test_evidence_columns_hold_short_codes_only(self, listed):
        # Notes written while sorting the rates stay out of the shipped table.
        assert {r["status_evidence"] for r in listed} <= {
            "price", "price_over_text", "supply_test", "sibling", "text_in_band", "by_hand",
        }  # fmt: skip
        assert {r["class_evidence"] for r in listed} <= {
            "single_class", "hourly_service_in_name", "rate_schedule", "rate_schedule_voltage",
            "rate_schedule_kw", "rate_schedule_size", "size_in_name", "kw_window",
            "default_smallest", "override",
        }  # fmt: skip

    def test_every_class_has_12_months_in_each_year_it_has(self, shipped):
        short = [
            (key, year)
            for key, c in shipped.classes.items()
            for year, months in c.usd_per_kwh.items()
            if len(months) != 12 and year < 2026
        ]
        assert short == []

    def test_listed_rates_without_a_price_are_the_known_ones(self, shipped, listed):
        # Con Edison's SC-9 time-of-day rates take hourly supply; no price is in the table.
        missing = sorted(
            r["name"]
            for r in listed
            if any(
                find_supply_price(
                    shipped, r["state"], r["eiaid"], r["label"], kw, YEAR
                ).missing_price
                for kw in (5, 50, 500, 5000)
            )
        )
        assert missing == [
            "SC-9 - General Large TOD Service [NYC]",
            "SC-9 - General Large TOD Service [Westchester]",
        ]

    def test_con_edison_late_months_come_from_the_year_before(self, shipped):
        # "SC-9 - General Large Low Tension Service [NYC]": the 2026 prices of
        # Con Edison's medium class stop at September.
        label = "5cd1fb5c5457a3c52754e9d4"
        price = find_supply_price(shipped, "NY", 4226, label, 300, 2026)
        last_year = find_supply_price(shipped, "NY", 4226, label, 300, 2025)
        assert price.supply_class == "medium"
        assert price.months_from_earlier_years == 3
        assert price.usd_per_kwh[9:] == last_year.usd_per_kwh[9:]

    def test_price_per_kw_adds_up_parts_from_separate_sources(self, shipped):
        # PSE&G, medium class (150 to 500 kW), January 2026: capacity $8.2231
        # plus transmission $13.5213 per kW. The two were once averaged with a
        # $0 from the source that has a price per kWh only. "Rate Schedule GLP"
        # is listed as small (under 150 kW); a 300 kW building moves to medium.
        label = "60ff345e5457a32009225a34"
        price = find_supply_price(shipped, "NJ", 15477, label, 300, 2026)
        assert price.supply_class == "medium"
        assert price.usd_per_kw_month[0] == pytest.approx(8.2231 + 13.5213, abs=1e-4)

    def test_late_2026_price_per_kw_keeps_its_transmission(self, shipped):
        # PSE&G's collected transmission prices stop at October 2026. November
        # and December take October's, so the price per kW stays whole instead
        # of dropping to capacity alone.
        label = "60ff345e5457a32009225a34"
        price = find_supply_price(shipped, "NJ", 15477, label, 300, 2026)
        assert price.usd_per_kw_month[10] == pytest.approx(price.usd_per_kw_month[9])
        assert price.usd_per_kw_month[11] == pytest.approx(price.usd_per_kw_month[9])

    def test_bge_medium_class_follows_the_rates_schedule(self, shipped):
        # BGE prices its medium customers two ways: Schedule GL with transmission
        # as a price per kW, Schedules G and GS with it inside the price per kWh.
        # Both classes cover 25 to 600 kW. A 100 kW building, January 2026:
        gl_label, g_label = "5d54716c5457a3674635a088", "539fb5d4ec4f024bc1dbf93f"
        gl = find_supply_price(shipped, "MD", 1167, gl_label, 100, 2026)
        g = find_supply_price(shipped, "MD", 1167, g_label, 100, 2026)
        assert gl.supply_class == "medium_gl"
        assert gl.usd_per_kwh[0] == pytest.approx(0.11453)
        assert gl.usd_per_kw_month[0] == pytest.approx(5.63)
        assert g.supply_class == "medium"
        assert g.usd_per_kwh[0] == pytest.approx(0.14773)
        assert g.usd_per_kw_month[0] == 0

    def test_bge_schedule_p_under_600_kw_takes_the_gl_class(self, shipped):
        # "Schedule P Primary Voltage Service" is listed as large (600 kW and
        # up). At 100 kW it moves to the medium class of its own schedules.
        label = "5d5474e05457a34e5c35a088"
        price = find_supply_price(shipped, "MD", 1167, label, 100, 2026)
        assert price.supply_class == "medium_gl"

    def test_months_filled_from_the_month_before_keep_the_price_per_kw(self, shipped):
        # Potomac Edison (MD), medium class: no price was published for January
        # and February 2026, so they take December 2025's. That is both parts,
        # the price per kWh and the $15.18 per kW, not the first one alone.
        label = "5bb51de45457a3157168a12a"  # Schedule PH, Type II
        price = find_supply_price(shipped, "MD", 15263, label, 100, 2026)
        before = find_supply_price(shipped, "MD", 15263, label, 100, 2025)
        assert price.supply_class == "medium"
        assert price.usd_per_kwh[:2] == [before.usd_per_kwh[11]] * 2
        assert price.usd_per_kw_month[:2] == [before.usd_per_kw_month[11]] * 2
        assert price.usd_per_kw_month[0] == pytest.approx(15.18)

    def test_no_filled_month_drops_its_class_price_per_kw(self):
        # In the shipped table, a filled month has a price per kW whenever the
        # month before it has one.
        with (
            files("buildstock_rate_impact_calculator.data")
            .joinpath("supply", "supply_prices.csv")
            .open("r", encoding="utf-8", newline="") as fh
        ):
            rows = list(csv.DictReader(fh))
        per_kw = {
            (
                r["state"],
                r["eiaid"],
                r["supply_class"],
                int(r["year"]) * 12 + int(r["month"]),
            ): float(r["supply_usd_per_kw_month"] or 0)
            for r in rows
        }
        dropped = [
            key
            for r, key in zip(rows, per_kw)
            if r["method"].endswith("_filled")
            and per_kw[key] == 0
            and per_kw.get((*key[:3], key[3] - 1), 0) > 0
        ]
        assert dropped == []

    def test_duquesne_light_example(self, shipped):
        # "GM - General Service Medium (Greater than or equal to 25 kW)", Duquesne Light, PA.
        label, utility = "5d69572f5457a3a202c68cdb", 5487
        medium = find_supply_price(shipped, "PA", utility, label, 40, YEAR)
        small = find_supply_price(shipped, "PA", utility, label, 10, YEAR)
        assert medium.supply_class == "medium"
        assert medium.usd_per_kwh == pytest.approx(
            [0.09149, 0.09149, 0.06376, 0.06376, 0.06376, 0.07611,
             0.07611, 0.07611, 0.06762, 0.06762, 0.06762, 0.06747]
        )  # fmt: skip
        assert small.supply_class == "small"
        assert small.usd_per_kwh[0] == pytest.approx(0.086296)
