"""Tests for the unified business review engine."""

import os
from datetime import date

import pandas as pd
import pytest

from claude_ecom.loader import load_orders
from claude_ecom.periods import PeriodRange
from claude_ecom.review_engine import (
    _compute_drivers,
    _compute_monthly_trend,
    build_review_data,
    compute_period_comparison,
    compute_period_summary,
    first_order_by_row,
)

FIXTURES_DIR = os.path.join(os.path.dirname(__file__), "fixtures")
ORDERS_CSV = os.path.join(FIXTURES_DIR, "sample_orders.csv")


@pytest.fixture
def orders():
    return load_orders(ORDERS_CSV)


class TestComputePeriodSummary:
    def test_returns_expected_keys(self, orders):
        period = PeriodRange("June 2025", date(2025, 6, 1), date(2025, 6, 30))
        result = compute_period_summary(orders, period)
        expected_keys = {
            "revenue",
            "orders",
            "aov",
            "customers",
            "new_customers",
            "returning_customers",
            "new_customer_revenue",
            "returning_customer_revenue",
            "new_customer_aov",
            "returning_customer_aov",
            "avg_discount_rate",
            "unknown_customer_revenue",
            "unknown_customer_orders",
            "new_customer_orders",
            "returning_customer_orders",
            "adjustments",
            "adjustment_count",
        }
        assert expected_keys == set(result.keys())

    def test_filters_to_period(self, orders):
        period = PeriodRange("June 2025", date(2025, 6, 1), date(2025, 6, 30))
        result = compute_period_summary(orders, period)
        assert result["revenue"] >= 0
        assert result["orders"] >= 0

    def test_new_vs_returning_split(self, orders):
        period = PeriodRange("June 2025", date(2025, 6, 1), date(2025, 6, 30))
        result = compute_period_summary(orders, period)
        assert result["new_customers"] + result["returning_customers"] == result["customers"]
        assert abs(result["new_customer_revenue"] + result["returning_customer_revenue"] - result["revenue"]) < 0.01

    def test_empty_period_returns_zeros(self, orders):
        period = PeriodRange("Jan 2020", date(2020, 1, 1), date(2020, 1, 31))
        result = compute_period_summary(orders, period)
        assert result["revenue"] == 0.0
        assert result["orders"] == 0
        assert result["customers"] == 0

    def test_has_segment_aov(self, orders):
        period = PeriodRange("June 2025", date(2025, 6, 1), date(2025, 6, 30))
        result = compute_period_summary(orders, period)
        assert "new_customer_aov" in result
        assert "returning_customer_aov" in result

    def test_known_values(self):
        """Hand-checked: line items, time-of-day on the boundary days, new vs returning."""
        df = pd.DataFrame(
            {
                "order_id": ["A", "A", "B", "C", "D", "E"],
                "customer_id": ["c1", "c1", "c2", "c1", "c3", "c2"],
                "order_date": pd.to_datetime(
                    [
                        "2025-05-20 10:00",  # A: c1's first order, before the period
                        "2025-05-20 10:00",
                        "2025-06-01 00:00",  # B: c2 new, first instant of the period
                        "2025-06-10 12:00",  # C: c1 returning
                        "2025-06-30 23:59",  # D: c3 new, last minute of the period
                        "2025-07-01 00:00",  # E: just after the period
                    ]
                ),
                "amount": [10.0, 20.0, 100.0, 50.0, 30.0, 999.0],
                "discount": [0.0, 0.0, 20.0, 0.0, 0.0, 0.0],
            }
        )
        result = compute_period_summary(df, PeriodRange("June", date(2025, 6, 1), date(2025, 6, 30)))
        assert result["revenue"] == 180.0
        assert result["orders"] == 3
        assert result["aov"] == 60.0
        assert result["customers"] == 3
        assert result["new_customers"] == 2
        assert result["returning_customers"] == 1
        assert result["new_customer_revenue"] == 130.0
        assert result["returning_customer_revenue"] == 50.0
        assert result["new_customer_aov"] == 65.0
        assert result["returning_customer_aov"] == 50.0
        assert result["avg_discount_rate"] == pytest.approx(20.0 / 200.0)

    def test_line_items_count_as_one_order(self):
        df = pd.DataFrame(
            {
                "order_id": ["A", "A", "A"],
                "customer_id": ["c1", "c1", "c1"],
                "order_date": pd.to_datetime(["2025-06-05"] * 3),
                "amount": [10.0, 20.0, 30.0],
            }
        )
        result = compute_period_summary(df, PeriodRange("June", date(2025, 6, 1), date(2025, 6, 30)))
        assert result["orders"] == 1
        assert result["aov"] == 60.0

    def test_precomputed_first_order_gives_same_result(self, orders):
        period = PeriodRange("June 2025", date(2025, 6, 1), date(2025, 6, 30))
        plain = compute_period_summary(orders, period)
        cached = compute_period_summary(orders, period, row_first_order=first_order_by_row(orders))
        assert plain == cached

    def test_rows_without_customer_are_never_new(self):
        df = pd.DataFrame(
            {
                "order_id": ["A", "B"],
                "customer_id": ["c1", None],
                "order_date": pd.to_datetime(["2025-06-05", "2025-06-06"]),
                "amount": [10.0, 5.0],
            }
        )
        result = compute_period_summary(df, PeriodRange("June", date(2025, 6, 1), date(2025, 6, 30)))
        assert result["revenue"] == 15.0
        assert result["orders"] == 2
        assert result["customers"] == 1
        assert result["new_customers"] == 1
        assert result["new_customer_revenue"] == 10.0

    def test_rows_without_customer_are_not_returning(self):
        """Released 0.2 counted customer-less revenue as returning-customer revenue."""
        df = pd.DataFrame(
            {
                "order_id": ["A", "B", "C", "C", "D"],
                "customer_id": ["c1", None, None, None, "c1"],
                "order_date": pd.to_datetime(["2025-05-20", "2025-06-06", "2025-06-07", "2025-06-07", "2025-06-10"]),
                "amount": [10.0, 5.0, 7.0, 3.0, 40.0],
            }
        )
        result = compute_period_summary(df, PeriodRange("June", date(2025, 6, 1), date(2025, 6, 30)))
        assert result["revenue"] == 55.0
        assert result["orders"] == 3  # B, C (two lines), D
        assert result["customers"] == 1
        assert result["new_customers"] == 0
        assert result["returning_customers"] == 1
        assert result["returning_customer_revenue"] == 40.0
        assert result["returning_customer_aov"] == 40.0
        assert result["unknown_customer_revenue"] == 15.0
        assert result["unknown_customer_orders"] == 2
        assert result["new_customer_revenue"] + result["returning_customer_revenue"] + result[
            "unknown_customer_revenue"
        ] == pytest.approx(result["revenue"])

    def test_no_missing_customers_means_no_unknown_revenue(self, orders):
        result = compute_period_summary(orders, PeriodRange("June 2025", date(2025, 6, 1), date(2025, 6, 30)))
        assert result["unknown_customer_revenue"] == 0.0
        assert result["unknown_customer_orders"] == 0

    def test_timezone_aware_dates(self):
        df = pd.DataFrame(
            {
                "order_id": ["A", "B"],
                "customer_id": ["c1", "c2"],
                "order_date": pd.to_datetime(["2025-06-30 23:30", "2025-07-01 00:30"]).tz_localize("Asia/Tokyo"),
                "amount": [10.0, 5.0],
            }
        )
        result = compute_period_summary(df, PeriodRange("June", date(2025, 6, 1), date(2025, 6, 30)))
        assert result["revenue"] == 10.0


class TestComputePeriodComparison:
    def test_positive_change(self):
        current = {"revenue": 120.0, "orders": 12}
        previous = {"revenue": 100.0, "orders": 10}
        delta = compute_period_comparison(current, previous)
        assert abs(delta["revenue"] - 0.20) < 0.001
        assert abs(delta["orders"] - 0.20) < 0.001

    def test_negative_change(self):
        current = {"revenue": 80.0}
        previous = {"revenue": 100.0}
        delta = compute_period_comparison(current, previous)
        assert abs(delta["revenue"] - (-0.20)) < 0.001

    def test_zero_previous_is_undefined_not_infinite(self):
        current = {"revenue": 100.0}
        previous = {"revenue": 0.0}
        delta = compute_period_comparison(current, previous)
        assert delta["revenue"] is None

    def test_zero_to_zero_is_no_change(self):
        delta = compute_period_comparison({"revenue": 0.0}, {"revenue": 0.0})
        assert delta["revenue"] == 0.0


