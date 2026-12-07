"""Public customer analytics contract on synthetic purchases and adjustments."""

import csv
import json
import stat
from pathlib import Path

import pandas as pd
import pytest
from click.testing import CliRunner

from claude_ecom.cli import cli
from claude_ecom.customer_report import customer_report
from claude_ecom.loader import load_orders
from claude_ecom.query import run_query


def frame(rows):
    data = pd.DataFrame(rows, columns=["order_id", "order_date", "customer_id", "amount", "row_type"])
    data["order_date"] = pd.to_datetime(data["order_date"])
    return data


def report(orders, analysis, **options):
    return customer_report(orders, analysis, **options)[0]


PURCHASE = "purchase"
ADJUSTMENT = "post_order"


@pytest.fixture
def acquisition():
    return frame(
        [
            ("b", "2025-01-01", "buyer-a", 15, PURCHASE),
            ("a", "2025-01-01", "buyer-a", 75, PURCHASE),
            ("a", "2025-01-01", "buyer-a", 25, PURCHASE),
            ("early-credit", "2025-01-01", "buyer-b", -5, ADJUSTMENT),
            ("c", "2025-01-04", "buyer-b", 60, PURCHASE),
            ("a", "2025-01-10", "buyer-a", -20, ADJUSTMENT),
            ("d", "2025-01-11", "buyer-a", 80, PURCHASE),
            ("guest", "2025-01-11", None, 75, PURCHASE),
            ("e", "2025-02-04", "buyer-c", 75, PURCHASE),
            ("e", "2025-02-11", "buyer-c", -25, ADJUSTMENT),
            ("f", "2025-02-12", "buyer-d", 75, PURCHASE),
            ("credit", "2025-02-12", "only-refund", -1000, ADJUSTMENT),
        ]
    )


def test_ltv_uses_fixed_horizons_and_dated_adjustments(acquisition):
    result = report(acquisition, "ltv", by="month", horizons="10,20,60", data_end="2025-03-15")
    feb, jan = result["cohorts"]["rows"]
    assert jan["first_order_value"] == 80
    assert jan["value_per_customer"] == {"10": 77.5, "20": 117.5, "60": None}
    assert jan["returned_rate"] == {"10": 0, "20": 0.5, "60": None}
    assert jan["matures_on"] == {"60": "2025-03-31"}
    assert feb["value_per_customer"] == {"10": 62.5, "20": None, "60": None}
    assert feb["returned_rate"]["10"] == 0
    assert jan["first_seen_only"] and feb["first_seen_only"]
    assert jan["small"] and feb["small"]
    assert not result["comparison"]["available"]
    assert result["customers"]["customers_without_purchase"] == 1
    assert result["customers"]["identified_revenue_share"] == round(405 / 480, 4)


def test_cohort_comparisons_require_clean_complete_large_cohorts(acquisition):
    options = dict(by="month", horizons="10,30", data_end="2025-04-15")
    tiny = report(acquisition, "ltv", complete_history=True, **options)
    assert not tiny["comparison"]["available"]
    partial = report(acquisition, "ltv", complete_history=True, min_customers=1, since="2025-01-02", **options)
    assert not partial["comparison"]["available"]
    clean = report(acquisition, "ltv", complete_history=True, min_customers=1, **options)
    assert clean["comparison"]["horizon_days"] == 30
    assert clean["comparison"]["recent"] == "2025-02"
    assert clean["comparison"]["earlier"] == "2025-01"
    assert clean["matured"]["rows"][1]["customers"] == 4


def test_active_cells_gate_partial_periods(acquisition):
    march = frame([("march", "2025-03-10", "buyer-a", 20, PURCHASE)])
    orders = pd.concat([acquisition, march], ignore_index=True)
    data = report(orders, "cohorts", by="month", offsets=3, data_end="2025-03-15")
    feb, jan = data["cohorts"]["rows"]
    assert jan["active_rate"] == [1, 0, None, None]
    assert jan["active_customers"] == [2, 0, None, None]
    assert jan["matures_on"]["2"] == "2025-03-31"
    assert feb["active_rate"] == [1, None, None, None]
    assert feb["active_customers"] == [2, None, None, None]


