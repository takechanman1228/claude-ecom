"""Regression tests for defects found in the review of the 0.3.0 pull request."""

import json
import os

import numpy as np
import pandas as pd
from click.testing import CliRunner

from claude_ecom.cli import cli
from claude_ecom.loader import load_orders

LAUNCHER = os.path.join(os.path.dirname(__file__), "..", "skills", "ecom", "scripts", "ecom")


def _write(tmp_path, name, text):
    path = tmp_path / name
    path.write_text(text)
    return str(path)


def _daily_orders(start, end, skip_month=None, amount=100.0):
    days = pd.date_range(start, end)
    if skip_month:
        days = days[days.strftime("%Y-%m") != skip_month]
    return pd.DataFrame(
        {
            "order_id": [f"O{i}" for i in range(len(days))],
            "order_date": days.strftime("%Y-%m-%d"),
            "customer_id": [f"c{i % 40}" for i in range(len(days))],
            "amount": amount,
        }
    )


def _checks(tmp_path, csv_path, *extra):
    result = CliRunner().invoke(cli, ["review", csv_path, "--output", str(tmp_path), *extra])
    assert result.exit_code == 0, result.output
    with open(tmp_path / "review.json") as f:
        return {c["id"]: c for c in json.load(f)["health"]["checks"]}


class TestCsvCellsAreReadAsText:
    """The CSV reader must not let another parser infer types first (pandas' pyarrow engine did)."""

    def test_leading_zero_ids_and_offset_timestamps_survive(self, tmp_path):
        path = _write(
            tmp_path,
            "ids.csv",
            "order_id,order_date,customer_id,amount\n"
            "00123,2025-01-13T23:30:00-05:00,007,10\n"
            "00124,2025-01-14T10:00:00-05:00,7,20\n",
        )
        orders = load_orders(path)
        assert sorted(orders["order_id"]) == ["00123", "00124"]
        assert sorted(orders["customer_id"]) == ["007", "7"]
        # The wall-clock date of the first order is the 13th, not the 14th in UTC.
        assert sorted(orders["order_date"].dt.strftime("%Y-%m-%d")) == ["2025-01-13", "2025-01-14"]
        assert "timestamps_in_utc" not in {w["type"] for w in orders.attrs["load_warnings"]}


class TestFullPrecisionCostColumn:
    def test_cost_with_many_decimals_is_a_number_and_review_runs(self, tmp_path):
        frame = _daily_orders("2025-01-01", "2025-04-30")
        frame["cost"] = [repr(15.81 / 3 + i * 1e-9) for i in range(len(frame))]  # 16+ digits after the point
        assert frame["cost"].str.len().max() >= 17
        path = str(tmp_path / "cost.csv")
        frame.to_csv(path, index=False)

        orders = load_orders(path)
        assert pd.api.types.is_float_dtype(orders["cost"])
        result = CliRunner().invoke(cli, ["review", path, "--output", str(tmp_path)])
        assert result.exit_code == 0, result.output

    def test_long_whole_number_ids_stay_text(self, tmp_path):
        path = _write(
            tmp_path,
            "long.csv",
            "order_id,order_date,customer_id,amount,tracking\n"
            "1,2025-01-01,a,10,1234567890123456789\n"
            "2,2025-01-02,b,10,1234567890123456790\n",
        )
        orders = load_orders(path)
        assert list(orders["tracking"]) == ["1234567890123456789", "1234567890123456790"]


class TestMonthOverMonthSeesEmptyMonths:
    def test_latest_complete_month_without_orders_is_a_fall_to_zero(self, tmp_path):
        frame = _daily_orders("2025-10-01", "2026-03-15", skip_month="2026-02")
        path = str(tmp_path / "gap.csv")
        frame.to_csv(path, index=False)
        checks = _checks(tmp_path, path)

        revenue = checks["monthly_revenue_trend"]
        assert revenue["result"] == "fail"
        assert revenue["value"] == -1.0
        assert "no orders in 2026-02" in revenue["message"]
        assert "2026-01 vs 2025-12" not in revenue["message"]
        assert checks["order_count_trend"]["result"] == "fail"
        assert checks["aov_trend"]["result"] == "na"

    def test_declared_end_after_empty_months(self, tmp_path):
        frame = _daily_orders("2025-10-01", "2026-03-15")
        path = str(tmp_path / "quiet.csv")
        frame.to_csv(path, index=False)
        checks = _checks(tmp_path, path, "--data-end", "2026-05-31")

        revenue = checks["monthly_revenue_trend"]
        assert revenue["result"] == "na"
        assert "2026-04" in revenue["message"] and "2026-05" in revenue["message"]
        assert "2026-03 vs 2026-02" not in revenue["message"]

    def test_ordinary_months_are_unchanged(self, tmp_path):
        frame = _daily_orders("2025-10-01", "2026-03-15")
        path = str(tmp_path / "plain.csv")
        frame.to_csv(path, index=False)
        revenue = _checks(tmp_path, path)["monthly_revenue_trend"]
        assert "2026-02 vs 2026-01" in revenue["message"]
        assert abs(revenue["value"]) < 1e-9