class TestBuildReviewData:
    def test_has_required_top_level_keys(self, orders):
        data = build_review_data(orders)
        assert "version" in data
        assert "metadata" in data
        assert "data_coverage" in data
        assert "periods" in data
        assert "health" in data
        assert "action_candidates" in data

    def test_metadata_fields(self, orders):
        data = build_review_data(orders)
        md = data["metadata"]
        assert "generated_at" in md
        assert "data_start" in md
        assert "data_end" in md
        assert "total_orders" in md
        assert "total_customers" in md
        assert "total_revenue" in md

    def test_data_coverage_has_three_periods(self, orders):
        data = build_review_data(orders)
        cov = data["data_coverage"]
        assert "30d" in cov
        assert "90d" in cov
        assert "365d" in cov

    def test_period_blocks_have_expected_structure(self, orders):
        data = build_review_data(orders)
        for period_key, block in data["periods"].items():
            assert "summary" in block
            assert "kpi_tree" in block
            assert "drivers" in block
            summary = block["summary"]
            assert "revenue" in summary
            assert "revenue_change" in summary
            assert "orders" in summary
            assert "aov" in summary

    def test_health_has_checks(self, orders):
        data = build_review_data(orders)
        health = data["health"]
        assert "checks" in health
        assert "top_issues" in health
        assert isinstance(health["checks"], list)
        assert len(health["checks"]) > 0

    def test_specific_period_filter(self, orders):
        data = build_review_data(orders, period="30d")
        cov = data["data_coverage"]
        if cov["30d"]:
            assert "30d" in data["periods"]
            # Should not have other periods when specific period requested
            assert len(data["periods"]) <= 1

    def test_action_candidates_structure(self, orders):
        data = build_review_data(orders)
        for action in data["action_candidates"]:
            assert "action" in action
            assert "source_check" in action
            assert "severity" in action
            assert "timeline" in action

    def test_top_issues_max_10(self, orders):
        data = build_review_data(orders)
        assert len(data["health"]["top_issues"]) <= 10


class TestComputeDrivers:
    def test_basic_decomposition(self):
        current = {"revenue": 1200, "orders": 12, "aov": 100}
        prior = {"revenue": 1000, "orders": 10, "aov": 100}
        drivers = _compute_drivers(current, prior)
        assert drivers["volume_effect"] == 200.0  # 2 extra orders * 100 AOV
        assert drivers["aov_effect"] == 0.0

    def test_zero_prior_revenue(self):
        current = {"revenue": 1000, "orders": 10, "aov": 100}
        prior = {"revenue": 0, "orders": 0, "aov": 0}
        # No base to decompose against
        assert _compute_drivers(current, prior) is None


class TestMonthlyTrend:
    def test_returns_only_data_months(self, orders):
        ref = orders["order_date"].max().date()
        trend = _compute_monthly_trend(orders, ref, days=365)
        # Should not have months with zero data
        for entry in trend:
            assert entry["orders"] > 0 or entry["revenue"] > 0

    def test_no_future_months_with_zero(self, orders):
        ref = orders["order_date"].max().date()
        trend = _compute_monthly_trend(orders, ref, days=365)
        for entry in trend:
            assert entry["revenue"] > 0 or entry["orders"] > 0, f"Month {entry['month']} has zero data but was included"

    def test_trailing_window_bounds(self, orders):
        ref = orders["order_date"].max().date()
        trend = _compute_monthly_trend(orders, ref, days=365)
        from datetime import timedelta

        window_start = ref - timedelta(days=364)
        for entry in trend:
            year, month = map(int, entry["month"].split("-"))
            # Month must overlap with [window_start, ref]
            assert date(year, month, 1) <= ref
            import calendar

            last_day = calendar.monthrange(year, month)[1]
            assert date(year, month, last_day) >= window_start

    def test_each_entry_has_keys(self, orders):
        ref = orders["order_date"].max().date()
        trend = _compute_monthly_trend(orders, ref, days=365)
        for entry in trend:
            assert "month" in entry
            assert "revenue" in entry
            assert "orders" in entry
            assert "aov" in entry
            assert "customers" in entry
            assert "new_customers" in entry
            assert "returning_customers" in entry
            assert "days_with_data" in entry

    def test_partial_flag_on_short_month(self):
        """A month with only 3 days of data should have partial=True."""
        dates = pd.date_range("2025-12-01", "2025-12-31", freq="D")
        rows = []
        for i, d in enumerate(dates):
            rows.append(
                {
                    "order_id": f"O-{i}",
                    "order_date": d,
                    "customer_id": f"C-{i}",
                    "amount": 100.0,
                }
            )
        # Add 3 days in Jan 2026
        for i in range(3):
            d = pd.Timestamp("2026-01-01") + pd.Timedelta(days=i)
            rows.append(
                {
                    "order_id": f"O-jan-{i}",
                    "order_date": d,
                    "customer_id": f"C-jan-{i}",
                    "amount": 100.0,
                }
            )
        df = pd.DataFrame(rows)
        df["order_date"] = pd.to_datetime(df["order_date"])

        trend = _compute_monthly_trend(df, date(2026, 1, 3), days=365)
        jan_entry = [e for e in trend if e["month"] == "2026-01"]
        assert len(jan_entry) == 1
        assert jan_entry[0].get("partial") is True
        assert jan_entry[0]["days_with_data"] == 3


class TestPartialMonth:
    """Tests that partial last month does not cause false-positive MoM checks."""

    def _make_orders_with_partial_month(self):
        """Create orders: full Dec + 3 days of Jan."""
        rows = []
        # Full December
        for i in range(31):
            d = pd.Timestamp("2025-12-01") + pd.Timedelta(days=i)
            rows.append(
                {
                    "order_id": f"O-dec-{i}",
                    "order_date": d,
                    "customer_id": f"C-{i}",
                    "amount": 1000.0,
                    "sku": "SKU-1",
                    "product_name": "P1",
                }
            )
        # Full November
        for i in range(30):
            d = pd.Timestamp("2025-11-01") + pd.Timedelta(days=i)
            rows.append(
                {
                    "order_id": f"O-nov-{i}",
                    "order_date": d,
                    "customer_id": f"C-{i}",
                    "amount": 1000.0,
                    "sku": "SKU-1",
                    "product_name": "P1",
                }
            )
        # 3 days of January (partial)
        for i in range(3):
            d = pd.Timestamp("2026-01-01") + pd.Timedelta(days=i)
            rows.append(
                {
                    "order_id": f"O-jan-{i}",
                    "order_date": d,
                    "customer_id": f"C-jan-{i}",
                    "amount": 100.0,
                    "sku": "SKU-1",
                    "product_name": "P1",
                }
            )
        df = pd.DataFrame(rows)
        df["order_date"] = pd.to_datetime(df["order_date"])
        return df

    def test_mom_not_false_negative(self):
        """MoM should not report -87.8% from 3 days vs full month."""
        from claude_ecom.metrics import compute_revenue_kpis

        orders = self._make_orders_with_partial_month()
        kpis = compute_revenue_kpis(orders)
        assert kpis["partial_last_month"] is True
        # MoM should compare Nov vs Dec (both full), not Jan(partial) vs Dec
        mom = kpis["mom_growth_latest"]
        # Nov and Dec have similar revenue, so MoM should be close to 0
        assert abs(mom) < 0.2, f"MoM {mom:.1%} looks like a partial-month false positive"

    def test_r01_check_has_partial_note(self):
        """R01 check message should note partial month exclusion."""
        from claude_ecom.metrics import compute_cohort_kpis, compute_revenue_kpis

        orders = self._make_orders_with_partial_month()
        rev_kpis = compute_revenue_kpis(orders)
        cohort_kpis = compute_cohort_kpis(orders)
        from claude_ecom.review_engine import _build_checks

        checks = _build_checks(rev_kpis, cohort_kpis, orders)
        r01 = [c for c in checks if c.check_id == "monthly_revenue_trend"][0]
        assert "partial month excluded" in r01.message


