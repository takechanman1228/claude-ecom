"""Tests for `ecom query`: focused, range-based answers with honest comparisons."""

from __future__ import annotations

import json
import os
from datetime import date

import numpy as np
import pandas as pd
import pytest
from click.testing import CliRunner

from claude_ecom.cli import cli
from claude_ecom.periods import PeriodRange
from claude_ecom.query import (
    DEFAULT_METRICS,
    METRICS,
    QueryError,
    comparison_range,
    resolve_period,
    run_query,
)
from claude_ecom.review_engine import compute_period_summary

FIXTURES = os.path.join(os.path.dirname(__file__), "fixtures")
SAMPLE_CSV = os.path.join(FIXTURES, "sample_orders.csv")


# ---------------------------------------------------------------------------
# Data builders
# ---------------------------------------------------------------------------


def flat_orders(days: int, start: str = "2025-01-01", amount: float = 100.0) -> pd.DataFrame:
    """One order per day at a constant amount, cycling through 50 customers."""
    dates = pd.date_range(start, periods=days)
    return pd.DataFrame(
        {
            "order_id": [f"O{i}" for i in range(days)],
            "order_date": dates,
            "customer_id": [f"c{i % 50}" for i in range(days)],
            "amount": amount,
        }
    )


def ninety_day_orders() -> pd.DataFrame:
    """2025-10-15 .. 2026-01-12 (90 days): 2 orders/day, 50 each in Nov, 100 each otherwise."""
    rows = []
    for i, d in enumerate(pd.date_range("2025-10-15", "2026-01-12")):
        amount = 50.0 if d.month == 11 else 100.0
        for j in range(2):
            rows.append(
                {"order_id": f"O{i}-{j}", "order_date": d, "customer_id": f"c{(i * 2 + j) % 40}", "amount": amount}
            )
    return pd.DataFrame(rows)


def line_item_orders() -> pd.DataFrame:
    """4 orders, 9 line items, in March 2026. Order-level revenue 100/200/300/400."""
    rows = [
        # order, date, customer, sku, product, category, qty, amount, discount
        ("A1", "2026-03-02", "ann", "S1", "Shirt", "Apparel", 1, 60.0, 0.0),
        ("A1", "2026-03-02", "ann", "S2", "Socks", "Apparel", 2, 40.0, 10.0),
        ("A2", "2026-03-05", "bob", "S1", "Shirt", "Apparel", 2, 120.0, 0.0),
        ("A2", "2026-03-05", "bob", "M1", "Mug", "Home", 1, 80.0, 20.0),
        ("A3", "2026-03-10", "ann", "M1", "Mug", "Home", 3, 240.0, 0.0),
        ("A3", "2026-03-10", "ann", "S2", "Socks", "Apparel", 3, 60.0, 0.0),
        ("A4", "2026-03-20", "cat", "S1", "Shirt", "Apparel", 4, 240.0, 0.0),
        ("A4", "2026-03-20", "cat", "M1", "Mug", "Home", 1, 80.0, 0.0),
        ("A4", "2026-03-20", "cat", "L1", "Lamp", "Home", 1, 80.0, 20.0),
    ]
    df = pd.DataFrame(
        rows,
        columns=[
            "order_id",
            "order_date",
            "customer_id",
            "sku",
            "product_name",
            "category",
            "quantity",
            "amount",
            "discount",
        ],
    )
    df["order_date"] = pd.to_datetime(df["order_date"])
    # February history so "ann" is returning in March and a prior month exists.
    history = pd.DataFrame(
        {
            "order_id": [f"H{i}" for i in range(28)],
            "order_date": pd.date_range("2026-02-01", periods=28),
            "customer_id": ["ann"] + [f"old{i}" for i in range(27)],
            "sku": "S1",
            "product_name": "Shirt",
            "category": "Apparel",
            "quantity": 1,
            "amount": 10.0,
            "discount": 0.0,
        }
    )
    return pd.concat([history, df], ignore_index=True)


def run_cli(args: list[str]):
    result = CliRunner().invoke(cli, ["query", *args])
    return result


# ---------------------------------------------------------------------------
# Period resolution
# ---------------------------------------------------------------------------