SHOPIFY_HEADER = (
    "Name,Email,Financial Status,Created at,Currency,Subtotal,Total,Lineitem quantity,Lineitem name,"
    "Lineitem price,Lineitem sku,Cancelled at\n"
)


class TestReviewOfAFileWithNoUsableOrders:
    def test_all_cancelled_shopify_export_writes_nothing(self, tmp_path):
        rows = "".join(
            f"#10{i},a{i}@example.com,voided,2025-01-0{i} 10:00:00 -0500,USD,20.00,22.00,1,Mug,20.00,MUG,"
            f"2025-01-0{i} 12:00:00 -0500\n"
            for i in range(1, 4)
        )
        path = _write(tmp_path, "cancelled.csv", SHOPIFY_HEADER + rows)
        out = tmp_path / "out"
        out.mkdir()
        result = CliRunner().invoke(cli, ["review", path, "--output", str(out)])
        assert result.exit_code == 1
        assert "no usable order rows" in result.output
        assert "Traceback" not in result.output
        assert list(out.iterdir()) == []


class TestNegativeDiscountColumn:
    def _file(self, tmp_path, discounts):
        frame = _daily_orders("2025-01-01", "2025-01-10")
        frame["discount"] = discounts
        path = str(tmp_path / "disc.csv")
        frame.to_csv(path, index=False)
        return path

    def test_all_negative_discounts_are_read_as_amounts_given_away(self, tmp_path):
        orders = load_orders(self._file(tmp_path, [-5.0] * 5 + [0.0] * 5))
        assert orders["discount"].min() == 0
        assert orders["discount"].sum() == 25.0
        assert "negative_discounts" in {w["type"] for w in orders.attrs["load_warnings"]}

    def test_positive_discounts_are_untouched(self, tmp_path):
        orders = load_orders(self._file(tmp_path, [5.0] * 5 + [0.0] * 5))
        assert orders["discount"].sum() == 25.0
        types = {w["type"] for w in orders.attrs["load_warnings"]}
        assert not types & {"negative_discounts", "mixed_sign_discounts"}

    def test_mixed_signs_are_kept_and_reported(self, tmp_path):
        orders = load_orders(self._file(tmp_path, [5.0] * 5 + [-2.0] * 5))
        assert np.isclose(orders["discount"].sum(), 15.0)
        assert "mixed_sign_discounts" in {w["type"] for w in orders.attrs["load_warnings"]}


class TestMalformedPeriodIsBadInput:
    def test_year_zero_and_huge_windows(self, tmp_path):
        frame = _daily_orders("2025-01-01", "2025-03-31")
        path = str(tmp_path / "orders.csv")
        frame.to_csv(path, index=False)
        for period in ("0000", "99999999999999999999d"):
            result = CliRunner().invoke(cli, ["query", path, "--period", period])
            assert result.exit_code != 0
            error = json.loads(result.stdout)["error"]
            assert error["type"] == "bad_input", error
            assert "--period" in error["message"]


class TestValidateCountsOrdersWithoutAdjustments:
    def test_refund_documents_are_listed_apart(self, tmp_path):
        path = _write(
            tmp_path,
            "refunds.csv",
            "order_id,order_date,customer_id,amount\n"
            "1001,2025-01-05,a,100\n"
            "1002,2025-01-06,b,100\n"
            "C1001,2025-01-07,a,-100\n",
        )
        result = CliRunner().invoke(cli, ["validate", path])
        assert result.exit_code == 0, result.output
        assert "2 orders, 1 refund or cancellation documents" in result.output


class TestLauncherBuildFolder:
    def test_only_the_launchers_own_folder_is_removed(self):
        with open(LAUNCHER) as f:
            source = f.read()
        assert '"${DATA_DIR}/src"' not in source
        assert "${DATA_DIR}/.ecom-build-src" in source