class TestDataQuality:
    def test_data_quality_in_review_json(self, orders):
        data = build_review_data(orders)
        assert "data_quality" in data
        assert isinstance(data["data_quality"], list)

    def test_short_data_warns(self):
        """Fewer than 90 days of data should produce a short_data_span warning."""
        rows = []
        for i in range(30):
            d = pd.Timestamp("2025-12-01") + pd.Timedelta(days=i)
            rows.append(
                {
                    "order_id": f"O-{i}",
                    "order_date": d,
                    "customer_id": f"C-{i}",
                    "amount": 100.0,
                    "sku": "SKU-1",
                    "product_name": "P1",
                }
            )
        df = pd.DataFrame(rows)
        df["order_date"] = pd.to_datetime(df["order_date"])
        data = build_review_data(df)
        types = [w["type"] for w in data["data_quality"]]
        assert "short_data_span" in types

    def test_partial_month_warning(self):
        """Partial last month should produce a partial_period warning."""
        rows = []
        # Full November + December
        for i in range(61):
            d = pd.Timestamp("2025-11-01") + pd.Timedelta(days=i)
            rows.append(
                {
                    "order_id": f"O-{i}",
                    "order_date": d,
                    "customer_id": f"C-{i % 20}",
                    "amount": 100.0,
                    "sku": "SKU-1",
                    "product_name": "P1",
                }
            )
        # 3 days of January (partial)
        for i in range(3):
            d = pd.Timestamp("2026-01-01") + pd.Timedelta(days=i)
            rows.append(
                {
                    "order_id": f"O-jan-{i}",
                    "order_date": d,
                    "customer_id": f"C-jan-{i}",
                    "amount": 100.0,
                    "sku": "SKU-1",
                    "product_name": "P1",
                }
            )
        df = pd.DataFrame(rows)
        df["order_date"] = pd.to_datetime(df["order_date"])
        data = build_review_data(df)
        types = [w["type"] for w in data["data_quality"]]
        assert "partial_period" in types


class TestMonthlyTrendIn365dBlock:
    def test_365d_has_monthly_trend(self, orders):
        data = build_review_data(orders)
        if data["data_coverage"]["365d"] and "365d" in data["periods"]:
            assert "monthly_trend" in data["periods"]["365d"]
            trend = data["periods"]["365d"]["monthly_trend"]
            # All entries should have data
            for entry in trend:
                assert entry["orders"] > 0 or entry["revenue"] > 0


# ---------------------------------------------------------------------------
# Comparison guard: a prior window the data does not cover is never compared
# ---------------------------------------------------------------------------


def _flat_orders(days, start="2025-01-01", amount=100.0, n_customers=50):
    """One order per day, constant amount — any reported growth is an artefact."""
    dates = pd.date_range(start, periods=days, freq="D")
    return pd.DataFrame(
        {
            "order_id": [f"O-{i}" for i in range(days)],
            "order_date": dates,
            "customer_id": [f"C-{i % n_customers}" for i in range(days)],
            "amount": amount,
        }
    )


def _change_fields(block):
    return {k: v for part in ("summary", "kpi_tree") for k, v in block[part].items() if k.endswith("_change")}


class TestComparisonGuard:
    def test_401_flat_days_reports_no_yearly_growth(self):
        """Regression: 401 flat days used to report +913.9% yearly revenue growth."""
        data = build_review_data(_flat_orders(401))
        assert data["data_coverage"]["365d"] is True
        block = data["periods"]["365d"]
        assert block["summary"]["revenue"] == 36500.0
        assert block["comparison"]["available"] is False
        assert block["comparison"]["prior"]["days_covered"] == 36
        assert block["comparison"]["prior"]["days"] == 365
        assert "36 of 365 days" in block["comparison"]["reason"]
        changes = _change_fields(block)
        assert len(changes) == 6
        assert all(v is None for v in changes.values()), changes
        assert block["drivers"] is None

    def test_401_flat_days_shorter_windows_still_compare(self):
        data = build_review_data(_flat_orders(401))
        for p in ("30d", "90d"):
            block = data["periods"][p]
            assert block["comparison"]["available"] is True
            assert block["comparison"]["reason"] is None
            assert block["summary"]["revenue_change"] == 0.0
            assert block["summary"]["orders_change"] == 0.0

    def test_730_flat_days_reports_zero_growth(self):
        data = build_review_data(_flat_orders(730))
        block = data["periods"]["365d"]
        assert block["comparison"]["available"] is True
        assert block["comparison"]["prior"]["days_covered"] == 365
        assert block["summary"]["revenue_change"] == 0.0
        assert block["summary"]["orders_change"] == 0.0
        assert block["summary"]["aov_change"] == 0.0
        # The prior year starts on the first order date, so new vs returning is not comparable: no mix effect.
        assert block["drivers"] == {
            "revenue_delta": 0.0,
            "volume_effect": 0.0,
            "mix_effect": None,
            "aov_effect": 0.0,
            "adjustment_effect": 0.0,
        }

    def test_45_days_reports_30d_without_comparison(self):
        """45 days used to pass the 30d threshold and compare against a 15-day prior window."""
        data = build_review_data(_flat_orders(45))
        assert data["data_coverage"] == {"30d": True, "90d": False, "365d": False}
        assert list(data["periods"]) == ["30d"]
        block = data["periods"]["30d"]
        assert block["summary"]["revenue"] == 3000.0
        assert block["comparison"]["available"] is False
        assert block["comparison"]["prior"]["days_covered"] == 15
        assert all(v is None for v in _change_fields(block).values())
        assert block["drivers"] is None

    def test_60_days_reports_30d_with_comparison(self):
        block = build_review_data(_flat_orders(60))["periods"]["30d"]
        assert block["comparison"]["available"] is True
        assert block["summary"]["revenue_change"] == 0.0

    def test_unavailable_comparison_is_flagged_in_data_quality(self):
        data = build_review_data(_flat_orders(401))
        entries = [w for w in data["data_quality"] if w["type"] == "comparison_unavailable"]
        assert [w["period"] for w in entries] == ["365d"]
        assert entries[0]["prior_days_covered"] == 36
        assert entries[0]["prior_days"] == 365
        assert "36 of 365 days" in entries[0]["message"]

    def test_no_flag_when_all_comparisons_available(self):
        data = build_review_data(_flat_orders(730))
        assert not [w for w in data["data_quality"] if w["type"] == "comparison_unavailable"]

    def test_window_is_reported(self):
        block = build_review_data(_flat_orders(401))["periods"]["30d"]
        assert block["window"]["end"] == "2026-02-05"
        assert block["window"]["start"] == "2026-01-07"
        assert block["window"]["days"] == 30
        assert block["window"]["complete"] is True

    def test_zero_base_change_is_null(self):
        """Prior window fully covered but empty for a metric: change is None, never inf."""
        # 90 days: the prior 30d window has 30 days of earlier data, enough to split new/returning.
        df = _flat_orders(90, n_customers=1000)  # every customer new, nobody returning
        block = build_review_data(df)["periods"]["30d"]
        assert block["comparison"]["available"] is True
        assert block["kpi_tree"]["returning_customers"] == 0
        assert block["kpi_tree"]["returning_customers_change"] == 0.0  # 0 -> 0
        df.loc[df.index[-1], "customer_id"] = "C-0"  # one returning customer, none before
        block = build_review_data(df)["periods"]["30d"]
        assert block["kpi_tree"]["returning_customers"] == 1
        assert block["kpi_tree"]["returning_customers_change"] is None

    def test_review_json_has_no_infinity_or_nan(self, tmp_path):
        import json

        from claude_ecom.report import generate_review_json

        for days in (45, 401, 730):
            path = generate_review_json(build_review_data(_flat_orders(days)), output_dir=str(tmp_path / str(days)))
            text = open(path, encoding="utf-8").read()
            assert "Infinity" not in text
            assert "NaN" not in text

            def _reject(token):
                raise AssertionError(f"non-finite constant {token} in review.json")

            json.loads(text, parse_constant=_reject)


