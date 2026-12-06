"""End-to-end tests for the review CLI pipeline.

Verifies: CSV input -> KPI computation -> scoring -> review.json generation.
"""

import json
import os

from click.testing import CliRunner

from claude_ecom.cli import cli

FIXTURES_DIR = os.path.join(os.path.dirname(__file__), "fixtures")
ORDERS_CSV = os.path.join(FIXTURES_DIR, "sample_orders.csv")


class TestReviewBasic:
    """Basic review with orders-only CSV."""

    def test_exit_code_zero(self, tmp_path):
        runner = CliRunner()
        result = runner.invoke(cli, ["review", ORDERS_CSV, "--output", str(tmp_path)])
        assert result.exit_code == 0, f"Review failed:\n{result.output}"

    def test_generates_review_json(self, tmp_path):
        runner = CliRunner()
        runner.invoke(cli, ["review", ORDERS_CSV, "--output", str(tmp_path)])
        assert (tmp_path / "review.json").exists(), "Missing review.json"

    def test_review_json_is_valid(self, tmp_path):
        runner = CliRunner()
        runner.invoke(cli, ["review", ORDERS_CSV, "--output", str(tmp_path)])
        data = json.loads((tmp_path / "review.json").read_text())
        assert "health" in data
        assert "checks" in data["health"]
        assert isinstance(data["health"]["checks"], list)


class TestReviewNoData:
    """Edge case: missing required arg."""

    def test_no_orders_path_errors(self):
        runner = CliRunner()
        result = runner.invoke(cli, ["review"])
        assert result.exit_code != 0


class TestReviewJsonNoNaN:
    """Ensure review.json never contains NaN -- breaks JSON parsing."""

    def test_no_nan_with_minimal_data(self, tmp_path):
        runner = CliRunner()
        runner.invoke(cli, ["review", ORDERS_CSV, "--output", str(tmp_path)])
        content = (tmp_path / "review.json").read_text()
        assert "NaN" not in content
        assert "Infinity" not in content


class TestReviewComparisonGuardE2E:
    """CSV -> CLI -> review.json for the case that used to report +913.9% yearly growth."""

    def test_401_flat_days(self, tmp_path):
        import pandas as pd

        csv = tmp_path / "flat401.csv"
        dates = pd.date_range("2025-01-01", periods=401)
        pd.DataFrame(
            {
                "order_id": range(401),
                "order_date": dates,
                "customer_id": [f"c{i % 50}" for i in range(401)],
                "revenue": 100.0,
            }
        ).to_csv(csv, index=False)

        result = CliRunner().invoke(cli, ["review", str(csv), "--output", str(tmp_path)])
        assert result.exit_code == 0, result.output
        text = (tmp_path / "review.json").read_text()
        assert "Infinity" not in text
        assert "NaN" not in text
        data = json.loads(text)

        year = data["periods"]["365d"]
        assert year["summary"]["revenue"] == 36500.0
        assert year["summary"]["revenue_change"] is None
        assert year["comparison"]["available"] is False
        assert year["drivers"] is None
        assert data["periods"]["30d"]["summary"]["revenue_change"] == 0.0
        assert data["periods"]["90d"]["summary"]["revenue_change"] == 0.0
        assert "comparison_unavailable" in [w["type"] for w in data["data_quality"]]
