"""Tests for the unified review CLI command."""

import json
import os

from click.testing import CliRunner

from claude_ecom.cli import cli

FIXTURES_DIR = os.path.join(os.path.dirname(__file__), "fixtures")
ORDERS_CSV = os.path.join(FIXTURES_DIR, "sample_orders.csv")


class TestReviewCommand:
    def test_produces_review_json(self, tmp_path):
        runner = CliRunner()
        result = runner.invoke(cli, ["review", ORDERS_CSV, "--output", str(tmp_path)])
        assert result.exit_code == 0, result.output
        review_path = tmp_path / "review.json"
        assert review_path.exists()

    def test_review_json_valid(self, tmp_path):
        runner = CliRunner()
        result = runner.invoke(cli, ["review", ORDERS_CSV, "--output", str(tmp_path)])
        assert result.exit_code == 0
        with open(tmp_path / "review.json") as f:
            data = json.load(f)
        assert "version" in data
        assert "metadata" in data
        assert "health" in data

    def test_period_filter(self, tmp_path):
        runner = CliRunner()
        result = runner.invoke(cli, ["review", ORDERS_CSV, "--period", "30d", "--output", str(tmp_path)])
        assert result.exit_code == 0, result.output
        assert (tmp_path / "review_30d.json").exists()

    def test_nrows_option(self, tmp_path):
        runner = CliRunner()
        result = runner.invoke(cli, ["review", ORDERS_CSV, "--nrows", "50", "--output", str(tmp_path)])
        assert result.exit_code == 0

    def test_shows_coverage(self, tmp_path):
        runner = CliRunner()
        result = runner.invoke(cli, ["review", ORDERS_CSV, "--output", str(tmp_path)])
        assert result.exit_code == 0
        assert "Data coverage" in result.output


SHOPIFY_CSV = os.path.join(FIXTURES_DIR, "shopify_orders_export.csv")


def _review_json(tmp_path, *args):
    result = CliRunner().invoke(cli, ["review", *args, "--output", str(tmp_path)])
    assert result.exit_code == 0, result.output
    with open(tmp_path / "review.json") as f:
        return json.load(f)


class TestDeclaredFileFacts:
    """--currency / --revenue-definition fill in what the file does not state."""

    def test_currency_used_when_file_has_none(self, tmp_path):
        data = _review_json(tmp_path, ORDERS_CSV, "--currency", "eur")
        assert data["metadata"]["currency"] == "EUR"

    def test_file_currency_wins_and_conflict_is_reported(self, tmp_path):
        data = _review_json(tmp_path, SHOPIFY_CSV, "--currency", "JPY")
        assert data["metadata"]["currency"] == "USD"
        assert "currency_conflict" in [w["type"] for w in data["data_quality"]]

    def test_revenue_definition_used_for_generic_file(self, tmp_path):
        data = _review_json(tmp_path, ORDERS_CSV, "--revenue-definition", "Net sales before tax and shipping")
        assert data["metadata"]["revenue_basis"] == "declared"
        assert data["metadata"]["revenue_definition"].startswith("Net sales before tax and shipping")

    def test_revenue_definition_ignored_when_file_establishes_it(self, tmp_path):
        data = _review_json(tmp_path, SHOPIFY_CSV, "--revenue-definition", "Gross sales")
        assert data["metadata"]["revenue_basis"] == "net_sales"
        assert "Gross sales" not in data["metadata"]["revenue_definition"]

    def test_bad_currency_is_a_usage_error(self, tmp_path):
        result = CliRunner().invoke(cli, ["review", ORDERS_CSV, "--currency", "dollars", "--output", str(tmp_path)])
        assert result.exit_code == 2
        assert "3-letter" in result.output
        assert not (tmp_path / "review.json").exists()

    def test_help_says_options_apply_only_when_file_is_silent(self):
        result = CliRunner().invoke(cli, ["review", "--help"])
        assert "--currency" in result.output and "--revenue-definition" in result.output
        assert "only when the file does not" in " ".join(result.output.split())