class TestMonthOverMonthGuard:
    """MoM checks only compare months the data fully covers."""

    @staticmethod
    def _checks(df):
        from claude_ecom.metrics import compute_cohort_kpis, compute_revenue_kpis
        from claude_ecom.review_engine import _build_checks

        return {c.check_id: c for c in _build_checks(compute_revenue_kpis(df), compute_cohort_kpis(df), df)}

    def test_base_month_cut_by_data_start_is_not_compared(self):
        """Data starts mid-February: March vs half a February is not growth."""
        df = _flat_orders(45, start="2025-02-15")  # 2025-02-15 .. 2025-03-31
        checks = self._checks(df)
        r01 = checks["monthly_revenue_trend"]
        assert r01.result == "na"
        assert r01.current_value is None
        assert r01.message == "MoM revenue growth: not evaluated, 2025-02 is only partly covered by the data"
        # The other two month-over-month checks say the same, instead of disappearing.
        assert checks["aov_trend"].result == "na"
        assert (
            checks["aov_trend"].message == "AOV MoM change: not evaluated, 2025-02 is only partly covered by the data"
        )
        assert checks["order_count_trend"].result == "na"
        assert checks["order_count_trend"].message.endswith("2025-02 is only partly covered by the data")

    def test_latest_month_cut_by_data_end_is_excluded(self):
        """Data ends on the 20th: 20 days vs a full month is not a decline."""
        df = _flat_orders(79, start="2025-01-01")  # 2025-01-01 .. 2025-03-20
        checks = self._checks(df)
        r01 = checks["monthly_revenue_trend"]
        assert "partial month excluded" in r01.message
        # Feb vs Jan, not Mar vs Feb; per day, so the flat store shows no change (the totals differ by -9.7%).
        assert r01.current_value == pytest.approx(0.0)
        assert "(average revenue per day, 2025-02 vs 2025-01)" in r01.message
        assert "partial month excluded" in checks["order_count_trend"].message
        types = [w["type"] for w in build_review_data(df)["data_quality"]]
        assert "partial_period" in types

    def test_complete_months_compare_as_before(self):
        df = _flat_orders(90, start="2025-01-01")  # Jan, Feb, Mar complete
        r01 = self._checks(df)["monthly_revenue_trend"]
        assert "partial" not in r01.message
        assert r01.current_value == pytest.approx(0.0)  # Mar vs Feb per day; the totals differ by +10.7%


class TestMonthlyTrendCoverage:
    def test_month_cut_by_data_start_is_partial(self):
        df = _flat_orders(45, start="2025-02-15")
        trend = _compute_monthly_trend(df, date(2025, 3, 31), days=365)
        feb, mar = trend
        assert feb["month"] == "2025-02"
        assert feb["days_covered"] == 14
        assert feb.get("partial") is True
        assert mar["days_covered"] == 31
        assert "partial" not in mar

    def test_month_cut_by_data_end_is_partial_even_past_half(self):
        df = _flat_orders(79, start="2025-01-01")  # ends 2025-03-20
        trend = _compute_monthly_trend(df, date(2025, 3, 20), days=365)
        assert trend[-1]["month"] == "2025-03"
        assert trend[-1]["days_with_data"] == 20
        assert trend[-1].get("partial") is True


class TestMetadata:
    def test_fallback_assumes_nothing(self):
        md = build_review_data(_flat_orders(60))["metadata"]
        assert md["currency"] is None
        assert md["revenue_basis"] == "as_supplied"
        assert md["revenue_definition"] == (
            "Amount column used as supplied; tax, shipping and refund treatment not verified"
        )
        assert md["grain"] == "order"
        assert md["new_customer_definition"] == "First order in the supplied data falls inside the period"
        assert md["data_start"] == "2025-01-01"
        assert md["data_end"] == "2025-03-01"

    def test_reads_loader_attrs(self):
        df = _flat_orders(60)
        df.attrs.update(
            {
                "currency": "JPY",
                "revenue_basis": "net_sales",
                "revenue_definition": "Net sales after discounts, before tax and shipping",
                "grain": "line_item",
                "load_warnings": [{"type": "mixed_currency", "message": "2 currencies found"}],
            }
        )
        data = build_review_data(df)
        md = data["metadata"]
        assert md["currency"] == "JPY"
        assert md["revenue_basis"] == "net_sales"
        assert md["revenue_definition"] == "Net sales after discounts, before tax and shipping"
        assert md["grain"] == "line_item"
        assert {"type": "mixed_currency", "message": "2 currencies found"} in data["data_quality"]

    def test_mixed_currency_is_rejected(self):
        df = _flat_orders(60)
        df.attrs["currency"] = "mixed"
        with pytest.raises(ValueError, match="--only-currency"):
            build_review_data(df)

    def test_grain_inferred_from_repeated_order_ids(self):
        df = _flat_orders(60)
        df = pd.concat([df, df.iloc[:5]], ignore_index=True)
        assert build_review_data(df)["metadata"]["grain"] == "line_item"

    def test_string_load_warnings_are_wrapped(self):
        df = _flat_orders(60)
        df.attrs["load_warnings"] = ["refunds were not subtracted"]
        data = build_review_data(df)
        assert {"type": "load_warning", "message": "refunds were not subtracted"} in data["data_quality"]


SHOPIFY_CSV = os.path.join(FIXTURES_DIR, "shopify_orders_export.csv")


class TestUnknownCustomers:
    """Orders without a customer id are revenue, but neither new nor returning."""

    def test_shopify_export_splits_add_up_to_revenue(self):
        data = build_review_data(load_orders(SHOPIFY_CSV))
        block = data["periods"]["30d"]
        tree, revenue = block["kpi_tree"], block["summary"]["revenue"]
        # #1008 (20.00 net sales, no email) is inside the 30d window
        assert tree["unknown_customer_revenue"] == pytest.approx(20.0)
        assert tree["unknown_customer_orders"] == 1
        total = tree["new_customer_revenue"] + tree["returning_customer_revenue"] + tree["unknown_customer_revenue"]
        assert total == pytest.approx(revenue)
        shares = (
            tree["new_customer_revenue_share"]
            + tree["returning_customer_revenue_share"]
            + tree["unknown_customer_revenue_share"]
        )
        assert shares == pytest.approx(1.0)
        # The loader already reported it; the engine does not repeat it.
        assert [w["type"] for w in data["data_quality"]].count("missing_customer_id") == 1

    def test_engine_flags_missing_customers_without_loader(self):
        df = _flat_orders(60)
        df["customer_id"] = df["customer_id"].astype(object)
        df.loc[df.index[-3:], "customer_id"] = None
        data = build_review_data(df)
        entries = [w for w in data["data_quality"] if w["type"] == "missing_customer_id"]
        assert len(entries) == 1
        assert "3 of 60 orders" in entries[0]["message"]
        tree = data["periods"]["30d"]["kpi_tree"]
        assert tree["unknown_customer_revenue"] == 300.0
        assert tree["unknown_customer_orders"] == 3

    def test_repeat_revenue_check_ignores_unattributed_revenue(self):
        from claude_ecom.metrics import compute_revenue_kpis

        df = pd.DataFrame(
            {
                "order_id": ["A", "B", "C", "D"],
                "customer_id": ["c1", "c1", None, None],
                "order_date": pd.to_datetime(["2025-01-01", "2025-02-01", "2025-02-02", "2025-02-03"]),
                "amount": [100.0, 100.0, 300.0, 500.0],
            }
        )
        kpis = compute_revenue_kpis(df)
        # c1's second order is the only repeat revenue: 100 of the 200 attributable
        assert kpis["repeat_revenue_share"] == pytest.approx(0.5)
        assert kpis["unattributed_revenue_share"] == pytest.approx(0.8)
        assert kpis["top10_customer_share"] == pytest.approx(1.0)
        check = {c["id"]: c for c in build_review_data(df)["health"]["checks"]}["repeat_customer_revenue_share"]
        assert check["value"] == pytest.approx(0.5)
        assert "80.0% of revenue has none" in check["message"]


class TestNewVsReturningComparison:
    """New/returning changes need history before the prior window, not just a covered prior window."""

    def test_prior_window_at_data_start_has_no_customer_split_change(self):
        # 60 days: the prior 30d window starts on the first order date, so everyone in it looks new.
        data = build_review_data(_flat_orders(60))
        block = data["periods"]["30d"]
        assert block["comparison"]["available"] is True
        assert block["summary"]["revenue_change"] == 0.0
        assert block["kpi_tree"]["new_customers_change"] is None
        assert block["kpi_tree"]["returning_customers_change"] is None
        split = block["new_vs_returning_comparison"]
        assert split["available"] is False
        assert split["history_days"] == 0
        entries = [w for w in data["data_quality"] if w["type"] == "new_vs_returning_comparison_unavailable"]
        assert [w["period"] for w in entries] == ["30d"]

    def test_split_change_reported_with_a_window_of_history(self):
        data = build_review_data(_flat_orders(90))
        block = data["periods"]["30d"]
        assert block["new_vs_returning_comparison"] == {"available": True, "history_days": 30, "reason": None}
        # 50 customers in rotation: prior window 10 returning (20 new), current window 30 returning
        assert block["kpi_tree"]["returning_customers_change"] == 2.0
        assert not [w for w in data["data_quality"] if w["type"] == "new_vs_returning_comparison_unavailable"]

    def test_730_days_yearly_split_not_compared(self):
        """Flat 730 days: the prior year has no earlier data, so -100% new customers would be an artefact."""
        block = build_review_data(_flat_orders(730))["periods"]["365d"]
        assert block["summary"]["revenue_change"] == 0.0
        assert block["kpi_tree"]["new_customers_change"] is None
        assert block["new_vs_returning_comparison"]["available"] is False

    def test_no_comparison_means_no_split_block(self):
        block = build_review_data(_flat_orders(45))["periods"]["30d"]
        assert block["new_vs_returning_comparison"] is None


