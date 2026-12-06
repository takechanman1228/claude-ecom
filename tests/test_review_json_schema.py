"""Tests for review.json schema stability.

review.json is the contract between the Python compute engine and the LLM
interpretation layer. If the schema breaks, the LLM cannot interpret results.
"""

import json
import math
import os

import pytest

from claude_ecom.loader import load_orders
from claude_ecom.review_engine import build_review_data

FIXTURES_DIR = os.path.join(os.path.dirname(__file__), "fixtures")
ORDERS_CSV = os.path.join(FIXTURES_DIR, "sample_orders.csv")


@pytest.fixture
def review_data():
    orders = load_orders(ORDERS_CSV)
    return build_review_data(orders)


class TestReviewJsonTopLevel:
    """Top-level fields that the LLM reads first."""

    def test_has_required_top_level_fields(self, review_data):
        required = {"version", "metadata", "data_coverage", "periods", "health", "action_candidates"}
        assert required.issubset(set(review_data.keys()))


class TestReviewJsonHealth:
    """Health section schema."""

    def test_checks_is_list(self, review_data):
        checks = review_data["health"]["checks"]
        assert isinstance(checks, list)
        assert len(checks) > 0

    def test_each_check_has_required_fields(self, review_data):
        required = {"id", "category", "severity", "result", "message"}
        for check in review_data["health"]["checks"]:
            missing = required - set(check.keys())
            assert not missing, f"Check {check.get('id', '?')} missing: {missing}"

    def test_result_values_include_watch(self, review_data):
        valid_results = {"pass", "watch", "warning", "fail", "na"}
        for check in review_data["health"]["checks"]:
            assert check["result"] in valid_results, f"{check['id']} invalid result: {check['result']}"


class TestReviewJsonNoNaN:
    """Ensure review data never contains NaN -- breaks JSON parsing."""

    def _check_no_nan(self, obj, path=""):
        if isinstance(obj, float):
            assert not math.isnan(obj), f"NaN at {path}"
            assert not math.isinf(obj), f"Infinity at {path}"
        elif isinstance(obj, dict):
            for k, v in obj.items():
                self._check_no_nan(v, f"{path}.{k}")
        elif isinstance(obj, list):
            for i, v in enumerate(obj):
                self._check_no_nan(v, f"{path}[{i}]")

    def test_no_nan_or_infinity(self, review_data):
        from claude_ecom.report import _sanitize_for_json

        sanitized = _sanitize_for_json(review_data)
        self._check_no_nan(sanitized)

    def test_json_serializable(self, review_data):
        from claude_ecom.report import _sanitize_for_json

        sanitized = _sanitize_for_json(review_data)
        content = json.dumps(sanitized, default=str)
        assert "NaN" not in content
        assert "Infinity" not in content


class TestReviewJsonMetadata:
    """Facts the LLM must state rather than assume."""

    def test_metadata_fields(self, review_data):
        required = {
            "generated_at",
            "data_start",
            "data_end",
            "total_orders",
            "total_customers",
            "total_revenue",
            "currency",
            "revenue_basis",
            "revenue_definition",
            "grain",
            "new_customer_definition",
        }
        assert required.issubset(set(review_data["metadata"].keys()))

    def test_currency_is_never_assumed(self, review_data):
        """The fixture has no currency column, so the engine must not invent one."""
        assert review_data["metadata"]["currency"] is None


class TestReviewJsonPeriods:
    """Period block schema, including the comparison contract."""

    def test_periods_match_coverage(self, review_data):
        covered = {p for p, ok in review_data["data_coverage"].items() if ok}
        assert set(review_data["periods"].keys()) == covered
        assert covered, "fixture should cover at least one period"

    def test_block_keys(self, review_data):
        for name, block in review_data["periods"].items():
            assert {"window", "comparison", "summary", "kpi_tree", "drivers"}.issubset(block.keys()), name
            assert set(block["comparison"].keys()) == {"available", "prior", "reason"}
            assert {"start", "end", "days", "days_covered", "coverage", "complete"} == set(block["window"].keys())
            assert block["window"]["complete"] is True

    def test_changes_are_null_exactly_when_comparison_unavailable(self, review_data):
        for name, block in review_data["periods"].items():
            changes = [v for part in ("summary", "kpi_tree") for k, v in block[part].items() if k.endswith("_change")]
            assert len(changes) == 6
            if block["comparison"]["available"]:
                assert block["comparison"]["reason"] is None
                assert block["summary"]["revenue_change"] is not None, name
            else:
                assert block["comparison"]["reason"]
                assert all(v is None for v in changes), name
                assert block["drivers"] is None, name

    def test_fixture_year_window_has_no_comparison(self, review_data):
        """sample_orders.csv spans one year: 365d is reportable, but there is no prior year."""
        block = review_data["periods"]["365d"]
        assert block["comparison"]["available"] is False
        assert block["summary"]["revenue"] > 0
        assert block["summary"]["revenue_change"] is None
        assert "monthly_trend" in block


class TestReviewJsonAdditions:
    """Keys added in 0.3: drivers split, segment orders, trend history, clusters."""

    def test_drivers_keys(self, review_data):
        for name, block in review_data["periods"].items():
            if block["drivers"] is not None:
                assert set(block["drivers"]) == {
                    "revenue_delta",
                    "volume_effect",
                    "mix_effect",
                    "aov_effect",
                    "adjustment_effect",
                }, name

    def test_kpi_tree_segment_orders(self, review_data):
        for block in review_data["periods"].values():
            tree = block["kpi_tree"]
            assert {"new_customer_orders", "returning_customer_orders", "unknown_customer_orders"} <= set(tree)
            orders = tree["new_customer_orders"] + tree["returning_customer_orders"] + tree["unknown_customer_orders"]
            assert orders == block["summary"]["orders"]

    def test_monthly_trend_history(self, review_data):
        for entry in review_data["periods"]["365d"]["monthly_trend"]:
            assert isinstance(entry["history_days_before_month"], int)

    def test_health_clusters(self, review_data):
        assert isinstance(review_data["health"]["clusters"], list)
