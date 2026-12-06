"""Regressions reproduced in the third review of 0.3.0."""

import json
import re
from pathlib import Path

import pytest
from click.testing import CliRunner

from claude_ecom.cli import cli
from claude_ecom.loader import load_orders
from claude_ecom.query import run_query

GENERIC = "order_id,order_date,customer_id,amount"
SHOPIFY = (
    "Name,Email,Financial Status,Created at,Currency,Subtotal,Shipping,Taxes,Total,"
    "Lineitem quantity,Lineitem name,Lineitem price,Lineitem sku"
)


def _write(tmp_path, csv, name="orders.csv"):
    path = tmp_path / name
    path.write_text(csv, encoding="utf-8")
    return path


def test_every_order_line_gets_first_nonmissing_customer(tmp_path):
    orders = load_orders(
        _write(
            tmp_path,
            GENERIC + ",sku\nA,2025-01-01,a,100,X\nA,2025-01-01,,100,Y\n",
        )
    )
    assert orders["customer_id"].tolist() == ["a", "a"]
    metrics = run_query(orders, metrics="orders,new_customers,unknown_customer_orders")["metrics"]
    assert metrics == {"orders": 1, "new_customers": 1, "unknown_customer_orders": 0}

    conflicting = load_orders(
        _write(
            tmp_path,
            GENERIC + ",sku\nA,2025-01-01,,100,X\nA,2025-01-01,b,100,Y\nA,2025-01-01,a,100,Z\n",
        )
    )
    assert conflicting["customer_id"].tolist() == ["b", "b", "b"]
    assert any(
        w["type"] == "order_customer_conflict" and "1 orders" in w["message"]
        for w in conflicting.attrs["load_warnings"]
    )


def test_missing_tokens_only_apply_to_semantic_id_date_and_number_columns(tmp_path):
    orders = load_orders(
        _write(
            tmp_path,
            GENERIC + ",sku,product_name,category,channel\n"
            "A,2025-01-01,NULL,100,NA,NULL,NaN,None\n"
            "B,2025-01-02,NULL,100,NULL,NA,-,null\n"
            "C,2025-01-03,NULL,N/A,X,Discarded,cat,web\n"
            "D,None,NULL,50,X,Discarded,cat,web\n"
            "NA,2025-01-03,NULL,50,X,Discarded,cat,web\n",
        )
    )
    assert orders["order_id"].tolist() == ["A", "B"]
    assert orders["sku"].tolist() == ["NA", "NULL"]
    assert orders["product_name"].tolist() == ["NULL", "NA"]
    assert orders["category"].tolist() == ["NaN", "-"]
    assert orders["channel"].tolist() == ["None", "null"]
    assert orders["customer_id"].isna().all()
    metrics = run_query(orders, metrics="revenue,customers,unknown_customer_orders")["metrics"]
    assert metrics == {"revenue": 200, "customers": 0, "unknown_customer_orders": 2}


def _query(path, *args):
    result = CliRunner().invoke(cli, ["query", str(path), *args])
    return result, json.loads(result.stdout)


def _review(path, output, *args):
    result = CliRunner().invoke(cli, ["review", str(path), "--output", str(output), *args])
    assert result.exit_code == 0, result.output
    return json.loads((output / "review.json").read_text(encoding="utf-8"))


def _warning(payload, collection, kind):
    return next(w for w in payload[collection] if w["type"] == kind)