class TestDaysToSecondPurchaseCheck:
    def test_check_uses_first_to_second_gap(self):
        # c1: orders on day 0, 10, 100 -> second purchase after 10 days; consecutive gaps average 50.
        df = pd.DataFrame(
            {
                "order_id": ["A", "B", "C", "D"],
                "customer_id": ["c1", "c1", "c1", "c2"],
                "order_date": pd.to_datetime(["2025-01-01", "2025-01-11", "2025-04-11", "2025-01-05"]),
                "amount": 10.0,
            }
        )
        check = {c["id"]: c for c in build_review_data(df)["health"]["checks"]}["days_to_second_purchase"]
        assert check["value"] == 10.0
        assert check["result"] == "pass"
        assert "first to second order" in check["message"]

    def test_na_without_second_orders(self):
        df = _flat_orders(40, n_customers=1000)
        check = {c["id"]: c for c in build_review_data(df)["health"]["checks"]}["days_to_second_purchase"]
        assert check["result"] == "na"
        assert check["value"] is None


class TestMonthOverMonthZeroBase:
    def test_aov_change_from_zero_base_is_na_not_zero(self):
        from claude_ecom.metrics import compute_cohort_kpis, compute_revenue_kpis
        from claude_ecom.review_engine import _build_checks

        df = _flat_orders(90, start="2025-01-01")  # Jan, Feb, Mar complete
        df.loc[df["order_date"].dt.month == 2, "amount"] = 0.0  # February: orders, but no revenue
        checks = {c.check_id: c for c in _build_checks(compute_revenue_kpis(df), compute_cohort_kpis(df), df)}
        assert checks["aov_trend"].result == "na"
        assert checks["aov_trend"].current_value is None
        # Orders per day: one a day in both months, so no change (the totals differ only by month length).
        assert checks["order_count_trend"].current_value == pytest.approx(0.0)


# ---------------------------------------------------------------------------
# Revenue drivers: volume, mix (new / returning / no customer id) and AOV
# ---------------------------------------------------------------------------


def _segments(new, returning, unknown):
    """A period summary from (orders, revenue) per segment."""
    orders = new[0] + returning[0] + unknown[0]
    revenue = new[1] + returning[1] + unknown[1]
    return {
        "revenue": revenue,
        "orders": orders,
        "aov": revenue / orders if orders else 0.0,
        "new_customer_orders": new[0],
        "new_customer_revenue": new[1],
        "returning_customer_orders": returning[0],
        "returning_customer_revenue": returning[1],
        "unknown_customer_orders": unknown[0],
        "unknown_customer_revenue": unknown[1],
    }


def _drivers_sum(d):
    return d["volume_effect"] + (d["mix_effect"] or 0.0) + d["aov_effect"] + d["adjustment_effect"]


def _random_store(seed=7, days=800, n_orders=3000):
    """Line items over ~two years, uneven AOVs, some orders without a customer id."""
    import numpy as np

    rng = np.random.default_rng(seed)
    order_day = np.sort(rng.integers(0, days, n_orders))
    customer = rng.integers(0, 600, n_orders).astype(object)
    customer[rng.random(n_orders) < 0.06] = None
    lines = rng.integers(1, 4, n_orders)
    idx = np.repeat(np.arange(n_orders), lines)
    return pd.DataFrame(
        {
            "order_id": [f"O{i}" for i in idx],
            "order_date": pd.Timestamp("2024-01-01") + pd.to_timedelta(order_day[idx], unit="D"),
            "customer_id": [None if customer[i] is None else f"c{customer[i]}" for i in idx],
            "amount": rng.gamma(2.0, 40.0, len(idx)).round(2),
        }
    )


class TestDriversDecomposition:
    def test_hand_checked_example(self):
        # Prior: new 2 orders / 100 (AOV 50), returning 8 / 1,200 (AOV 150): 10 orders, AOV 130.
        # Current: new 5 / 300 (AOV 60), returning 5 / 800 (AOV 160), no customer id 2 / 40 (AOV 20).
        prior = _segments((2, 100.0), (8, 1200.0), (0, 0.0))
        current = _segments((5, 300.0), (5, 800.0), (2, 40.0))
        d = _compute_drivers(current, prior)
        assert d["revenue_delta"] == -160.0
        assert d["volume_effect"] == 260.0  # 2 more orders x 130
        # new (5 - 12 x 0.2) x 50 = 130; returning (5 - 12 x 0.8) x 150 = -690; unknown is new: 2 x 20 = 40
        assert d["mix_effect"] == -520.0
        # within segments: new 5 x (60 - 50) = 50, returning 5 x (160 - 150) = 50, unknown 0
        assert d["aov_effect"] == 100.0
        assert _drivers_sum(d) == d["revenue_delta"]

    def test_mix_is_no_longer_always_zero(self):
        """Released 0.2 had mix_effect = 0 by construction (revenue = orders x AOV)."""
        prior = _segments((5, 250.0), (5, 1000.0), (0, 0.0))
        current = _segments((2, 100.0), (8, 1600.0), (0, 0.0))  # same orders, same segment AOVs, richer mix
        d = _compute_drivers(current, prior)
        assert d["volume_effect"] == 0.0
        assert d["aov_effect"] == 0.0
        assert d["mix_effect"] == d["revenue_delta"] == 450.0

    def test_segment_missing_in_current_period(self):
        prior = _segments((2, 100.0), (6, 600.0), (2, 40.0))
        current = _segments((3, 150.0), (7, 700.0), (0, 0.0))  # no orders without a customer id now
        d = _compute_drivers(current, prior)
        assert d["revenue_delta"] == 110.0
        assert _drivers_sum(d) == pytest.approx(110.0, abs=1e-9)
        assert d["aov_effect"] == 0.0  # segment AOVs unchanged; the vanished segment weighs nothing

    def test_segment_missing_in_both_periods_and_no_current_orders(self):
        prior = _segments((0, 0.0), (4, 400.0), (0, 0.0))
        d = _compute_drivers(_segments((0, 0.0), (0, 0.0), (0, 0.0)), prior)
        assert d == {
            "revenue_delta": -400.0,
            "volume_effect": -400.0,
            "mix_effect": 0.0,
            "aov_effect": 0.0,
            "adjustment_effect": 0.0,
        }

    def test_null_cases_unchanged(self):
        current = _segments((1, 10.0), (1, 10.0), (0, 0.0))
        assert _compute_drivers(current, _segments((0, 0.0), (0, 0.0), (0, 0.0))) is None
        assert _compute_drivers(current, _segments((3, 0.0), (0, 0.0), (0, 0.0))) is None  # orders, no revenue

    def test_mix_is_null_when_new_vs_returning_is_not_comparable(self):
        prior = _segments((2, 100.0), (8, 1200.0), (0, 0.0))
        current = _segments((5, 300.0), (5, 800.0), (2, 40.0))
        d = _compute_drivers(current, prior, split_comparable=False)
        assert d["mix_effect"] is None
        assert d["volume_effect"] == 260.0
        assert d["aov_effect"] == -420.0  # the whole AOV change: 12 x (95 - 130)
        assert _drivers_sum(d) == d["revenue_delta"]

    def test_rounding_keeps_the_sum_exact(self):
        prior = _segments((3, 100.0), (7, 233.33), (1, 0.01))
        current = _segments((7, 211.11), (3, 99.99), (2, 0.05))
        d = _compute_drivers(current, prior)
        assert _drivers_sum(d) == pytest.approx(d["revenue_delta"], abs=1e-9)
        assert d["revenue_delta"] == round((211.11 + 99.99 + 0.05) - (100.0 + 233.33 + 0.01), 2)

    @pytest.mark.parametrize(
        "make",
        [
            lambda: load_orders(ORDERS_CSV),
            lambda: load_orders(SHOPIFY_CSV),
            lambda: _flat_orders(401),
            lambda: _flat_orders(730),
            lambda: _random_store(seed=7),
            lambda: _random_store(seed=11, days=500, n_orders=1500),
        ],
        ids=["sample", "shopify", "flat401", "flat730", "random7", "random11"],
    )
    def test_effects_sum_to_revenue_change_on_datasets(self, make):
        from claude_ecom.periods import prior_trailing_window, trailing_window

        orders = make()
        data = build_review_data(orders)
        ref = date.fromisoformat(data["metadata"]["data_end"])
        checked = 0
        for p, block in data["periods"].items():
            d = block["drivers"]
            if not block["comparison"]["available"]:
                assert d is None
                continue
            days = int(p[:-1])
            cur = compute_period_summary(orders, trailing_window(ref, days))
            prev = compute_period_summary(orders, prior_trailing_window(ref, days))
            assert d["revenue_delta"] == pytest.approx(round(cur["revenue"] - prev["revenue"], 2), abs=1e-6)
            assert _drivers_sum(d) == pytest.approx(d["revenue_delta"], abs=1e-6)
            # mix is reported exactly when new vs returning is comparable
            assert (d["mix_effect"] is None) == (not block["new_vs_returning_comparison"]["available"])
            if d["mix_effect"] is not None:
                # the AOV effect is the within-segment change, computed independently here
                within = 0.0
                for seg in ("new_customer", "returning_customer", "unknown_customer"):
                    o0, o1 = prev[f"{seg}_orders"], cur[f"{seg}_orders"]
                    if o1:
                        base = prev[f"{seg}_revenue"] / o0 if o0 else cur[f"{seg}_revenue"] / o1
                        within += cur[f"{seg}_revenue"] - o1 * base
                assert d["aov_effect"] == pytest.approx(within, abs=0.02)
            checked += 1
        assert checked  # every dataset here has at least one comparable window

    def test_random_store_has_nonzero_mix(self):
        data = build_review_data(_random_store(seed=7))
        mixes = [b["drivers"]["mix_effect"] for b in data["periods"].values() if b["drivers"]]
        assert any(m not in (None, 0.0) for m in mixes)

    def test_new_vs_returning_reason_mentions_mix(self):
        data = build_review_data(_flat_orders(60))
        assert data["periods"]["30d"]["drivers"]["mix_effect"] is None
        entry = next(w for w in data["data_quality"] if w["type"] == "new_vs_returning_comparison_unavailable")
        assert "drivers.mix_effect" in entry["message"]

    def test_summary_carries_segment_order_counts(self):
        result = compute_period_summary(
            pd.DataFrame(
                {
                    "order_id": ["A", "B", "B", "C", "D"],
                    "customer_id": ["c1", "c2", "c2", "c1", None],
                    "order_date": pd.to_datetime(
                        ["2025-05-01", "2025-06-02", "2025-06-02", "2025-06-03", "2025-06-04"]
                    ),
                    "amount": [10.0, 5.0, 5.0, 20.0, 7.0],
                }
            ),
            PeriodRange("June", date(2025, 6, 1), date(2025, 6, 30)),
        )
        assert (result["new_customer_orders"], result["returning_customer_orders"]) == (1, 1)
        assert result["unknown_customer_orders"] == 1
        assert result["new_customer_orders"] + result["returning_customer_orders"] + 1 == result["orders"]