class TestResolvePeriod:
    D0, D1 = date(2024, 1, 1), date(2026, 3, 14)

    def resolve(self, period, as_of=None, **kw):
        return resolve_period(period, kw.get("start"), kw.get("end"), as_of or self.D1, self.D0, self.D1)

    def test_last_month_is_previous_month_when_current_is_partial(self):
        r = self.resolve("last-month")
        assert (r.range.start, r.range.end) == (date(2026, 2, 1), date(2026, 2, 28))
        assert r.range.label == "February 2026"

    def test_last_month_is_as_of_month_when_it_is_complete(self):
        r = self.resolve("last-month", as_of=date(2026, 2, 28))
        assert (r.range.start, r.range.end) == (date(2026, 2, 1), date(2026, 2, 28))

    def test_this_month_is_month_to_date(self):
        r = self.resolve("this-month")
        assert (r.range.start, r.range.end) == (date(2026, 3, 1), date(2026, 3, 14))
        assert r.kind == "month_to_date"
        prior = comparison_range(r, "prior")
        assert (prior.start, prior.end) == (date(2026, 2, 1), date(2026, 2, 14))

    def test_last_quarter_and_year(self):
        q = self.resolve("last-quarter")
        assert (q.range.start, q.range.end) == (date(2025, 10, 1), date(2025, 12, 31))
        y = self.resolve("last-year")
        assert (y.range.start, y.range.end) == (date(2025, 1, 1), date(2025, 12, 31))
        assert self.resolve("last-year", as_of=date(2025, 12, 31)).range.start == date(2025, 1, 1)

    def test_this_year_compares_with_same_dates_last_year(self):
        r = self.resolve("this-year")
        assert (r.range.start, r.range.end) == (date(2026, 1, 1), date(2026, 3, 14))
        prior = comparison_range(r, "prior")
        assert (prior.start, prior.end) == (date(2025, 1, 1), date(2025, 3, 14))

    @pytest.mark.parametrize(
        "text,start,end",
        [
            ("2025-02", date(2025, 2, 1), date(2025, 2, 28)),
            ("2024-02", date(2024, 2, 1), date(2024, 2, 29)),
            ("2025-Q3", date(2025, 7, 1), date(2025, 9, 30)),
            ("2025-q1", date(2025, 1, 1), date(2025, 3, 31)),
            ("2025", date(2025, 1, 1), date(2025, 12, 31)),
            ("30d", date(2026, 2, 13), date(2026, 3, 14)),
            ("7d", date(2026, 3, 8), date(2026, 3, 14)),
            ("all", date(2024, 1, 1), date(2026, 3, 14)),
            (None, date(2024, 1, 1), date(2026, 3, 14)),
        ],
    )
    def test_period_forms(self, text, start, end):
        r = self.resolve(text)
        assert (r.range.start, r.range.end) == (start, end)

    def test_calendar_priors(self):
        assert comparison_range(self.resolve("2025-03"), "prior").start == date(2025, 2, 1)
        assert comparison_range(self.resolve("2025-03"), "prior").end == date(2025, 2, 28)
        q = comparison_range(self.resolve("2025-Q1"), "prior")
        assert (q.start, q.end) == (date(2024, 10, 1), date(2024, 12, 31))
        y = comparison_range(self.resolve("2025"), "prior")
        assert (y.start, y.end) == (date(2024, 1, 1), date(2024, 12, 31))

    def test_yoy_keeps_whole_calendar_month(self):
        # Feb 2025 (28 days) vs the whole of Feb 2024 (29 days), not Feb 1-28.
        yoy = comparison_range(self.resolve("2025-02"), "yoy")
        assert (yoy.start, yoy.end) == (date(2024, 2, 1), date(2024, 2, 29))

    def test_trailing_and_custom_priors_have_equal_length(self):
        t = comparison_range(self.resolve("30d"), "prior")
        assert (t.start, t.end) == (date(2026, 1, 14), date(2026, 2, 12))
        c = comparison_range(self.resolve(None, start="2026-01-01", end="2026-01-10"), "prior")
        assert (c.start, c.end) == (date(2025, 12, 22), date(2025, 12, 31))

    def test_all_and_none_have_no_comparison(self):
        assert comparison_range(self.resolve("all"), "prior") is None
        assert comparison_range(self.resolve("30d"), "none") is None

    @pytest.mark.parametrize("bad", ["yesterday", "2025-13", "0d", "2025-Q5", "last-week"])
    def test_bad_period_raises(self, bad):
        with pytest.raises(QueryError):
            self.resolve(bad)

    def test_start_after_end_raises(self):
        with pytest.raises(QueryError):
            self.resolve(None, start="2026-02-01", end="2026-01-01")


# ---------------------------------------------------------------------------
# Calendar month from a short export — the case that used to need 400 days
# ---------------------------------------------------------------------------


class TestLastMonthOnShortData:
    def test_last_month_revenue_from_90_days(self):
        out = run_query(ninety_day_orders(), period="last-month")
        # Data ends 2026-01-12, so the last complete month is December 2025: 31 days x 2 x 100.
        assert out["range"]["label"] == "December 2025"
        assert (out["range"]["start"], out["range"]["end"]) == ("2025-12-01", "2025-12-31")
        assert out["range"]["complete"] is True
        assert out["metrics"]["revenue"] == 6200.0
        assert out["metrics"]["orders"] == 62
        assert out["metrics"]["aov"] == 100.0

    def test_prior_month_comparison_available(self):
        out = run_query(ninety_day_orders(), period="last-month")
        cmp = out["comparison"]
        assert cmp["available"] is True
        assert cmp["range"]["label"] == "November 2025"
        assert cmp["metrics"]["revenue"] == 3000.0  # 30 days x 2 x 50
        assert cmp["change"]["revenue"] == pytest.approx(6200 / 3000 - 1, abs=1e-4)
        assert cmp["change"]["aov"] == 1.0

    def test_partial_first_month_is_not_compared(self):
        # November vs October: October only has 17 of 31 days in the data.
        out = run_query(ninety_day_orders(), period="2025-11")
        assert out["metrics"]["revenue"] == 3000.0
        cmp = out["comparison"]
        assert cmp["available"] is False
        assert cmp["metrics"] is None
        assert cmp["change"]["revenue"] is None
        assert "17 of its 31 days" in cmp["reason"]

    def test_this_month_is_flagged_partial_and_compared_like_for_like(self):
        out = run_query(ninety_day_orders(), period="this-month")
        assert (out["range"]["start"], out["range"]["end"]) == ("2026-01-01", "2026-01-12")
        assert out["range"]["to_date"] is True
        assert any(w["type"] == "partial_period" for w in out["warnings"])
        cmp = out["comparison"]
        assert (cmp["range"]["start"], cmp["range"]["end"]) == ("2025-12-01", "2025-12-12")
        assert cmp["change"]["revenue"] == 0.0

    def test_explicit_month_in_progress_is_not_compared_with_a_full_month(self):
        out = run_query(ninety_day_orders(), period="2026-01")
        assert out["range"]["days_covered"] == 12
        assert out["range"]["complete"] is False
        assert out["metrics"]["revenue"] == 2400.0
        assert any(w["type"] == "partial_range" and "19 day(s) after" in w["message"] for w in out["warnings"])
        assert out["comparison"]["available"] is False
        assert out["comparison"]["change"]["revenue"] is None


# ---------------------------------------------------------------------------
# Comparison guard
# ---------------------------------------------------------------------------