def test_low_identification_in_acquisition_month_withholds_ltv_and_return_rate():
    orders = frame(
        [
            ("a", "2025-01-01", "buyer", 29, PURCHASE),
            ("g", "2025-01-02", None, 71, PURCHASE),
            ("b", "2025-02-04", "buyer", 150, PURCHASE),
        ]
    )
    result = report(
        orders, "ltv", by="month", horizons="30", complete_history=True, min_customers=1, data_end="2025-03-01"
    )
    assert result["customers"]["identified_revenue_share"] == 0.716
    (jan,) = result["cohorts"]["rows"]
    assert jan["identified_revenue_share"] == 0.29
    assert "Less than half" in jan["reason"]
    assert jan["comparable"] is False
    assert jan["matures_on"] == {}  # January's horizon is fully covered.
    assert jan["returned_rate"] == {"30": None}
    assert jan["first_order_value"] is None
    assert jan["value_per_customer"] == {"30": None}
    assert jan["median_value"] == {"30": None}


def test_sku_and_discount_cuts_use_first_order_lines(acquisition):
    orders = acquisition.assign(
        sku=["other", "alpha", "beta", None, "beta", None, "other", None, "beta", None, "alpha", None],
        discount=[0, 0, 4, 0, 0, 0, 0, 0, 0, 0, None, 0],
    )
    by_sku = report(orders, "ltv", by="month", by_first="sku", horizons="10", data_end="2025-03-20")
    january = {
        r["segment"]: r["value_per_customer"]["10"] for r in by_sku["cohorts"]["rows"] if r["cohort"] == "2025-01"
    }
    assert january == {"alpha": 95, "beta": 60}
    by_discount = report(orders, "cohorts", by="month", by_first="discount_used")
    assert {r["segment"] for r in by_discount["cohorts"]["rows"]} == {"discount_used", "no_discount", "unknown"}


def test_retention_identity_includes_returning_and_refund_only_loss():
    orders = frame(
        [
            ("old", "2024-11-02", "returned", 40, PURCHASE),
            ("a", "2025-01-01", "kept", 40, PURCHASE),
            ("b", "2025-01-01", "lost", 40, PURCHASE),
            ("c", "2025-02-02", "kept", 40, PURCHASE),
            ("d", "2025-02-02", "new", 40, PURCHASE),
            ("e", "2025-02-02", "returned", 40, PURCHASE),
            ("b", "2025-02-03", "lost", -5, ADJUSTMENT),
        ]
    )
    output = report(orders, "retention", period="2025-02", data_end="2025-02-28")["retention"]
    assert output == {
        "available": True,
        "prior_customers": 2,
        "current_customers": 3,
        "kept": 1,
        "new": 1,
        "returned": 1,
        "lost": 1,
        "retention_rate": 0.5,
        "reason": None,
        "first_seen_only": True,
    }


def test_low_identification_in_either_window_withholds_retention_and_repeat():
    orders = frame(
        [
            ("a", "2025-01-01", "customer", 30, PURCHASE),
            ("g", "2025-01-02", None, 70, PURCHASE),
            ("b", "2025-02-02", "customer", 40, PURCHASE),
        ]
    )
    retention = report(orders, "retention", period="2025-02", data_end="2025-02-28")
    assert not retention["retention"]["available"]
    assert retention["comparison"]["identified_revenue_share"] == 0.3
    result = run_query(orders, period="2025-01", metrics="repeat_rate,identified_revenue_share", compare="none")
    assert result["metrics"] == {"repeat_rate": None, "identified_revenue_share": 0.3}


def test_later_day_purchase_timing_counts_exact_horizon_but_not_later_or_same_day():
    orders = frame(
        [
            ("a", "2025-01-01", "a", 50, PURCHASE),
            ("a2", "2025-01-01", "a", 10, PURCHASE),
            ("a", "2025-01-03", "a", -20, ADJUSTMENT),
            ("b", "2025-01-01", "b", 50, PURCHASE),
            ("b2", "2025-01-04", "b", 50, PURCHASE),
            ("c", "2025-01-02", "c", 50, PURCHASE),
            ("c2", "2025-01-12", "c", 50, PURCHASE),
            ("d", "2025-01-03", "d", 50, PURCHASE),
            ("d2", "2025-01-14", "d", 50, PURCHASE),
        ]
    )
    timing = report(orders, "second-order", acquired=3, horizon=10, as_of="2025-01-13")["second_order"]
    assert timing["customers"] == 4
    assert timing["returned_within_days"] == {"7": 0.25, "10": 0.5}
    assert timing["median_days_among_returners"] == 6.5
    assert timing["p75_days_among_returners"] == 8.25
    assert timing["median_days_all"] is None
    assert not report(orders, "second-order")["second_order"]["available"]