# ---------------------------------------------------------------------------
# Data span (inclusive) and annualised revenue
# ---------------------------------------------------------------------------


def _impact(data, check_id):
    return next(i["estimated_annual_impact"] for i in data["health"]["top_issues"] if i["id"] == check_id)


class TestSpanAndAnnualisation:
    def test_span_counts_both_end_dates(self):
        data = build_review_data(load_orders(ORDERS_CSV))  # 2025-01-01 .. 2025-12-30
        entry = next(w for w in data["data_quality"] if w["type"] == "limited_data_span")
        assert entry["days"] == 364  # was 363
        assert "Data spans 364 days" in entry["message"]

    def test_full_calendar_year_is_not_limited(self):
        data = build_review_data(_flat_orders(365))  # 2025-01-01 .. 2025-12-31
        assert not [w for w in data["data_quality"] if w["type"] in ("limited_data_span", "short_data_span")]

    def test_short_span_days(self):
        data = build_review_data(_flat_orders(30))
        assert next(w for w in data["data_quality"] if w["type"] == "short_data_span")["days"] == 30  # was 29

    def test_annualised_revenue_both_ways(self):
        from claude_ecom.review_engine import annualised_revenue

        assert annualised_revenue(40100.0, 401) == pytest.approx(36500.0)
        assert annualised_revenue(73000.0, 730) == pytest.approx(36500.0)
        assert annualised_revenue(20000.0, 200) == pytest.approx(36500.0)
        assert annualised_revenue(0.0, 200) == 0.0
        assert annualised_revenue(100.0, 0) == 0.0

    @pytest.mark.parametrize("days", [200, 401, 730])
    def test_impact_uses_one_year_of_revenue(self, days):
        # One large first order makes large_order_dependency fail, so there is always an issue to size.
        df = _flat_orders(days)
        df.loc[0, "amount"] = 20000.0
        data = build_review_data(df)
        annual = float(df["amount"].sum()) * 365 / days
        assert _impact(data, "large_order_dependency") == round(annual * 0.005, 0)
        pct = {"critical": 0.03, "high": 0.015, "medium": 0.005}
        for issue in data["health"]["top_issues"]:
            share = pct[issue["severity"]] * (0.5 if issue["result"] == "watch" else 1.0)
            assert issue["estimated_annual_impact"] == round(annual * share, 0), issue["id"]

    def test_401_days_impact_no_longer_overstated(self):
        data = build_review_data(_flat_orders(401))
        assert _impact(data, "monthly_revenue_trend") == 274.0  # 36,500 x 0.75%; was 301 from 40,100


# ---------------------------------------------------------------------------
# Month-over-month checks: one wording for the three
# ---------------------------------------------------------------------------


def _mom(df):
    from claude_ecom.metrics import compute_cohort_kpis, compute_revenue_kpis
    from claude_ecom.review_engine import _build_checks

    checks = {c.check_id: c for c in _build_checks(compute_revenue_kpis(df), compute_cohort_kpis(df), df)}
    return [checks[k] for k in ("monthly_revenue_trend", "aov_trend", "order_count_trend")]


class TestMonthOverMonthReasons:
    def test_zero_revenue_base_month(self):
        df = _flat_orders(90)  # Jan, Feb, Mar complete
        df.loc[df["order_date"].dt.month == 2, "amount"] = 0.0
        rev, aov, cnt = _mom(df)
        # Before: "Insufficient data for MoM growth (<2 months)"
        assert rev.result == "na" and rev.message == "MoM revenue growth: undefined (zero base month 2025-02)"
        assert aov.result == "na" and aov.message == "AOV MoM change: undefined (zero base month 2025-02)"
        assert cnt.result != "na"

    def test_zero_base_keeps_partial_month_suffix(self):
        df = _flat_orders(100)  # ends 2025-04-10: April is partial, so March is compared with February
        df.loc[df["order_date"].dt.month == 2, "amount"] = 0.0
        rev, aov, cnt = _mom(df)
        assert rev.message == "MoM revenue growth: undefined (zero base month 2025-02) (partial month excluded)"
        assert aov.message == "AOV MoM change: undefined (zero base month 2025-02) (partial month excluded)"
        assert cnt.message.endswith("(partial month excluded)")

    def test_month_without_orders_is_a_zero_base_for_all_three(self):
        df = _flat_orders(90)
        df = df[df["order_date"].dt.month != 2]
        for check in _mom(df):
            assert check.result == "na"
            assert check.message.endswith(": undefined (no orders in base month 2025-02)")

    def test_too_few_months_gives_one_reason(self):
        for check in _mom(_flat_orders(31)):  # January only
            assert check.result == "na"
            assert check.message.endswith(": not evaluated, fewer than two complete months")

    def test_partly_covered_base_keeps_suffix(self):
        orders = load_orders(SHOPIFY_CSV)  # 2025-01-13 .. 2025-03-28: March partial, January partly covered
        for check in _mom(orders):
            assert check.result == "na"
            assert check.message.endswith(
                "not evaluated, 2025-01 is only partly covered by the data (partial month excluded)"
            )

    def test_partial_period_entry_states_coverage(self):
        data = build_review_data(load_orders(SHOPIFY_CSV))
        entry = next(w for w in data["data_quality"] if w["type"] == "partial_period")
        assert entry["days_covered"] == 28
        assert entry["days_with_data"] == 4
        assert "inside the data for 28 of its 31 days and has orders on 4 of them" in entry["message"]