class TestComparisonGuard:
    def test_401_flat_days_has_no_prior_365d_change(self):
        out = run_query(flat_orders(401), period="365d", compare="prior")
        assert out["metrics"]["revenue"] == 36500.0
        cmp = out["comparison"]
        assert cmp["available"] is False
        assert cmp["range"]["days_covered"] == 36
        assert cmp["metrics"] is None
        assert all(v is None for v in cmp["change"].values())
        assert "36 of its 365 days" in cmp["reason"]

    def test_730_flat_days_has_zero_change(self):
        out = run_query(flat_orders(730), period="365d", compare="prior")
        cmp = out["comparison"]
        assert cmp["available"] is True
        assert cmp["metrics"]["revenue"] == 36500.0
        assert cmp["change"]["revenue"] == 0.0
        assert cmp["change"]["orders"] == 0.0

    def test_yoy_with_full_prior_year(self):
        out = run_query(flat_orders(800, start="2024-01-01"), period="2025-06", compare="yoy")
        cmp = out["comparison"]
        assert cmp["type"] == "yoy"
        assert cmp["available"] is True
        assert (cmp["range"]["start"], cmp["range"]["end"]) == ("2024-06-01", "2024-06-30")
        assert cmp["change"]["revenue"] == 0.0

    def test_yoy_without_prior_year(self):
        # Data starts 2025-01-20, so January 2025 has only 12 of its 31 days.
        out = run_query(flat_orders(401, start="2025-01-20"), period="2026-01", compare="yoy")
        cmp = out["comparison"]
        assert cmp["available"] is False
        assert cmp["change"]["revenue"] is None
        assert "12 of its 31 days" in cmp["reason"]

    def test_yoy_available_when_prior_year_month_is_covered(self):
        out = run_query(flat_orders(401), period="2026-01", compare="yoy")
        assert out["comparison"]["available"] is True
        assert out["comparison"]["change"]["revenue"] == 0.0

    def test_compare_none(self):
        out = run_query(flat_orders(401), period="30d", compare="none")
        assert out["comparison"] == {"type": "none", "available": False, "reason": "No comparison requested."}

    def test_all_has_nothing_to_compare(self):
        out = run_query(flat_orders(100))
        assert out["range"]["label"] == "All data"
        assert out["comparison"]["available"] is False
        assert out["comparison"]["range"] is None

    def test_change_from_zero_base_is_null(self):
        df = flat_orders(60)
        df = df[(df["order_date"] < "2025-01-10") | (df["order_date"] >= "2025-02-01")]
        # 2025-02-01..2025-03-01 vs 2025-01-02..2025-01-31 has data; isolate a zero-revenue prior window instead.
        out = run_query(df, start="2025-02-01", end="2025-02-10", compare="prior")
        cmp = out["comparison"]
        assert cmp["available"] is True
        assert cmp["metrics"]["revenue"] == 0.0
        assert cmp["change"]["revenue"] is None
        assert cmp["change"]["orders"] is None

    def test_bad_compare_value(self):
        with pytest.raises(QueryError):
            run_query(flat_orders(60), compare="wow")


# ---------------------------------------------------------------------------
# Ranges and coverage
# ---------------------------------------------------------------------------


class TestRanges:
    def test_explicit_range(self):
        out = run_query(flat_orders(120), start="2025-02-01", end="2025-02-28")
        assert out["range"]["days"] == 28
        assert out["range"]["complete"] is True
        assert out["metrics"]["revenue"] == 2800.0
        assert out["comparison"]["available"] is True
        assert (out["comparison"]["range"]["start"], out["comparison"]["range"]["end"]) == ("2025-01-04", "2025-01-31")

    def test_range_running_past_data_end(self):
        out = run_query(flat_orders(120), start="2025-04-01", end="2025-05-31")  # data ends 2025-04-30
        assert out["range"]["days"] == 61
        assert out["range"]["days_covered"] == 30
        assert out["range"]["complete"] is False
        assert out["range"]["coverage"] == pytest.approx(30 / 61, abs=1e-4)
        assert out["metrics"]["revenue"] == 3000.0
        warning = next(w for w in out["warnings"] if w["type"] == "partial_range")
        assert "31 day(s) after the end of the data 2025-04-30" in warning["message"]
        assert out["comparison"]["available"] is False

    def test_range_starting_before_data(self):
        out = run_query(flat_orders(120), start="2024-12-01", end="2025-01-31")
        warning = next(w for w in out["warnings"] if w["type"] == "partial_range")
        assert "31 day(s) before the start of the data 2025-01-01" in warning["message"]

    def test_range_entirely_outside_data_is_unknown_not_zero(self):
        out = run_query(flat_orders(120), period="2026-01")
        assert out["range"]["days_covered"] == 0
        assert all(v is None for v in out["metrics"].values())
        assert any(w["type"] == "range_outside_data" for w in out["warnings"])
        assert out["comparison"]["available"] is False

    def test_as_of_moves_relative_periods(self):
        out = run_query(flat_orders(120), period="last-month", as_of="2025-03-10")
        assert out["range"]["label"] == "February 2025"
        assert out["data"]["as_of"] == "2025-03-10"

    def test_only_start_runs_to_data_end(self):
        out = run_query(flat_orders(120), start="2025-04-01")
        assert out["range"]["end"] == "2025-04-30"

    def test_timezone_aware_dates(self):
        df = flat_orders(120)
        df["order_date"] = df["order_date"].dt.tz_localize("UTC")
        out = run_query(df, period="2025-02")
        assert out["metrics"]["revenue"] == 2800.0


# ---------------------------------------------------------------------------
# Metrics
# ---------------------------------------------------------------------------