class TestValidateCommand:
    def test_shopify_export_reports_what_the_loader_read(self):
        result = CliRunner().invoke(cli, ["validate", SHOPIFY_CSV])
        assert result.exit_code == 0, result.output
        out = result.output
        assert "Name -> order_id" in out
        assert "Total -> amount" not in out  # the generic alias guess is not what the loader does
        assert "Source format:       shopify" in out
        assert "Grain:               line_item" in out
        assert "Rows:                11 (7 orders)" in out
        assert "Date range:          2025-01-13 to 2025-03-28 (75 days)" in out
        assert "Currency:            USD" in out
        assert "Revenue definition:  Net sales after discounts, before tax and shipping" in out
        assert "Load warnings (3):" in out
        for kind in ("orders_excluded", "refunds_not_deducted", "missing_customer_id"):
            assert f"[{kind}]" in out

    def test_generic_file_keeps_column_mapping(self):
        result = CliRunner().invoke(cli, ["validate", ORDERS_CSV])
        assert result.exit_code == 0, result.output
        assert "All required columns resolved." in result.output
        assert "Source format:       generic" in result.output
        assert "Grain:               order" in result.output
        assert "not stated in the file" in result.output
        assert "Load warnings: none" in result.output

    def test_missing_file_fails_clearly(self, tmp_path):
        result = CliRunner().invoke(cli, ["validate", str(tmp_path / "nope.csv")])
        assert result.exit_code == 1
        assert "Error: could not load" in result.output
        assert "file not found" in result.output
        assert "Traceback" not in result.output

    def test_missing_required_columns_fails(self, tmp_path):
        path = tmp_path / "bad.csv"
        path.write_text("foo,bar\n1,2\n")
        result = CliRunner().invoke(cli, ["validate", str(path)])
        assert result.exit_code == 1
        assert "Still missing" in result.output
        assert "Error: could not load" in result.output
        assert "missing required columns" in result.output

    def test_no_usable_rows_fails(self, tmp_path):
        path = tmp_path / "cancelled.csv"
        with open(SHOPIFY_CSV, encoding="utf-8") as f:
            header = f.readline()
        cols = header.strip().split(",")
        row = dict.fromkeys(cols, "")
        row.update(
            {
                "Name": "#1",
                "Email": "a@example.com",
                "Financial Status": "voided",
                "Currency": "USD",
                "Subtotal": "10.00",
                "Created at": "2025-01-01 10:00:00 -0500",
                "Lineitem quantity": "1",
                "Lineitem price": "10.00",
            }
        )
        path.write_text(header + ",".join(row[c] for c in cols) + "\n", encoding="utf-8")
        result = CliRunner().invoke(cli, ["validate", str(path)])
        assert result.exit_code == 1
        assert "Rows:                0 (0 orders)" in result.output
        assert "no usable order rows" in result.output


class TestUnloadableFiles:
    """Item 9: empty and header-only files fail in one line, without a traceback."""

    @staticmethod
    def _header_only(tmp_path):
        path = tmp_path / "header.csv"
        path.write_text("order_id,order_date,customer_id,amount\n")
        return str(path)

    def test_review_exits_non_zero(self, tmp_path):
        result = CliRunner().invoke(cli, ["review", self._header_only(tmp_path), "--output", str(tmp_path)])
        assert result.exit_code == 1
        assert isinstance(result.exception, SystemExit)
        assert "has no order rows" in result.output
        assert "Traceback" not in result.output
        assert not (tmp_path / "review.json").exists()

    def test_review_of_empty_file(self, tmp_path):
        path = tmp_path / "empty.csv"
        path.write_text("")
        result = CliRunner().invoke(cli, ["review", str(path), "--output", str(tmp_path)])
        assert result.exit_code == 1
        assert result.output.strip().splitlines()[-1].startswith("Error:")

    def test_validate_exits_non_zero(self, tmp_path):
        result = CliRunner().invoke(cli, ["validate", self._header_only(tmp_path)])
        assert result.exit_code == 1
        assert "has no order rows" in result.output
        assert "Traceback" not in result.output

    def test_query_returns_a_json_error(self, tmp_path):
        result = CliRunner().invoke(cli, ["query", self._header_only(tmp_path)])
        assert result.exit_code == 2
        error = json.loads(result.stdout)["error"]
        assert "has no order rows" in error["message"]