def test_mixed_currency_requires_selection_in_query_and_review(tmp_path):
    path = _write(tmp_path, GENERIC + ",currency\nA,2025-01-01,a,100,USD\nB,2025-01-30,b,100,JPY\n")
    expected = [
        {"currency": "JPY", "rows": 1, "orders": 1, "amount": 100},
        {"currency": "USD", "rows": 1, "orders": 1, "amount": 100},
    ]
    result, payload = _query(path)
    assert result.exit_code == 2
    error = payload["error"]
    assert error["type"] == "mixed_currency"
    assert error["currencies"] == expected
    review = CliRunner().invoke(cli, ["review", str(path), "--output", str(tmp_path)])
    validate = CliRunner().invoke(cli, ["validate", str(path)])
    assert review.exit_code == 1
    assert not (tmp_path / "review.json").exists()
    assert validate.exit_code == 0
    assert error["message"] in review.stderr and error["message"] in validate.output

    result, payload = _query(path, "--only-currency", "usd")
    assert result.exit_code == 0
    assert payload["data"]["currency"] == "USD"
    assert payload["metrics"]["revenue"] == payload["metrics"]["aov"] == 100
    filtered = _warning(payload, "warnings", "currency_filtered")
    assert filtered["excluded"] == [{"currency": "JPY", "rows": 1}]
    report = _review(path, tmp_path, "--only-currency", "JPY")
    assert report["metadata"]["currency"] == "JPY"
    assert report["metadata"]["total_revenue"] == 100
    assert _warning(report, "data_quality", "currency_filtered")["excluded"] == [{"currency": "USD", "rows": 1}]


def test_shopify_only_currency_keeps_continuation_lines(tmp_path):
    path = _write(
        tmp_path,
        SHOPIFY + "\n"
        "#1,a@example.com,paid,2025-01-01,USD,2.00,0,0,2.00,1,Mug,1.00,M\n"
        "#1,,,,,,,,,1,Cup,1.00,C\n"
        "#2,b@example.com,paid,2025-01-30,JPY,500,0,0,500,1,Mug,500,M\n",
    )
    result, payload = _query(path, "--only-currency", "USD", "--by", "product")
    assert result.exit_code == 0
    assert payload["data"]["rows"] == 2
    assert payload["metrics"]["orders"] == 1
    assert payload["metrics"]["revenue"] == 2
    assert [row["revenue"] for row in payload["breakdown"]["rows"]] == [1, 1]


@pytest.mark.parametrize("source", ["shopify", "generic"])
def test_three_decimal_currency_parses_and_rounds_in_both_outputs(tmp_path, source):
    if source == "shopify":
        csv = (
            SHOPIFY + "\n"
            "#1,a@example.com,paid,2025-01-01,KWD,1.234,0,0,1.234,1,Mug,1.234,M\n"
            "#2,b@example.com,paid,2025-01-30,KWD,2.000,0,0,2.000,1,Cup,2.000,C\n"
        )
    else:
        csv = GENERIC + ",currency\nA,2025-01-01,a,1.234,KWD\nB,2025-01-30,b,2.000,KWD\n"
    path = _write(tmp_path, csv)
    assert list(load_orders(path)["amount"]) == [1.234, 2.0]
    result, payload = _query(path, "--by", "day")
    assert result.exit_code == 0
    assert payload["metrics"]["revenue"] == 3.234
    assert payload["metrics"]["aov"] == 1.617
    assert payload["breakdown"]["rows"][0]["revenue"] == 1.234
    review = _review(path, tmp_path)
    assert review["metadata"]["total_revenue"] == 3.234
    assert review["periods"]["30d"]["summary"]["aov"] == 1.617


def test_zero_decimal_currency_rounds_aov_in_both_outputs(tmp_path):
    path = _write(tmp_path, GENERIC + ",currency\nA,2025-01-01,a,1.2,JPY\nB,2025-01-30,b,2.2,JPY\n")
    assert load_orders(path)["amount"].tolist() == [1, 2]
    result, payload = _query(path)
    assert result.exit_code == 0
    assert payload["metrics"]["aov"] == 2
    assert _review(path, tmp_path)["periods"]["30d"]["summary"]["aov"] == 2