class TestMetrics:
    def test_default_metrics(self):
        out = run_query(flat_orders(120), period="30d")
        assert list(out["metrics"]) == DEFAULT_METRICS
        # The comparison is available, so its drivers are defined too.
        assert set(out["definitions"]) == set(DEFAULT_METRICS) | {"comparison.drivers"}

    def test_core_metrics_match_review_engine(self):
        orders = pd.read_csv(SAMPLE_CSV, parse_dates=["order_date"])
        rng = PeriodRange("x", date(2025, 9, 1), date(2025, 11, 30))
        core = compute_period_summary(orders, rng)
        out = run_query(orders, start="2025-09-01", end="2025-11-30", metrics="all")
        m = out["metrics"]
        assert m["revenue"] == pytest.approx(core["revenue"], abs=0.01)
        assert m["orders"] == core["orders"]
        assert m["customers"] == core["customers"]
        assert m["new_customers"] == core["new_customers"]
        assert m["returning_customers"] == core["returning_customers"]
        assert m["new_customer_revenue"] == pytest.approx(core["new_customer_revenue"], abs=0.01)
        assert m["discount_rate"] == pytest.approx(core["avg_discount_rate"], abs=1e-4)
        assert set(m) == set(METRICS)

    def test_line_item_data_is_order_level(self):
        out = run_query(line_item_orders(), period="2026-03", metrics="all")
        m = out["metrics"]
        assert out["data"]["grain"] == "line_item"
        assert m["revenue"] == 1000.0
        assert m["orders"] == 4  # 9 rows, 4 orders
        assert m["aov"] == 250.0
        assert m["customers"] == 3
        assert m["units"] == 18.0
        assert m["items_per_order"] == 4.5
        assert m["revenue_per_customer"] == pytest.approx(333.33)
        # ann ordered twice in March (A1, A3): one repeat customer of three.
        assert m["repeat_customers"] == 1
        assert m["repeat_rate"] == pytest.approx(1 / 3, abs=1e-4)
        # ann first ordered in February -> returning; bob and cat are new.
        assert m["new_customers"] == 2
        assert m["returning_customers"] == 1
        assert m["returning_customer_revenue"] == 400.0
        assert m["new_customer_revenue"] == 600.0
        assert m["new_customer_aov"] == 300.0
        assert m["new_customer_revenue_share"] == 0.6
        # Discount rate from summed totals: 50 / (1000 + 50).
        assert m["discounts"] == 50.0
        assert m["discount_rate"] == pytest.approx(50 / 1050, abs=1e-4)

    def test_unknown_metric(self):
        with pytest.raises(QueryError) as err:
            run_query(flat_orders(60), metrics="revenue,profit")
        assert "profit" in str(err.value)
        assert "revenue" in err.value.details["valid"]

    def test_missing_optional_columns_give_null_and_warning(self):
        out = run_query(flat_orders(120), period="30d", metrics="revenue,units,items_per_order,discount_rate")
        assert out["metrics"]["revenue"] == 3000.0
        assert out["metrics"]["units"] is None
        assert out["metrics"]["items_per_order"] is None
        assert out["metrics"]["discount_rate"] is None
        unavailable = {w["metric"] for w in out["warnings"] if w["type"] == "metric_unavailable"}
        assert unavailable == {"units", "items_per_order", "discount_rate"}

    def test_short_history_warning_for_new_vs_returning(self):
        out = run_query(flat_orders(120), period="30d")
        assert any(w["type"] == "short_customer_history" for w in out["warnings"])
        out = run_query(flat_orders(120), period="30d", metrics="revenue,orders")
        assert not any(w["type"] == "short_customer_history" for w in out["warnings"])

    def test_loader_attrs_are_reported(self):
        df = flat_orders(60)
        df.attrs.update(
            {
                "currency": "JPY",
                "revenue_basis": "net_sales",
                "revenue_definition": "Net sales after discounts, before tax and shipping",
                "grain": "order",
                "load_warnings": [{"type": "mixed_currency", "message": "two currencies"}],
            }
        )
        out = run_query(df, period="30d")
        assert out["data"]["currency"] == "JPY"
        assert out["data"]["revenue_basis"] == "net_sales"
        assert out["data"]["revenue_definition"].startswith("Net sales")
        assert {"type": "mixed_currency", "message": "two currencies"} in out["warnings"]

    def test_fallbacks_without_loader_attrs(self):
        out = run_query(flat_orders(60), period="30d")
        assert out["data"]["currency"] is None
        assert out["data"]["revenue_basis"] == "unknown"
        assert "as supplied" in out["data"]["revenue_definition"]
        assert out["data"]["grain"] == "order"

    def test_rows_without_dates_are_ignored_with_warning(self):
        df = flat_orders(60)
        df.loc[3, "order_date"] = pd.NaT
        out = run_query(df, metrics="revenue")
        assert out["metrics"]["revenue"] == 5900.0
        assert any(w["type"] == "invalid_dates" for w in out["warnings"])


# ---------------------------------------------------------------------------
# Breakdowns
# ---------------------------------------------------------------------------