@pytest.fixture
def spend():
    rows = []
    for i in range(101):
        customer = "buyer@example.invalid" if i == 100 else f"buyer-{i}"
        prior = 120 if i == 100 else i + 1
        rows.append((f"p{i}", "2025-01-01", customer, prior, PURCHASE))
        if i < 100:
            rows.append((f"c{i}", "2025-07-01", customer, 5 * (1 + i // 5), PURCHASE))
    rows += [
        ("c-new", "2025-07-02", "new", 100, PURCHASE),
        ("c0", "2025-08-01", "buyer-0", -10, ADJUSTMENT),
        ("p100", "2025-08-01", "buyer@example.invalid", -5, ADJUSTMENT),
    ]
    return frame(rows)


def test_tiers_use_ties_current_lines_and_separate_negative_balances(spend):
    result = report(
        spend, "tiers", start="2025-07-01", end="2025-12-31", data_end="2025-12-31", data_start="2024-12-29"
    )
    tiers = result["tiers"]
    assert tiers["lines"] == {"available": True, "core_min": 80, "top_min": 100}
    assert [row["customers"] for row in tiers["rows"]] == [6, 20, 74]
    assert tiers["excluded_negative_balance"] == 1
    moves = tiers["transitions"]["from_to"]
    assert moves["top"]["no_purchase"] == 1  # One formerly top buyer has only a refund.
    assert moves["light"]["negative_balance"] == 1
    assert moves["no_purchase"]["top"] == 1
    assert tiers["transitions"]["reconciles"]


def test_lapsed_file_is_private_and_stdout_has_only_aggregates(spend, tmp_path):
    source, target = tmp_path / "synthetic.csv", tmp_path / "lapse.csv"
    spend.to_csv(source, index=False)
    response = CliRunner().invoke(
        cli,
        [
            "customers",
            "lapsed",
            str(source),
            "--start",
            "2025-07-01",
            "--end",
            "2025-12-31",
            "--data-end",
            "2025-12-31",
            "--data-start",
            "2024-12-29",
            "--kind",
            "former",
            "--output",
            str(target),
        ],
    )
    assert response.exit_code == 0, response.output
    assert "buyer@example.invalid" not in response.output
    data = json.loads(response.stdout)
    assert data["former"]["count"] == 1
    assert data["output"] == {"path": str(target), "rows": 1}
    assert any(w["type"] == "email_customer_id" for w in data["warnings"])
    with target.open() as handle:
        rows = list(csv.DictReader(handle))
    assert rows[0]["customer_id"] == "buyer@example.invalid"
    assert rows[0]["last_purchase"] == "2025-01-01"
    assert stat.S_IMODE(target.stat().st_mode) == 0o600


def test_lapsed_overdue_requires_regular_occasions_and_a_purchase_in_the_window(spend):
    extra = frame(
        [
            ("x", "2025-01-01", "regular", 100, PURCHASE),
            ("y", "2025-02-01", "regular", 100, PURCHASE),
            ("z", "2025-03-01", "regular", 100, PURCHASE),
            ("w", "2025-04-10", "regular", 100, PURCHASE),
            ("w", "2025-11-10", "regular", -10, ADJUSTMENT),
        ]
    )
    orders = pd.concat([spend, extra], ignore_index=True)
    data, tables = customer_report(orders, "lapsed", period="all", kind="overdue")
    assert data["overdue"]["count"] == 1
    assert tables[0]["customer_id"].tolist() == ["regular"]


def test_generic_explicit_adjustment_preserves_its_date_and_does_not_repeat(tmp_path):
    source = tmp_path / "adjustments.csv"
    source.write_text(
        "order_id,order_date,customer_id,amount,is_adjustment\nX,2025-01-01,c1,100,false\nX,2025-01-20,c1,-15,true\n"
    )
    result = CliRunner().invoke(
        cli, ["customers", "ltv", str(source), "--by", "month", "--horizons", "10,30", "--data-end", "2025-03-01"]
    )
    assert result.exit_code == 0, result.output
    row = json.loads(result.stdout)["cohorts"]["rows"][0]
    assert row["value_per_customer"] == {"10": 100, "30": 85}
    assert row["returned_rate"] == {"10": 0, "30": 0}


def test_blank_adjustments_infer_refunds_by_order_total(tmp_path):
    source = tmp_path / "adjustments.csv"
    source.write_text(
        "order_id,order_date,customer_id,amount,is_adjustment\n"
        "o1,2025-01-01,buyer-a,100,\n"
        "r1,2025-01-20,buyer-a,-110,\n"
        "r1,2025-01-20,buyer-a,10, \n"
        "o2,2025-01-22,buyer-b,50,false\n"
        "o3,2025-01-25,buyer-c,50,\n"
    )
    data = load_orders(source)
    assert data["is_adjustment"].tolist() == [False, True, True, False, False]
    result = run_query(data, period="all", metrics="orders,repeat_rate,adjustments", compare="none")
    assert result["metrics"] == {"orders": 3, "repeat_rate": 0, "adjustments": -100}
    diagnostic = next(w["message"] for w in result["warnings"] if w["type"] == "missing_adjustment_flags")
    assert "4" in diagnostic and "negative order totals" in diagnostic
    response = CliRunner().invoke(cli, ["customers", "overview", str(source), "--period", "all"])
    assert response.exit_code == 0
    assert diagnostic in response.stdout
    assert "buyer-a" not in response.stdout


@pytest.mark.parametrize("tagged", [False, True])
def test_nullable_numeric_adjustment_flags_in_parquet(tmp_path, tagged):
    pa = pytest.importorskip("pyarrow")
    pq = pytest.importorskip("pyarrow.parquet")
    from claude_ecom.shopify import META_KEY

    source = tmp_path / "adjustments.parquet"
    data = frame(
        [
            ("o1", "2025-01-01", "buyer-a", 100, PURCHASE),
            ("r1", "2025-01-20", "buyer-a", -100, ADJUSTMENT),
            ("o2", "2025-01-21", "buyer-b", -10, PURCHASE),
            ("r2", "2025-01-22", "buyer-b", 5, ADJUSTMENT),
        ]
    ).drop(columns="row_type")
    data["is_adjustment"] = [-0.0, None, 0.0, 1.0]
    if tagged:
        table = pa.Table.from_pandas(data).replace_schema_metadata({META_KEY: b'{"source_format":"generic"}'})
        pq.write_table(table, source)
    else:
        data.to_parquet(source)

    loaded = load_orders(source)
    assert loaded["is_adjustment"].tolist() == [False, True, False, True]


def test_customers_surfaces_loader_error_without_customer_id(tmp_path):
    source = tmp_path / "invalid.csv"
    source.write_text(
        "order_id,order_date,customer_id,amount,is_adjustment\n"
        "o1,2025-01-01,buyer@example.invalid,100,buyer@example.invalid\n"
    )
    runner = CliRunner()
    query = runner.invoke(cli, ["query", str(source)])
    customers = runner.invoke(cli, ["customers", "overview", str(source)])
    assert query.exit_code == customers.exit_code == 2
    assert json.loads(customers.stdout) == json.loads(query.stdout)
    assert "is_adjustment must contain" in customers.stdout
    assert "buyer@example.invalid" not in customers.stdout


def test_customer_skill_guidance_uses_comparability_and_maturity():
    reference = Path(__file__).resolve().parents[2] / "skills/ecom/references/customers.md"
    guidance = " ".join(reference.read_text().split())
    assert "Compare only rows where `comparable` is true" in guidance
    assert "A `null` cell with a `matures_on` date is not yet observable" in guidance


@pytest.mark.parametrize(
    "arguments",
    [
        ["overview"],
        ["lapsed", "file.csv"],
        ["cohorts", "file.csv", "--by", "week"],
        ["second-order", "file.csv", "--horizon", "0"],
        ["ltv", "file.csv", "--as-of", "invalid"],
    ],
)
def test_customer_cli_errors_are_json(arguments):
    response = CliRunner().invoke(cli, ["customers", *arguments])
    assert response.exit_code == 2
    assert json.loads(response.stdout)["error"]["message"]


def test_header_only_and_tiny_inputs(tmp_path):
    source = tmp_path / "orders.csv"
    source.write_text("order_id,order_date,customer_id,amount\n")
    failed = CliRunner().invoke(cli, ["customers", "overview", str(source)])
    assert failed.exit_code == 2
    assert "error" in json.loads(failed.stdout)
    source.write_text("order_id,order_date,customer_id,amount\nX,2025-01-01,c1,100\n")
    result = CliRunner().invoke(cli, ["customers", "tiers", str(source), "--period", "all"])
    assert result.exit_code == 0, result.output
    assert not json.loads(result.stdout)["tiers"]["available"]


@pytest.mark.parametrize("full", [False, True])
def test_customer_store_cache_excludes_sync_day_and_reports_history(tmp_path, monkeypatch, full):
    pa = pytest.importorskip("pyarrow")
    pq = pytest.importorskip("pyarrow.parquet")
    from claude_ecom import shopify_sync
    from claude_ecom.shopify import META_KEY

    monkeypatch.setattr(shopify_sync, "_root", lambda: tmp_path)
    cache = tmp_path / "synthetic.myshopify.com" / "orders.parquet"
    cache.parent.mkdir()
    status_warning = {
        "type": "shopify_order_status",
        "message": "The source ledger has 1 cancelled order(s). Financial status identifies 1 voided order.",
    }
    metadata = {
        "source_format": "shopify_api",
        "load_warnings": [status_warning],
        "schema_version": 1,
        "timezone": "America/New_York",
        "currency": "USD",
        "synced_through": "2025-02-02T04:30:00+00:00",
        "read_all_orders": full,
    }
    data = frame([("x", "2025-01-01", "c1", 20, PURCHASE), ("y", "2025-02-01", "c2", 100, PURCHASE)])
    table = pa.Table.from_pandas(data).replace_schema_metadata({META_KEY: json.dumps(metadata).encode()})
    pq.write_table(table, cache)
    result = CliRunner().invoke(cli, ["customers", "cohorts", "--store", "synthetic", "--by", "month"])
    assert result.exit_code == 0, result.output
    output = json.loads(result.stdout)
    assert output["data"]["end"] == "2025-01-31"
    assert output["customers"]["customers"] == 1
    assert output["customers"]["history"]["complete_history"] is full
    assert output["cohorts"]["rows"][0]["first_seen_only"] is not full
    query = CliRunner().invoke(cli, ["query", "--store", "synthetic"])
    assert query.exit_code == 0
    assert status_warning in json.loads(query.stdout)["warnings"]
    assert status_warning in output["warnings"]
    assert "c1" not in result.stdout


def test_adjustment_only_rows_produce_no_customers_or_rates():
    orders = frame([("credit", "2025-01-03", "refund-only", -20, ADJUSTMENT)])
    result = report(orders, "overview", period="all")
    assert result["customers"]["customers"] == 0
    assert result["customers"]["customers_without_purchase"] == 1
    assert result["period_repeat"]["repeat_rate"] is None
    assert result["period_repeat"]["reason"]
    assert not result["tiers"]["available"]


def test_empty_current_window_reports_observed_loss():
    orders = frame([("p", "2025-01-01", "buyer", 100, PURCHASE)])
    result = report(orders, "retention", period="2025-02", data_end="2025-02-28")
    assert result["retention"]["lost"] == 1
    assert result["retention"]["current_customers"] == 0
    assert result["retention"]["retention_rate"] == 0


def test_sku_labels_do_not_echo_customer_ids(acquisition):
    orders = acquisition.assign(sku=["only-refund"] * len(acquisition))
    data = report(orders, "cohorts", by="month", by_first="sku")
    assert all(row["segment"] is None for row in data["cohorts"]["rows"])
    assert "only-refund" not in json.dumps(data)


def test_active_rate_withheld_when_activity_window_is_mostly_guests(acquisition):
    orders = pd.concat([acquisition, frame([("guest-feb", "2025-02-04", None, 250, PURCHASE)])], ignore_index=True)
    result = report(orders, "cohorts", by="month", offsets=1, data_end="2025-02-28")
    jan = result["cohorts"]["rows"][1]
    assert jan["active_rate"] == [1, None]
    assert "half" in jan["cell_reasons"]["1"]