# ---------------------------------------------------------------------------
# Monthly trend: customer history behind each month
# ---------------------------------------------------------------------------


class TestMonthlyTrendHistory:
    def test_each_entry_has_history_days(self):
        trend = build_review_data(_flat_orders(401))["periods"]["365d"]["monthly_trend"]
        history = {e["month"]: e["history_days_before_month"] for e in trend}
        assert history["2025-02"] == 36  # the window starts 2025-02-06, 36 days after the data does
        assert history["2025-03"] == 59
        assert history["2025-04"] == 90
        assert history["2026-02"] == 396

    def test_short_history_months_flagged_once(self):
        data = build_review_data(load_orders(ORDERS_CSV))  # starts 2025-01-01
        entries = [w for w in data["data_quality"] if w["type"] == "short_customer_history"]
        assert len(entries) == 1
        assert entries[0]["months"] == ["2025-01", "2025-02", "2025-03"]
        assert entries[0]["period"] == "365d"
        assert "2025-01 to 2025-03" in entries[0]["message"]
        trend = data["periods"]["365d"]["monthly_trend"]
        assert trend[0]["history_days_before_month"] == 0
        assert trend[0]["new_customers"] == trend[0]["customers"]  # every January customer looks new

    def test_no_flag_with_a_year_of_history(self):
        data = build_review_data(_flat_orders(730))
        assert not [w for w in data["data_quality"] if w["type"] == "short_customer_history"]
        assert min(e["history_days_before_month"] for e in data["periods"]["365d"]["monthly_trend"]) >= 90


# ---------------------------------------------------------------------------
# Finding clusters in review.json
# ---------------------------------------------------------------------------


class TestClustersInReview:
    def test_clusters_written_under_health(self):
        data = build_review_data(load_orders(ORDERS_CSV))
        clusters = data["health"]["clusters"]
        results = {c["id"]: c["result"] for c in data["health"]["checks"]}
        # The data ends on 30 December, so December is a partial month and the month-over-month checks compare
        # November with October (revenue up): the Discount Dependency cluster has one flagged check, not two.
        assert [c["name"] for c in clusters] == ["Assortment & Merchandising Misfit"]
        for cluster in clusters:
            assert cluster["count"] == len(cluster["checks"]) >= 2
            assert all(results[cid] in ("watch", "fail") for cid in cluster["checks"])
            assert {"name", "count", "checks", "related_issues", "hypothesis", "approach"} == set(cluster)

    def test_no_active_cluster_gives_empty_list(self):
        data = build_review_data(_flat_orders(730))
        assert data["health"]["clusters"] == []

    def test_cluster_order_is_stable(self):
        from claude_ecom.checks import CheckResult
        from claude_ecom.report import _build_clusters

        checks = [
            CheckResult(cid, "product", "medium", "watch", cid)
            for cid in ("price_tier_distribution", "cross_sell_pair_lift", "lifecycle_stage_distribution")
        ]
        (cluster,) = _build_clusters(checks)
        assert cluster["checks"] == ["cross_sell_pair_lift", "lifecycle_stage_distribution", "price_tier_distribution"]


# ---------------------------------------------------------------------------
# Figures that assumed data that is not there
# ---------------------------------------------------------------------------


class TestNoAssumedData:
    def test_segment_without_orders_has_null_aov(self):
        tree = build_review_data(_flat_orders(401))["periods"]["30d"]["kpi_tree"]
        assert tree["new_customers"] == 0 and tree["new_customer_orders"] == 0
        assert tree["new_customer_aov"] is None  # was 0.0
        assert tree["returning_customer_orders"] == 30
        assert tree["returning_customer_aov"] == 100.0

    def test_one_row_per_order_cannot_show_baskets(self):
        checks = {c["id"]: c for c in build_review_data(load_orders(ORDERS_CSV))["health"]["checks"]}
        for cid in ("multi_item_order_rate", "cross_sell_pair_lift"):
            assert checks[cid]["result"] == "na"  # was fail at 0
            assert "one row per order" in checks[cid]["message"]

    def test_line_items_still_scored(self):
        checks = {c["id"]: c for c in build_review_data(load_orders(SHOPIFY_CSV))["health"]["checks"]}
        assert checks["multi_item_order_rate"]["result"] == "pass"
        assert checks["cross_sell_pair_lift"]["result"] != "na"

    def test_top_group_of_a_small_store_is_named(self):
        checks = {c["id"]: c for c in build_review_data(load_orders(SHOPIFY_CSV))["health"]["checks"]}
        assert checks["revenue_concentration_top10"]["message"] == (
            "Top 10% customer revenue share: 45.5% (the top 1 of 4 customers; of revenue with a customer id; "
            "5.2% has none)"
        )
        assert checks["top20_revenue_concentration"]["message"].endswith("(the top 1 of 4 products)")


# ---------------------------------------------------------------------------
# Calculation regressions: a figure is either correct, or null with a stated reason
# ---------------------------------------------------------------------------


def _checks_by_id(data):
    return {c["id"]: c for c in data["health"]["checks"]}


def _with_refunds(df, refunds):
    """Append refund documents (own order id, negative amount) as the loader marks them."""
    df = df.copy()
    df["is_adjustment"] = False
    extra = pd.DataFrame(
        [
            {"order_id": oid, "order_date": pd.Timestamp(day), "customer_id": cust, "amount": amt}
            for oid, day, cust, amt in refunds
        ]
    )
    extra["is_adjustment"] = True
    return pd.concat([df, extra], ignore_index=True)


class TestWindowCompleteness:
    """Item 1: a window is compared only when at most one day per hundred lies outside the data."""

    def test_365d_prior_window_missing_18_days_is_not_compared(self):
        """Regression: 712 flat days reported +5.2% yearly growth (the prior window held 347 of 365 days)."""
        df = _flat_orders(712, start="2024-01-01")
        block = build_review_data(df)["periods"]["365d"]
        assert block["comparison"]["available"] is False
        assert block["comparison"]["prior"]["days_covered"] == 347
        assert "347 of 365 days, and at most 3 may be missing" in block["comparison"]["reason"]
        assert "--data-start" in block["comparison"]["reason"]
        assert all(v is None for v in _change_fields(block).values())
        assert block["drivers"] is None

    def test_declared_start_turns_missing_days_into_zero_sales(self):
        """When the export does cover those days, --data-start makes them real days without orders."""
        df = _flat_orders(712, start="2024-01-01")
        data = build_review_data(df, data_start="2023-12-14")
        block = data["periods"]["365d"]
        assert block["comparison"]["available"] is True
        assert block["comparison"]["prior"]["days_covered"] == 365
        # 365 orders against 347: the 18 declared days are zero-sales days, so this growth is real.
        assert block["summary"]["revenue_change"] == pytest.approx(365 / 347 - 1, abs=1e-4)
        assert data["metadata"]["declared_data_start"] == "2023-12-14"
        assert data["metadata"]["data_start"] == "2023-12-14"
        assert data["metadata"]["first_order_date"] == "2024-01-01"
        assert "declared_data_range" in [w["type"] for w in data["data_quality"]]

    def test_declared_range_may_not_exclude_orders(self):
        from claude_ecom.periods import DataRangeError

        with pytest.raises(DataRangeError, match="after the first order date"):
            build_review_data(_flat_orders(60), data_start="2025-01-05")
        with pytest.raises(DataRangeError, match="before the last order date"):
            build_review_data(_flat_orders(60), data_end="2025-02-01")