class TestBreakdowns:
    def test_by_day_fills_empty_days(self):
        df = flat_orders(60)
        df = df[df["order_date"] != "2025-02-10"]
        out = run_query(df, start="2025-02-08", end="2025-02-12", by="day", metrics="revenue,orders")
        rows = out["breakdown"]["rows"]
        assert [r["key"] for r in rows] == ["2025-02-08", "2025-02-09", "2025-02-10", "2025-02-11", "2025-02-12"]
        assert [r["revenue"] for r in rows] == [100.0, 100.0, 0.0, 100.0, 100.0]
        assert sum(r["revenue"] for r in rows) == out["metrics"]["revenue"]

    def test_by_week_flags_partial_weeks(self):
        out = run_query(flat_orders(60), start="2025-01-01", end="2025-01-19", by="week", metrics="revenue")
        rows = out["breakdown"]["rows"]
        # 2025-01-01 is a Wednesday: first week is Mon 2024-12-30, clipped to 5 days.
        assert rows[0]["key"] == "2024-12-30"
        assert (rows[0]["start"], rows[0]["days"], rows[0]["partial"]) == ("2025-01-01", 5, True)
        assert (rows[1]["key"], rows[1]["days"], rows[1]["partial"]) == ("2025-01-06", 7, False)
        assert sum(r["revenue"] for r in rows) == 1900.0

    def test_by_month(self):
        out = run_query(ninety_day_orders(), by="month")
        rows = out["breakdown"]["rows"]
        assert [r["key"] for r in rows] == ["2025-10", "2025-11", "2025-12", "2026-01"]
        assert [r["revenue"] for r in rows] == [3400.0, 3000.0, 6200.0, 2400.0]
        assert [r["partial"] for r in rows] == [True, False, False, True]
        assert rows[0]["days"] == 17
        # New customers per bucket add up to all customers over the whole dataset.
        assert sum(r["new_customers"] for r in rows) == 40

    def test_by_product_category_and_column(self):
        df = line_item_orders()
        out = run_query(df, period="2026-03", by="product", compare="none")
        rows = {r["key"]: r for r in out["breakdown"]["rows"]}
        assert out["breakdown"]["column"] == "product_name"
        assert rows["Shirt"]["revenue"] == 420.0
        assert rows["Shirt"]["orders"] == 3
        assert rows["Mug"]["revenue"] == 400.0
        assert rows["Shirt"]["revenue_share"] == 0.42
        assert list(rows)[0] == "Shirt"  # sorted by revenue
        # A product row's "aov" is revenue per order containing it, and the output says so.
        assert rows["Shirt"]["aov"] == 140.0
        assert "not the value of the whole order" in out["definitions"]["breakdown.aov"]

        out = run_query(df, period="2026-03", by="category", compare="none")
        rows = {r["key"]: r for r in out["breakdown"]["rows"]}
        assert rows["Apparel"]["revenue"] == 520.0
        assert rows["Home"]["revenue"] == 480.0
        # Orders spanning both categories are counted in each.
        assert rows["Apparel"]["orders"] == 4
        assert rows["Home"]["orders"] == 3

        out = run_query(df, period="2026-03", by="sku", compare="none")
        assert {r["key"] for r in out["breakdown"]["rows"]} == {"S1", "S2", "M1", "L1"}

    def test_by_customer_type_matches_totals(self):
        out = run_query(line_item_orders(), period="2026-03", by="customer_type", metrics="all")
        rows = {r["key"]: r for r in out["breakdown"]["rows"]}
        m = out["metrics"]
        assert rows["new"]["revenue"] == m["new_customer_revenue"]
        assert rows["returning"]["revenue"] == m["returning_customer_revenue"]
        assert rows["new"]["customers"] == m["new_customers"]
        assert rows["returning"]["customers"] == m["returning_customers"]
        assert rows["new"]["aov"] == m["new_customer_aov"]
        assert "customer_type" in out["definitions"]

    def test_customer_type_matches_engine_on_fixture(self):
        orders = pd.read_csv(SAMPLE_CSV, parse_dates=["order_date"])
        out = run_query(orders, period="90d", by="customer_type", metrics="all")
        rows = {r["key"]: r for r in out["breakdown"]["rows"]}
        m = out["metrics"]
        assert rows["new"]["revenue"] == pytest.approx(m["new_customer_revenue"], abs=0.01)
        assert rows["returning"]["revenue"] == pytest.approx(m["returning_customer_revenue"], abs=0.01)
        assert rows["new"]["customers"] == m["new_customers"]
        assert rows["returning"]["customers"] == m["returning_customers"]

    def test_group_rows_carry_prior_revenue_when_comparison_available(self):
        # March 1-20 (data ends on the 20th) vs the 20 days before it (Feb 9-28: 20 shirts at 10).
        out = run_query(line_item_orders(), start="2026-03-01", end="2026-03-20", by="product")
        assert out["comparison"]["available"] is True
        shirt = next(r for r in out["breakdown"]["rows"] if r["key"] == "Shirt")
        assert shirt["prior_revenue"] == 200.0
        assert shirt["revenue_delta"] == 220.0
        assert shirt["revenue_change"] == 1.1
        mug = next(r for r in out["breakdown"]["rows"] if r["key"] == "Mug")
        assert mug["prior_revenue"] == 0.0
        assert mug["revenue_change"] is None

    def test_sort_by_delta(self):
        out = run_query(line_item_orders(), start="2026-03-01", end="2026-03-20", by="product", sort="delta")
        assert out["breakdown"]["sorted_by"] == "revenue_delta"
        deltas = [abs(r["revenue_delta"]) for r in out["breakdown"]["rows"]]
        assert deltas == sorted(deltas, reverse=True)
        assert out["breakdown"]["rows"][0]["key"] == "Mug"

    def test_group_rows_have_no_prior_when_comparison_unavailable(self):
        # Whole of March requested, data ends on the 20th: no comparison, so no per-row change either.
        out = run_query(line_item_orders(), period="2026-03", by="product")
        assert out["comparison"]["available"] is False
        assert all("prior_revenue" not in r and "revenue_change" not in r for r in out["breakdown"]["rows"])

    def test_sort_by_delta_falls_back_without_comparison(self):
        out = run_query(line_item_orders(), period="2026-03", by="product", sort="delta", compare="none")
        assert out["breakdown"]["sorted_by"] == "revenue"
        assert any(w["type"] == "sort_fallback" for w in out["warnings"])

    def test_top_truncation_reports_remainder(self):
        out = run_query(line_item_orders(), period="2026-03", by="product", top=2, compare="none")
        b = out["breakdown"]
        assert [r["key"] for r in b["rows"]] == ["Shirt", "Mug"]
        assert b["truncated"] == {
            "total_groups": 4,
            "shown": 2,
            "omitted_groups": 2,
            "omitted_revenue": 180.0,
            "omitted_revenue_share": 0.18,
        }
        full = run_query(line_item_orders(), period="2026-03", by="product", top=0, compare="none")
        assert len(full["breakdown"]["rows"]) == 4
        assert "truncated" not in full["breakdown"]

    def test_unknown_dimension_and_missing_product_column(self):
        with pytest.raises(QueryError) as err:
            run_query(flat_orders(60), by="planet")
        assert "day" in str(err.value)
        with pytest.raises(QueryError):
            run_query(flat_orders(60), by="product")
        with pytest.raises(QueryError):
            run_query(flat_orders(60), by="category")

    def test_metrics_not_broken_down_are_listed(self):
        out = run_query(line_item_orders(), period="2026-03", by="product", metrics="revenue,repeat_rate")
        assert out["breakdown"]["not_broken_down"] == ["repeat_rate"]
        assert out["breakdown"]["metrics"] == ["revenue", "orders"]


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------