def _dated_csv(tmp_path, dates, name="orders.csv"):
    path = tmp_path / name
    lines = ["order_id,order_date,customer_id,amount"]
    lines += [f"O{i},{d},c{i},100" for i, d in enumerate(dates)]
    path.write_text("\n".join(lines) + "\n")
    return str(path)


class TestDataRangeOptions:
    """Items 1, 11 and 12: --data-start / --data-end / --as-of on review, file-reading options passed through."""

    def test_review_declared_range_is_reported(self, tmp_path):
        path = _dated_csv(tmp_path, [f"2025-01-{d:02d}" for d in range(5, 29)])
        data = _review_json(tmp_path, path, "--data-start", "2025-01-01", "--data-end", "2025-01-31")
        meta = data["metadata"]
        assert (meta["data_start"], meta["data_end"]) == ("2025-01-01", "2025-01-31")
        assert (meta["declared_data_start"], meta["declared_data_end"]) == ("2025-01-01", "2025-01-31")
        assert (meta["first_order_date"], meta["last_order_date"]) == ("2025-01-05", "2025-01-28")

    def test_review_rejects_a_range_that_excludes_orders(self, tmp_path):
        path = _dated_csv(tmp_path, ["2025-01-05", "2025-01-28"])
        result = CliRunner().invoke(cli, ["review", path, "--data-start", "2025-01-10", "--output", str(tmp_path)])
        assert result.exit_code == 1
        assert "after the first order date" in result.output
        assert "Traceback" not in result.output

    def test_bad_date_is_a_usage_error(self, tmp_path):
        path = _dated_csv(tmp_path, ["2025-01-05"])
        result = CliRunner().invoke(cli, ["review", path, "--as-of", "05/01/2025", "--output", str(tmp_path)])
        assert result.exit_code == 2
        assert "YYYY-MM-DD" in result.output

    def test_review_as_of_drops_later_orders(self, tmp_path):
        path = _dated_csv(tmp_path, ["2025-01-05", "2025-01-20", "2025-02-10"])
        meta = _review_json(tmp_path, path, "--as-of", "2025-01-31")["metadata"]
        assert meta["total_orders"] == 2
        assert (meta["data_end"], meta["as_of"]) == ("2025-01-31", "2025-01-31")

    def test_help_explains_the_options(self):
        for command in ("review", "query"):
            text = " ".join(CliRunner().invoke(cli, [command, "--help"]).output.split())
            assert "--data-start" in text and "--data-end" in text
            assert "ignored everywhere" in text  # --as-of
            assert "--date-format" in text and "--timezone" in text

    def test_date_format_is_passed_to_the_loader(self, tmp_path):
        path = _dated_csv(tmp_path, ["05/01/2025", "06/01/2025"])  # fits day-first and month-first
        assert _review_json(tmp_path, path)["metadata"]["data_start"] == "2025-05-01"  # month-first by default
        data = _review_json(tmp_path, path, "--date-format", "dayfirst")
        assert (data["metadata"]["data_start"], data["metadata"]["data_end"]) == ("2025-01-05", "2025-01-06")
        out = CliRunner().invoke(cli, ["query", path, "--date-format", "dayfirst"]).stdout
        assert json.loads(out)["range"]["start"] == "2025-01-05"
        result = CliRunner().invoke(cli, ["validate", path, "--date-format", "dayfirst"])
        assert "2025-01-05 to 2025-01-06" in result.output

    def test_timezone_is_passed_to_the_loader(self, tmp_path):
        path = _dated_csv(tmp_path, ["2025-01-05T02:00:00Z", "2025-01-06T12:00:00Z"])
        data = _review_json(tmp_path, path, "--timezone", "America/New_York")
        assert data["metadata"]["data_start"] == "2025-01-04"  # 02:00 UTC is the evening before in New York
        result = CliRunner().invoke(cli, ["review", path, "--timezone", "Mars/Base", "--output", str(tmp_path)])
        assert result.exit_code == 1
        assert "Unknown time zone" in result.output