class TestAdjustments:
    """Item 4: refund documents are part of revenue but are not orders or customers."""

    @staticmethod
    def _refund_case():
        df = pd.DataFrame(
            {
                "order_id": ["1001", "1002", "C1001"],
                "order_date": pd.to_datetime(["2025-01-05", "2025-01-06", "2025-01-08"]),
                "customer_id": ["a", "b", "a"],
                "amount": [100.0, 100.0, -100.0],
                "is_adjustment": [False, False, True],
            }
        )
        return df

    def test_refund_document_is_not_an_order(self):
        """Regression: 2 orders and a refund gave 3 orders, AOV 33.33 and a repeat rate of 50%."""
        from claude_ecom.metrics import compute_cohort_kpis, compute_revenue_kpis

        df = self._refund_case()
        rev = compute_revenue_kpis(df)
        assert rev["total_revenue"] == 100.0
        assert rev["total_adjustments"] == -100.0
        assert rev["total_orders"] == 2
        assert rev["aov"] == 100.0
        assert compute_cohort_kpis(df)["repeat_purchase_rate"] == 0.0
        data = build_review_data(df)
        meta = data["metadata"]
        assert (meta["total_revenue"], meta["total_orders"], meta["total_customers"]) == (100.0, 2, 2)
        assert (meta["total_adjustments"], meta["adjustment_count"]) == (-100.0, 1)
        assert "not orders" in meta["adjustment_definition"]
        checks = _checks_by_id(data)
        assert checks["repeat_purchase_rate"]["value"] == 0.0

    def test_missing_flag_means_no_adjustments(self):
        df = self._refund_case().drop(columns="is_adjustment")
        from claude_ecom.metrics import compute_revenue_kpis

        assert compute_revenue_kpis(df)["total_adjustments"] == 0.0

    def test_parts_add_up_to_revenue_and_shares_stay_in_range(self):
        df = _with_refunds(
            _flat_orders(120, n_customers=30),
            [
                ("R1", "2025-04-20", "C-1", -250.0),
                ("R2", "2025-04-25", None, -60.0),
                ("R3", "2025-02-10", "C-2", -40.0),
            ],
        )
        data = build_review_data(df)
        for period, block in data["periods"].items():
            s, t = block["summary"], block["kpi_tree"]
            parts = (
                t["new_customer_revenue"]
                + t["returning_customer_revenue"]
                + t["unknown_customer_revenue"]
                + t["adjustments"]
            )
            assert parts == pytest.approx(s["revenue"]), period
            assert s["adjustments"] == t["adjustments"]
            for key in ("new_customer_revenue_share", "returning_customer_revenue_share"):
                assert t[key] is None or 0.0 <= t[key] <= 1.0
            assert (
                s["orders"]
                == block["kpi_tree"]["new_customer_orders"]
                + t["returning_customer_orders"]
                + t["unknown_customer_orders"]
            )
        block = data["periods"]["30d"]
        assert block["summary"]["adjustments"] == -310.0
        assert block["summary"]["aov"] == 100.0  # before adjustments
        d = block["drivers"]
        assert d["adjustment_effect"] == pytest.approx(-310.0)
        assert d["volume_effect"] + (d["mix_effect"] or 0.0) + d["aov_effect"] + d["adjustment_effect"] == (
            pytest.approx(d["revenue_delta"])
        )

    def test_share_is_null_with_reason_when_refunds_exceed_sales(self):
        """Regression: case_rate.csv (one order of 100, a refund of -80) gave a new-customer share of 5.0."""
        from claude_ecom.review_engine import segment_revenue_shares

        summary = {
            "new_customer_revenue": 100.0,
            "returning_customer_revenue": 0.0,
            "unknown_customer_revenue": 0.0,
            "adjustments": -80.0,
        }
        # The base is order revenue before adjustments, so the share is 100%, not 100 / 20 = 5.0.
        shares, reason = segment_revenue_shares(summary)
        assert shares["new_customer_revenue"] == 1.0
        assert reason is None
        shares, reason = segment_revenue_shares({**summary, "new_customer_revenue": 0.0})
        assert shares["new_customer_revenue"] is None
        assert "zero or negative" in reason


class TestPerDayMonthOverMonth:
    """Item 3: months of different length are compared per day."""

    def test_flat_store_shows_no_change_between_february_and_march(self):
        df = _flat_orders(120, start="2025-01-01")  # Jan..Apr complete
        rev, aov, orders = _mom(df)
        assert rev.current_value == pytest.approx(0.0)  # totals: April 3,000 vs March 3,100 = -3.2%
        assert orders.current_value == pytest.approx(0.0)
        assert "average revenue per day, 2025-04 vs 2025-03" in rev.message
        assert "average orders per day" in orders.message

    def test_quiet_month_inside_the_data_is_compared(self):
        """A month the data covers is real however few days had orders: the missing days had zero sales."""
        jan = _flat_orders(31, start="2025-01-01")
        feb = _flat_orders(2, start="2025-02-01").assign(order_id=["F1", "F2"])
        feb["order_date"] = pd.to_datetime(["2025-02-01", "2025-02-28"])
        rev, _, _ = _mom(pd.concat([jan, feb], ignore_index=True))
        assert "partial" not in rev.message
        assert rev.current_value == pytest.approx((200 / 28) / 100 - 1)
        assert rev.result == "fail"


class TestSegmentChecks:
    """Item 5: one-time buyers are never Champions or Loyal; long-inactive customers are At Risk or Lost."""

    def test_two_orders_long_ago_are_lost(self):
        """Regression: rfm.csv (every customer last ordered 200+ days before the end) had a Lost share of 0%."""
        rows = []
        for i in range(40):  # typical interval 200 days; last order 305 days before the end of the data
            rows.append((f"A{i}", "2024-12-12"))
            rows.append((f"A{i}", "2025-06-30"))
        for i in range(33):
            rows.append((f"B{i}", "2026-04-01"))  # recent one-time buyers
        rows.append(("B0", "2026-05-01"))
        df = pd.DataFrame(
            {
                "order_id": [f"O{i}" for i in range(len(rows))],
                "order_date": pd.to_datetime([d for _, d in rows]),
                "customer_id": [c for c, _ in rows],
                "amount": 50.0,
            }
        )
        checks = _checks_by_id(build_review_data(df))
        lost = checks["lost_segment_share"]
        assert lost["value"] == pytest.approx(40 / 73, abs=1e-3)
        assert lost["result"] == "fail"
        assert "typical purchase interval" in lost["message"]
        assert checks["champions_loyal_share"]["value"] == 0.0

    def test_segment_checks_need_enough_repeat_customers(self):
        df = _flat_orders(60, n_customers=1000)  # nobody orders twice
        checks = _checks_by_id(build_review_data(df))
        for cid in ("champions_loyal_share", "at_risk_segment_share", "lost_segment_share"):
            assert checks[cid]["result"] == "na"
            assert "typical purchase interval" in checks[cid]["message"]


class TestHeaderOnlyData:
    """Item 9: no orders means no repeat-purchase figures, not 0%."""

    def test_repeat_checks_are_na_without_orders(self):
        empty = pd.DataFrame(
            {
                "order_id": pd.Series([], dtype=object),
                "order_date": pd.to_datetime(pd.Series([], dtype=object)),
                "customer_id": pd.Series([], dtype=object),
                "amount": pd.Series([], dtype=float),
            }
        )
        checks = _checks_by_id(build_review_data(empty))
        assert checks["repeat_purchase_rate"]["result"] == "na"
        assert checks["repeat_purchase_rate"]["value"] is None
        assert checks["repeat_customer_revenue_share"]["result"] == "na"
        assert checks["repeat_customer_revenue_share"]["value"] is None


class TestAsOf:
    """Item 11: data after --as-of is ignored everywhere."""

    def test_rows_after_as_of_are_dropped(self):
        df = _flat_orders(500)  # 2025-01-01 .. 2026-05-15
        data = build_review_data(df, ref_date="2026-03-31")
        meta = data["metadata"]
        assert meta["total_revenue"] == 45500.0  # 455 days up to the as-of date
        assert meta["total_orders"] == 455
        assert (meta["data_end"], meta["last_order_date"], meta["as_of"]) == ("2026-03-31",) * 3
        assert data["periods"]["30d"]["window"]["end"] == "2026-03-31"
        assert data["periods"]["30d"]["summary"]["revenue"] == 3000.0
        assert "as_of" in [w["type"] for w in data["data_quality"]]
        # The monthly trend and the month-over-month checks stop at the as-of month as well.
        months = [m["month"] for m in data["periods"]["365d"]["monthly_trend"]]
        assert months[-1] == "2026-03"
        assert "2026-03 vs 2026-02" in _checks_by_id(data)["monthly_revenue_trend"]["message"]