class TestCli:
    def test_stdout_is_one_json_document(self):
        result = run_cli([SAMPLE_CSV, "--period", "last-month"])
        assert result.exit_code == 0, result.output
        out = json.loads(result.stdout)  # nothing but JSON on stdout
        assert result.stdout.strip().count("\n") == 0
        assert out["range"]["label"] == "November 2025"
        assert set(out) >= {"range", "data", "metrics", "comparison", "definitions", "warnings"}

    def test_pretty_output_is_valid_json(self):
        result = run_cli([SAMPLE_CSV, "--period", "30d", "--pretty"])
        assert result.exit_code == 0
        assert "\n" in result.stdout.strip()
        assert json.loads(result.stdout)["range"]["days"] == 30

    def test_cli_matches_run_query(self):
        result = run_cli([SAMPLE_CSV, "--period", "90d", "--by", "product", "--top", "5", "--metrics", "revenue,units"])
        assert result.exit_code == 0, result.output
        from claude_ecom.loader import load_orders

        expected = run_query(load_orders(SAMPLE_CSV), period="90d", by="product", top=5, metrics="revenue,units")
        assert json.loads(result.stdout) == expected

    def test_every_named_breakdown_runs(self):
        for by in ("day", "week", "month", "product", "category", "customer_type", "channel"):
            result = run_cli([SAMPLE_CSV, "--period", "90d", "--by", by])
            assert result.exit_code == 0, (by, result.output)
            out = json.loads(result.stdout)
            assert out["breakdown"]["by"] == by
            assert out["breakdown"]["rows"]

    def test_no_nan_or_infinity_in_output(self, tmp_path):
        df = flat_orders(30)
        df.loc[0, "amount"] = np.nan
        path = tmp_path / "orders.csv"
        df.to_csv(path, index=False)
        result = run_cli([str(path), "--metrics", "all", "--by", "day"])
        assert result.exit_code == 0, result.output
        assert "NaN" not in result.stdout and "Infinity" not in result.stdout
        json.loads(result.stdout, parse_constant=lambda c: pytest.fail(f"non-finite constant {c}"))

    def test_unknown_metric_is_json_error(self):
        result = run_cli([SAMPLE_CSV, "--metrics", "revenue,profit"])
        assert result.exit_code == 2
        err = json.loads(result.stdout)["error"]
        assert err["type"] == "unknown_metric"
        assert "profit" in err["message"]
        assert "aov" in err["valid"]
        assert "profit" in result.stderr

    def test_bad_period_is_json_error(self):
        result = run_cli([SAMPLE_CSV, "--period", "fortnight"])
        assert result.exit_code == 2
        assert "last-month" in json.loads(result.stdout)["error"]["message"]

    def test_missing_file_is_json_error(self, tmp_path):
        result = run_cli([str(tmp_path / "nope.csv")])
        assert result.exit_code == 2
        assert json.loads(result.stdout)["error"]["type"] == "file_not_found"

    def test_missing_required_columns_is_json_error(self, tmp_path):
        path = tmp_path / "bad.csv"
        pd.DataFrame({"foo": [1, 2], "bar": ["a", "b"]}).to_csv(path, index=False)
        result = run_cli([str(path)])
        assert result.exit_code == 2
        assert "error" in json.loads(result.stdout)

    def test_flat_401_via_cli(self, tmp_path):
        path = tmp_path / "flat.csv"
        flat_orders(401).to_csv(path, index=False)
        result = run_cli([str(path), "--period", "365d", "--compare", "prior"])
        assert result.exit_code == 0, result.output
        out = json.loads(result.stdout)
        assert out["comparison"]["available"] is False
        assert out["comparison"]["change"]["revenue"] is None

    def test_help_lists_metrics_and_periods(self):
        result = run_cli(["--help"])
        assert result.exit_code == 0
        for name in METRICS:
            assert name in result.output
        for form in ("last-month", "YYYY-Qn", "<N>d", "yoy", "customer_type"):
            assert form in result.output

    def test_review_progress_goes_to_stderr(self, tmp_path):
        result = CliRunner().invoke(cli, ["review", SAMPLE_CSV, "--output", str(tmp_path)])
        assert result.exit_code == 0, result.output
        assert result.stdout == ""
        assert "Done. Output:" in result.stderr


# ---------------------------------------------------------------------------
# Orders without a customer id
# ---------------------------------------------------------------------------

SHOPIFY_CSV = os.path.join(FIXTURES, "shopify_orders_export.csv")


def orders_with_guests() -> pd.DataFrame:
    """March 2026: ann (returning), bob (new) and two guest orders without a customer id."""
    df = pd.DataFrame(
        {
            "order_id": ["H1", "A1", "A2", "G1", "G1", "G2"],
            "order_date": pd.to_datetime(
                ["2026-02-10", "2026-03-02", "2026-03-05", "2026-03-06", "2026-03-06", "2026-03-20"]
            ),
            "customer_id": ["ann", "ann", "bob", None, None, None],
            "amount": [10.0, 100.0, 200.0, 30.0, 20.0, 50.0],
        }
    )
    return df


class TestUnknownCustomers:
    def test_unknown_revenue_closes_the_split(self):
        out = run_query(orders_with_guests(), period="2026-03", metrics="all", compare="none")
        m = out["metrics"]
        assert m["revenue"] == 400.0
        assert m["orders"] == 4
        assert m["customers"] == 2
        assert m["new_customer_revenue"] == 200.0
        assert m["returning_customer_revenue"] == 100.0  # guests are not returning customers
        assert m["unknown_customer_revenue"] == 100.0
        assert m["unknown_customer_orders"] == 2
        split = m["new_customer_revenue"] + m["returning_customer_revenue"] + m["unknown_customer_revenue"]
        assert split == m["revenue"]
        assert m["revenue_per_customer"] == 150.0  # 300 attributable / 2 customers
        assert "unknown_customer_revenue" in out["definitions"]

    def test_warning_when_split_does_not_cover_revenue(self):
        out = run_query(orders_with_guests(), period="2026-03", compare="none")
        warning = next(w for w in out["warnings"] if w["type"] == "unattributed_revenue")
        assert "2 order(s)" in warning["message"]
        assert "25.0% of revenue" in warning["message"]

    def test_no_warning_without_guests(self):
        out = run_query(line_item_orders(), period="2026-03", compare="none")
        assert not any(w["type"] == "unattributed_revenue" for w in out["warnings"])
        assert out["metrics"]["new_customers"] is not None

    def test_customer_type_breakdown_has_unknown_row(self):
        out = run_query(orders_with_guests(), period="2026-03", by="customer_type", metrics="all", compare="none")
        rows = {r["key"]: r for r in out["breakdown"]["rows"]}
        assert set(rows) == {"new", "returning", "unknown"}
        assert rows["unknown"]["revenue"] == out["metrics"]["unknown_customer_revenue"]
        assert rows["unknown"]["orders"] == 2
        assert rows["unknown"]["customers"] == 0
        assert rows["unknown"]["revenue_per_customer"] is None
        assert rows["returning"]["revenue"] == out["metrics"]["returning_customer_revenue"]
        assert "unknown" in out["definitions"]["customer_type"]

    def test_breakdown_revenue_per_customer_ignores_guest_revenue(self):
        out = run_query(orders_with_guests(), period="2026-03", by="month", metrics="revenue_per_customer")
        (row,) = out["breakdown"]["rows"]
        assert row["revenue"] == 400.0
        assert row["revenue_per_customer"] == 150.0

    def test_shopify_export_matches_review_engine(self):
        from claude_ecom.loader import load_orders

        orders = load_orders(SHOPIFY_CSV)
        out = run_query(orders, period="2025-03", metrics="all", compare="none")
        core = compute_period_summary(orders, PeriodRange("March", date(2025, 3, 1), date(2025, 3, 31)))
        assert out["metrics"]["unknown_customer_revenue"] == round(core["unknown_customer_revenue"], 2) == 20.0
        assert out["metrics"]["returning_customer_revenue"] == round(core["returning_customer_revenue"], 2)