def test_historical_shopify_status_flags_later_events_without_restoring_sales(tmp_path):
    path = _write(
        tmp_path,
        SHOPIFY + ",Cancelled at,Refunded at,Refunded Amount\n"
        "#1,a@example.com,paid,2025-01-01,USD,25,0,0,25,1,Mug,25,M,2025-02-05,,\n"
        "#2,b@example.com,refunded,2025-01-30,USD,40,0,0,40,1,Mug,40,M,,2025-02-06,40\n"
        "#3,c@example.com,refunded,2025-01-30,USD,10,0,0,10,1,Mug,10,M,,,10\n"
        "#4,d@example.com,paid,2025-02-10,USD,15,0,0,15,1,Mug,15,M,,,\n",
    )
    for args in (("--as-of", "2025-01-31"), ("--period", "2025-01")):
        result, payload = _query(path, *args)
        assert result.exit_code == 0
        assert payload["metrics"]["revenue"] == 50
        warning = _warning(payload, "warnings", "shopify_historical_status")
        assert warning["count"] == 2 and warning["amount"] == 65 and warning["undated_refund_count"] == 1
        assert "Later cancellations exclude 1" in warning["message"]
        assert "25.00 USD" in warning["message"]
    review = _review(path, tmp_path, "--as-of", "2025-01-31")
    assert review["metadata"]["total_revenue"] == 50
    assert _warning(review, "data_quality", "shopify_historical_status") == warning

    _, whole = _query(path)
    assert not any(w["type"] == "shopify_historical_status" for w in whole["warnings"])


def test_shopify_blank_subtotal_falls_back_to_complete_total_or_drops_order(tmp_path):
    path = _write(
        tmp_path,
        SHOPIFY + "\n"
        "#1,a@example.com,paid,2025-01-01,USD,,10.00,0.00,110.00,1,Mug,,MUG\n"
        "#2,b@example.com,paid,2025-01-30,USD,,10.00,,110.00,1,Cup,,CUP\n",
    )
    result, out = _query(path)
    assert result.exit_code == 0
    assert out["metrics"]["revenue"] == out["metrics"]["aov"] == 100
    assert out["metrics"]["orders"] == 1
    assert "Total − Shipping − Taxes" in _warning(out, "warnings", "subtotal_missing")["message"]
    assert "Dropped 1 orders" in _warning(out, "warnings", "amount_unavailable")["message"]

    path = _write(tmp_path, SHOPIFY + "\n#2,b@example.com,paid,2025-01-30,USD,,10.00,,110.00,1,Cup,,CUP\n")
    result, out = _query(path)
    assert result.exit_code == 2
    assert out["error"]["type"] == "no_data"
    assert "Dropped 1 orders" in _warning(out["error"], "warnings", "amount_unavailable")["message"]


def test_query_nulls_customer_split_changes_when_prior_period_lacks_history(tmp_path):
    path = _write(
        tmp_path,
        GENERIC + "\nA,2025-01-01,a,100\nB,2025-01-30,b,100\nC,2025-01-31,a,100\nD,2025-03-01,b,100\n",
    )
    result, out = _query(path, "--period", "30d", "--by", "customer_type", "--metrics", "all", "--sort", "delta")
    assert result.exit_code == 0
    cmp = out["comparison"]
    assert cmp["available"]
    assert cmp["change"]["revenue"] == cmp["change"]["orders"] == 0
    assert cmp["metrics"]["new_customers"] == 2 and out["metrics"]["new_customers"] == 0
    split = cmp["new_vs_returning_comparison"]
    assert split["available"] is False and split["history_days"] == 0 and split["reason"]
    for suffix in ("customers", "customer_revenue", "customer_aov", "customer_revenue_share"):
        for prefix in ("new_", "returning_"):
            assert cmp["change"][prefix + suffix] is None
    assert out["breakdown"]["comparison_reason"] == split["reason"]
    assert out["breakdown"]["sorted_by"] == "revenue"
    for row in out["breakdown"]["rows"]:
        assert row["prior_revenue"] is row["revenue_delta"] is row["revenue_change"] is None
    review = _review(path, tmp_path)["periods"]["30d"]
    assert review["new_vs_returning_comparison"] == split
    assert review["kpi_tree"]["new_customers_change"] is None

    result, with_history = _query(path, "--period", "30d", "--by", "customer_type", "--data-start", "2024-12-02")
    assert result.exit_code == 0
    assert with_history["comparison"]["change"]["new_customers"] == -1.0
    assert with_history["comparison"]["new_vs_returning_comparison"]["available"]