class TestDeclaredFileFactsCli:
    def test_currency_and_revenue_definition_reach_the_output(self):
        result = run_cli(
            [SAMPLE_CSV, "--period", "30d", "--currency", "jpy", "--revenue-definition", "Net sales incl. tax"]
        )
        assert result.exit_code == 0, result.output
        data = json.loads(result.stdout)["data"]
        assert data["currency"] == "JPY"
        assert data["revenue_basis"] == "declared"
        assert data["revenue_definition"].startswith("Net sales incl. tax")

    def test_file_currency_wins(self):
        result = run_cli([SHOPIFY_CSV, "--currency", "EUR"])
        assert result.exit_code == 0, result.output
        out = json.loads(result.stdout)
        assert out["data"]["currency"] == "USD"
        assert any(w["type"] == "currency_conflict" for w in out["warnings"])

    def test_bad_currency_is_json_error(self):
        result = run_cli([SAMPLE_CSV, "--currency", "yen!"])
        assert result.exit_code == 2
        err = json.loads(result.stdout)["error"]
        assert err["type"] == "bad_input"
        assert "3-letter" in err["message"]

    def test_help_mentions_options(self):
        result = run_cli(["--help"])
        text = " ".join(result.output.split())
        assert "--currency" in text and "--revenue-definition" in text
        assert "only when the file does not" in text


# ---------------------------------------------------------------------------
# Revenue drivers in the comparison block (same function as review.json)
# ---------------------------------------------------------------------------


class TestComparisonDrivers:
    def test_trailing_drivers_match_review(self):
        from claude_ecom.loader import load_orders
        from claude_ecom.review_engine import build_review_data

        for path in (SAMPLE_CSV, SHOPIFY_CSV):
            orders = load_orders(path)
            review = build_review_data(orders)
            for period, block in review["periods"].items():
                out = run_query(orders, period=period)
                assert out["comparison"]["drivers"] == block["drivers"], (path, period)

    def test_drivers_sum_to_revenue_change(self):
        out = run_query(pd.read_csv(SAMPLE_CSV, parse_dates=["order_date"]), period="last-month")
        cmp = out["comparison"]
        d = cmp["drivers"]
        assert d["revenue_delta"] == pytest.approx(out["metrics"]["revenue"] - cmp["metrics"]["revenue"], abs=0.01)
        assert d["volume_effect"] + d["mix_effect"] + d["aov_effect"] == pytest.approx(d["revenue_delta"], abs=1e-6)
        assert "comparison.drivers" in out["definitions"]

    def test_no_drivers_without_comparison(self):
        out = run_query(flat_orders(401), period="365d")
        assert out["comparison"]["available"] is False
        assert out["comparison"]["drivers"] is None
        assert "comparison.drivers" not in out["definitions"]

    def test_mix_null_and_warned_when_comparison_history_is_short(self):
        from claude_ecom.loader import load_orders

        # Prior 30 days start 15 days after the first order date.
        out = run_query(load_orders(SHOPIFY_CSV), period="30d", by="customer_type")
        assert out["comparison"]["drivers"]["mix_effect"] is None
        warning = next(w for w in out["warnings"] if w["type"] == "comparison_customer_history")
        assert "starts 15 days after the start of the data 2025-01-13" in warning["message"]

    def test_no_history_warning_with_enough_history(self):
        out = run_query(flat_orders(120), period="30d")  # prior window starts 60 days in
        assert out["comparison"]["drivers"]["mix_effect"] == 0.0
        assert not any(w["type"] == "comparison_customer_history" for w in out["warnings"])

    def test_zero_to_zero_is_no_change(self):
        """As in review.json: 0 -> 0 is 0.0, only a change from zero to something else is undefined."""
        out = run_query(flat_orders(401), period="last-month", metrics="new_customers,revenue")
        assert out["metrics"]["new_customers"] == 0
        assert out["comparison"]["metrics"]["new_customers"] == 0
        assert out["comparison"]["change"]["new_customers"] == 0.0  # was None


# ---------------------------------------------------------------------------
# Calculation regressions: a figure is either correct, or null with a stated reason
# ---------------------------------------------------------------------------


class TestWindowCompleteness:
    """Item 1: windows under 100 days need every day; --data-start / --data-end declare days without orders."""

    @staticmethod
    def _uniform59():
        return flat_orders(59, start="2025-01-02")  # 2025-01-02 .. 2025-03-01

    def test_30d_prior_window_missing_one_day_is_not_compared(self):
        """Regression: 59 flat days reported +3.45% for --period 30d (the prior window held 29 of 30 days)."""
        out = run_query(self._uniform59(), period="30d")
        cmp = out["comparison"]
        assert cmp["available"] is False
        assert all(v is None for v in cmp["change"].values())
        assert "29 of its 30 days" in cmp["reason"]
        assert "--data-start" in cmp["reason"]

    def test_declared_start_makes_the_missing_day_a_zero_day(self):
        out = run_query(self._uniform59(), period="30d", data_start="2025-01-01")
        cmp = out["comparison"]
        assert cmp["available"] is True
        assert cmp["metrics"]["revenue"] == 2900.0
        assert cmp["change"]["revenue"] == pytest.approx(30 / 29 - 1, abs=1e-4)
        assert out["data"]["declared_start"] == "2025-01-01"
        assert out["data"]["first_order_date"] == "2025-01-02"

    def test_declared_end_completes_the_last_month(self):
        df = flat_orders(79, start="2025-01-01")  # ends 2025-03-20
        assert run_query(df, period="2025-03")["range"]["complete"] is False
        out = run_query(df, period="2025-03", data_end="2025-03-31")
        assert out["range"]["complete"] is True
        assert out["data"]["declared_end"] == "2025-03-31"

    def test_declared_range_that_excludes_orders_is_an_error(self):
        with pytest.raises(QueryError, match="after the first order date"):
            run_query(self._uniform59(), data_start="2025-01-10")
        result = run_cli([SAMPLE_CSV, "--data-end", "2000-01-01"])
        assert result.exit_code == 2
        assert json.loads(result.stdout)["error"]["type"] == "bad_input"