def test_shopify_allocation_uses_largest_remainders_and_stable_ties(tmp_path):
    rows = [f"#1,a@example.com,paid,2025-01-01,USD,0.06,0,0,0.06,1,Mug,1.00,M{i}\n" for i in range(10)]
    original = load_orders(_write(tmp_path, SHOPIFY + "\n" + "".join(rows)))
    reversed_order = load_orders(_write(tmp_path, SHOPIFY + "\n" + "".join(reversed(rows))))
    expected = {f"M{i}": 0.01 if i < 6 else 0 for i in range(10)}
    assert original.set_index("sku")["amount"].to_dict() == expected
    assert reversed_order.set_index("sku")["amount"].to_dict() == expected
    assert original["amount"].sum() == pytest.approx(0.06)


def test_report_template_describes_combined_aov_effect_and_checks_groups():
    root = Path(__file__).resolve().parents[1]
    template = (root / "skills/ecom-review/references/report-format.md").read_text(encoding="utf-8")
    paragraph = next(part for part in template.split("\n\n") if "A negative mix effect" in part)
    assert "order-weighted changes in segment AOVs" in paragraph
    assert "Check the individual segment AOVs" in paragraph
    assert "each group spends more" not in paragraph


def test_query_skill_limits_delta_sort_to_non_time_breakdowns():
    root = Path(__file__).resolve().parents[1]
    skill = (root / "skills/ecom/SKILL.md").read_text(encoding="utf-8")
    by = next(part for part in skill.split("\n- ") if part.startswith("`--by`"))
    assert "For non-time breakdowns,\n  `--sort delta`" in by
    assert "Day, week and month rows stay in calendar order." in by
    for path in (root / "skills").glob("*/SKILL.md"):
        body = path.read_text(encoding="utf-8").split("---", 2)[-1]
        assert not re.search(r"\$[0-9]", body)


def test_mixed_currency_reports_unusable_subgroup_without_inventing_amount(tmp_path):
    path = _write(tmp_path, GENERIC + ",currency\nA,2025-01-01,a,100,USD\nB,2025-01-30,b,,JPY\n")
    result, payload = _query(path)
    assert result.exit_code == 2
    error = payload["error"]
    assert error["type"] == "mixed_currency"
    japanese = error["currencies"][0]
    assert japanese["currency"] == "JPY"
    assert japanese["amount"] is None and japanese["orders"] is None and japanese["reason"]
    assert CliRunner().invoke(cli, ["validate", str(path)]).exit_code == 0
    result, selected = _query(path, "--only-currency", "USD")
    assert result.exit_code == 0 and selected["metrics"]["revenue"] == 100


def test_historical_shopify_warning_survives_when_all_orders_were_cancelled(tmp_path):
    path = _write(
        tmp_path,
        SHOPIFY + ",Cancelled at\n#1,a@example.com,paid,2025-01-01,USD,25,0,0,25,1,Mug,25,M,2025-02-05\n",
    )
    result, payload = _query(path, "--as-of", "2025-01-31")
    assert result.exit_code == 2
    assert payload["error"]["type"] == "no_data"
    warning = _warning(payload["error"], "warnings", "shopify_historical_status")
    assert warning["count"] == 1 and warning["amount"] == 25
    result = CliRunner().invoke(cli, ["review", str(path), "--as-of", "2025-01-31", "--output", str(tmp_path)])
    assert result.exit_code == 1
    assert warning["message"] in result.stderr
    assert not (tmp_path / "review.json").exists()