class TestToDateComparison:
    """Item 2: to-date periods are compared over the same number of days, or not at all."""

    def test_month_to_date_longer_than_previous_month_is_not_compared(self):
        """Regression: flat data ending 2025-03-30 reported this-month +7.1% (30 days against February's 28)."""
        df = flat_orders(150, start="2024-11-01")  # ends 2025-03-30
        out = run_query(df, period="this-month")
        cmp = out["comparison"]
        assert cmp["available"] is False
        assert all(v is None for v in cmp["change"].values())
        assert "has run for 30 days" in cmp["reason"] and "only 28" in cmp["reason"]
        assert "--compare yoy" in cmp["reason"]

    def test_month_to_date_compares_the_same_days(self):
        df = flat_orders(150, start="2024-11-01").iloc[:-15]  # ends 2025-03-15
        cmp = run_query(df, period="this-month")["comparison"]
        assert (cmp["range"]["start"], cmp["range"]["end"]) == ("2025-02-01", "2025-02-15")
        assert cmp["change"]["revenue"] == 0.0

    def test_year_to_date_yoy_compares_the_same_number_of_days(self):
        df = flat_orders(500, start="2024-01-01")  # ends 2025-05-14
        cmp = run_query(df, period="this-year", compare="yoy")["comparison"]
        assert cmp["range"]["days"] == run_query(df, period="this-year")["range"]["days"]
        assert cmp["change"]["revenue"] == 0.0

    def test_calendar_months_of_different_length_report_per_day_change(self):
        df = flat_orders(150, start="2024-11-01")
        out = run_query(df, period="last-month")  # February 2025 against January 2025
        cmp = out["comparison"]
        assert cmp["change"]["revenue"] == pytest.approx(-0.0968, abs=1e-4)  # totals: the calendar alone
        assert cmp["per_day_change"] == {"revenue": 0.0, "orders": 0.0}
        assert any(w["type"] == "unequal_period_length" for w in out["warnings"])
        assert "comparison.per_day_change" in out["definitions"]


class TestAdjustmentsInQuery:
    """Item 4: refund documents are revenue, not orders; the parts add up to revenue."""

    @staticmethod
    def _orders():
        df = flat_orders(60, start="2025-01-01")
        df["is_adjustment"] = False
        refunds = pd.DataFrame(
            {
                "order_id": ["C1", "C2"],
                "order_date": pd.to_datetime(["2025-02-10", "2025-02-20"]),
                "customer_id": ["c1", None],
                "amount": [-150.0, -30.0],
                "is_adjustment": True,
            }
        )
        return pd.concat([df, refunds], ignore_index=True)

    def test_refund_case(self):
        """Regression: rows 1001/a/100, 1002/b/100, C1001/a/-100 gave 3 orders and AOV 33.33."""
        df = pd.DataFrame(
            {
                "order_id": ["1001", "1002", "C1001"],
                "order_date": pd.to_datetime(["2025-01-05", "2025-01-06", "2025-01-08"]),
                "customer_id": ["a", "b", "a"],
                "amount": [100.0, 100.0, -100.0],
                "is_adjustment": [False, False, True],
            }
        )
        m = run_query(df, metrics="revenue,adjustments,orders,aov,customers,returning_customers")["metrics"]
        assert m == {
            "revenue": 100.0,
            "adjustments": -100.0,
            "orders": 2,
            "aov": 100.0,
            "customers": 2,
            "returning_customers": 0,
        }

    def test_share_stays_in_range(self):
        """Regression: case_rate.csv (an order of 100, a refund of -80) gave new_customer_revenue_share 5.0."""
        df = pd.DataFrame(
            {
                "order_id": ["1", "C1"],
                "order_date": pd.to_datetime(["2025-01-05", "2025-01-06"]),
                "customer_id": ["a", None],
                "amount": [100.0, -80.0],
                "discount": [40.0, 0.0],
                "is_adjustment": [False, True],
            }
        )
        m = run_query(df, metrics="revenue,new_customer_revenue_share,discount_rate")["metrics"]
        assert m["revenue"] == 20.0
        assert m["new_customer_revenue_share"] == 1.0
        assert 0.0 <= m["discount_rate"] <= 1.0

    def test_breakdowns_add_up(self):
        df = self._orders()
        out = run_query(df, period="2025-02", by="customer_type")
        rows = out["breakdown"]["rows"]
        assert sum(r["revenue"] for r in rows) + out["breakdown"]["adjustments"] == pytest.approx(
            out["metrics"]["revenue"]
        )
        assert sum(r["orders"] for r in rows) == out["metrics"]["orders"] == 28
        assert all(r["revenue_share"] is None or 0.0 <= r["revenue_share"] <= 1.0 for r in rows)
        weekly = run_query(df, period="2025-02", by="week")
        assert sum(r["revenue"] for r in weekly["breakdown"]["rows"]) == pytest.approx(out["metrics"]["revenue"])
        assert out["metrics"]["adjustments"] == -180.0

    def test_query_and_review_agree(self):
        from claude_ecom.review_engine import build_review_data

        later = flat_orders(60, start="2025-03-01").assign(order_id=lambda d: "M" + d.order_id)
        df = pd.concat([self._orders(), later])
        df["is_adjustment"] = df["is_adjustment"].fillna(False).astype(bool)
        review = build_review_data(df)["periods"]["30d"]
        out = run_query(df, period="30d")
        assert out["metrics"]["revenue"] == review["summary"]["revenue"]
        assert out["metrics"]["adjustments"] == review["summary"]["adjustments"]
        assert out["metrics"]["orders"] == review["summary"]["orders"]
        assert out["comparison"]["drivers"] == review["drivers"]


class TestAsOfEverywhere:
    """Item 11: --as-of drops later data from every range, not only from relative periods."""

    def test_whole_file_stops_at_as_of(self):
        out = run_query(flat_orders(120), period="all", as_of="2025-02-28")
        assert (out["range"]["start"], out["range"]["end"]) == ("2025-01-01", "2025-02-28")
        assert out["metrics"]["revenue"] == 5900.0
        assert any(w["type"] == "as_of" for w in out["warnings"])

    def test_calendar_and_explicit_ranges_stop_at_as_of(self):
        df = flat_orders(120)  # 2025-01-01 .. 2025-04-30
        year = run_query(df, period="2025", as_of="2025-02-28")
        assert year["metrics"]["revenue"] == 5900.0
        assert year["range"]["complete"] is False
        explicit = run_query(df, start="2025-03-01", end="2025-04-30", as_of="2025-03-15")
        assert explicit["metrics"]["revenue"] == 1500.0
        assert explicit["comparison"]["available"] is False
        by_month = run_query(df, period="all", by="month", as_of="2025-03-15")
        assert [r["key"] for r in by_month["breakdown"]["rows"]][-1] == "2025-03"
