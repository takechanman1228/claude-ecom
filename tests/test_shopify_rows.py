"""Hand-calculated tests for the offline converter and the sale-row engine."""

import json
from datetime import date
from pathlib import Path

import pandas as pd
import pytest
from click.testing import CliRunner
from shopify_fixtures import build_delta, build_edge, build_main, write

from claude_ecom.cli import cli
from claude_ecom.loader import load_orders
from claude_ecom.metrics import compute_cohort_kpis, compute_product_kpis
from claude_ecom.product import abc_analysis, category_performance, product_lifecycle
from claude_ecom.query import run_query
from claude_ecom.review_engine import build_review_data

pq = pytest.importorskip("pyarrow.parquet")
pa = pytest.importorskip("pyarrow")


def _invoke(*args, code=0):
    result = CliRunner().invoke(cli, [str(arg) for arg in args])
    assert result.exit_code == code, result.output
    return result


def _json(text):
    def fail(value):
        pytest.fail(f"Nonstandard JSON value: {value}")

    return json.loads(text, parse_constant=fail)


@pytest.fixture
def context(tmp_path):
    path = tmp_path / "shop.json"
    path.write_text(
        json.dumps(
            {
                "data": {
                    "shop": {
                        "myshopifyDomain": "synthetic-shop.example.com",
                        "ianaTimezone": "Asia/Tokyo",
                        "currencyCode": "JPY",
                    },
                    "currentAppInstallation": {"accessScopes": [{"handle": "read_all_orders"}]},
                }
            }
        )
    )
    return path


def _convert(tmp_path, context, objects, *options, code=0, output="output", missing=0):
    raw = tmp_path / "input.jsonl"
    count = write(objects, raw)
    status = tmp_path / "status.json"
    status.write_text(json.dumps({"data": {"objectCount": str(count + missing), "createdAt": "2026-12-06T00:00:00Z"}}))
    out = tmp_path / output
    result = _invoke(
        "shopify", "convert", raw, "--shop", context, "--status", status, "--out", out, *options, code=code
    )
    return out / "orders.parquet", result


@pytest.fixture
def converted(tmp_path, context):
    main, _ = build_main()
    return _convert(tmp_path, context, main)


MONTHS = [
    ("2026-08", 2500, 0, 2500, 0, 2500, 1, 2500),
    ("2026-09", 6000, 0, 6000, 0, 6000, 1, 6000),
    ("2026-11", 28000, 500, 27500, -5000, 22500, 6, 4583.33),
    ("2026-12", 4500, 0, 4500, -4100, 400, 2, 2250),
    ("2026-12", 14500, 0, 14500, -7100, 7400, 3, 4833.33),
]


@pytest.mark.parametrize("monthly", MONTHS)
def test_monthly_figures(converted, context, tmp_path, monthly):
    month, gross, discounts, purchase, adjustments, net, orders, aov = monthly
    path, result = converted
    if purchase == 14500:
        delta, _ = build_delta()
        path, result = _convert(tmp_path, context, delta, "--merge")
    frame = load_orders(path)
    bounds = pd.Period(month, freq="M")
    result = run_query(
        frame,
        start=bounds.start_time.date(),
        end=bounds.end_time.date(),
        metrics="revenue,orders,aov,adjustments,discounts",
        data_end=date(2026, 12, 31),
    )
    sales = result["metrics"]
    assert sales == {"revenue": net, "orders": orders, "aov": aov, "adjustments": adjustments, "discounts": discounts}
    assert sales["revenue"] - sales["adjustments"] == purchase
    assert purchase + sales["discounts"] == gross


def test_metadata_and_diagnostics(converted):
    path, result = converted
    report = _json(result.output)
    assert report["warnings"] == []
    assert report["diagnostics"] == {
        "test_orders": 1,
        "orders_without_order_agreement": 0,
        "cancelled_orders": 1,
        "cancelled_orders_with_nonzero_net": 0,
        "orphan_sales": 0,
        "unclassified_sales": 0,
        "excluded_lines": {"gift_card_lines": 1, "shipping_lines": 3, "test_order_lines": 1, "tip_lines": 1},
    }
    frame = load_orders(path)
    assert frame.attrs == json.loads(pq.read_schema(path).metadata[b"claude_ecom"])
    assert frame.attrs["first_order_date_local"] == "2026-08-20T10:00:00"
    assert frame.attrs["source_format"] == "shopify_api"
    assert frame.attrs["timezone"] == "Asia/Tokyo"
    assert frame.attrs["revenue_basis"] == "net_sales"
    assert frame.attrs["api_version"] == "2026-10"
    assert frame.attrs["grain"] == "sale"
    assert frame.attrs["currency"] == "JPY"
    assert "is_adjustment" not in frame
    assert set(frame.loc[frame.order_id.eq("1005"), "order_date"].dt.month) == {11, 12}
    result = _invoke("validate", path)
    assert all(value in result.output for value in ("shopify_api", "Asia/Tokyo", "JPY", "normalized sale columns"))


def test_all_rows_and_purchase_only_both_miss_a_metric(converted, context, tmp_path):
    delta, _ = build_delta()
    path, _ = _convert(tmp_path, context, delta, "--merge")
    rows = load_orders(path)
    for start, end, expected, incorrect_all, incorrect_purchase in (
        ("2026-11-01", "2026-11-30", (22500, 6, 4583.33), (22500, 6, 3750), (27500, 6, 4583.33)),
        ("2026-12-01", "2026-12-05", (7400, 3, 4833.33), (7400, 4, 1850), (14500, 3, 4833.33)),
    ):
        part = rows[rows.order_date.dt.normalize().between(pd.Timestamp(start), pd.Timestamp(end))]
        purchases = part[part.row_type.eq("purchase")]

        def naive(frame):
            count = frame.order_id.nunique()
            return frame.amount.sum(), count, round(frame.amount.sum() / count, 2)

        assert naive(part) == incorrect_all
        assert naive(purchases) == incorrect_purchase
        metrics = run_query(rows, start=start, end=end, metrics="revenue,orders,aov")["metrics"]
        assert (metrics["revenue"], metrics["orders"], metrics["aov"]) == expected


def test_edge_export_and_orphans(tmp_path, context, converted):
    objects, _ = build_edge()
    path, _ = converted
    before = path.read_bytes()
    _, count_error = _convert(tmp_path, context, objects.copy(), code=2, missing=1)
    assert "Shopify reported" in count_error.output
    _, orphan_error = _convert(tmp_path, context, objects.copy(), code=2)
    assert "no agreement or order" in orphan_error.output
    _, merge_error = _convert(tmp_path, context, objects.copy(), "--merge", "--allow-incomplete", code=2)
    assert "no agreement or order" in merge_error.output
    assert path.read_bytes() == before
    path, result = _convert(tmp_path, context, objects, "--allow-incomplete", missing=1, output="edge")
    check = _json(result.output)
    assert check["currency"] == "mixed"
    assert check["rows"] == check["orders"] == 2
    assert {w["type"] for w in check["warnings"]} == {
        "incomplete_download",
        "orphan_lines",
        "orders_without_purchase",
        "mixed_currency",
    }
    frame = load_orders(path)
    assert dict(frame.groupby("currency")["amount"].sum()) == {"JPY": 1000, "USD": 10}
    assert "mixed_currency" in _invoke("validate", path).output
    assert "common currency" in _invoke("query", path, code=2).output
    assert "common currency" in _invoke("review", path, code=1).output


def test_limited_history_and_api_version(tmp_path, context):
    bare = json.loads(context.read_text())["data"]
    del bare["currentAppInstallation"]
    context.write_text(json.dumps(bare))
    objects, _ = build_main()
    path, _ = _convert(tmp_path, context, objects, "--api-version", "2026-07")
    attrs = load_orders(path).attrs
    assert not attrs["read_all_orders"]
    assert attrs["api_version"] == "2026-07"
    assert attrs["history_floor"].startswith("2026-10-07")
    assert {w["type"] for w in attrs["load_warnings"]} == {"history_limited"}


def test_merge_replaces_all_rows_for_a_changed_order_and_is_idempotent(converted, context, tmp_path):
    path, _ = converted
    delta, _ = build_delta()
    for _ in range(2):
        _convert(tmp_path, context, delta.copy(), "--merge")
        frame = load_orders(path)
        assert sorted(frame.loc[frame.order_id.eq("1010"), "amount"]) == [-3000, 3000]
        assert frame.order_id.nunique() == 11
        assert frame.sale_id.is_unique
    # An order that still exists in Shopify can lose all eligible rows.
    changed = [object_ for object_ in delta if object_["id"] == "gid://shopify/Order/1010"]
    changed[0]["test"] = True
    _convert(tmp_path, context, changed, "--merge")
    assert "1010" not in set(load_orders(path).order_id)


def test_missing_money_fails_and_null_quantity_is_preserved(tmp_path, context):
    objects, _ = build_main()
    sale = next(obj for obj in objects if obj.get("lineType") == "PRODUCT" and obj.get("actionType") == "ORDER")
    saved_tax = sale.pop("totalTaxAmount")
    _, result = _convert(tmp_path, context, objects, code=1)
    assert "totalTaxAmount" in result.output
    sale["totalTaxAmount"] = saved_tax
    sale["quantity"] = None
    path, _ = _convert(tmp_path, context, objects)
    result = run_query(load_orders(path), metrics="units,items_per_order", by="month")
    assert result["metrics"] == {"units": None, "items_per_order": None}
    assert any(w["type"] == "missing_quantity" for w in result["warnings"])


def test_query_and_review_agree_and_json_is_strict(converted, tmp_path):
    path, _ = converted
    options = ("--as-of", "2026-12-05", "--data-start", "2026-08-01", "--data-end", "2026-12-05")
    _invoke("review", path, "--period", "30d", "--output", tmp_path, *options)
    report = _json((tmp_path / "review_30d.json").read_text())
    metrics = "revenue,orders,aov,customers,adjustments,new_customer_revenue,returning_customer_revenue"
    args = ("query", path, "--period", "30d", "--metrics", metrics, "--compare", "prior")
    query = _json(_invoke(*args, "--by", "product", "--top", 0, *options).stdout)
    block = report["periods"]["30d"]
    values = query["metrics"]
    for metric in ("revenue", "orders", "aov", "customers", "adjustments"):
        assert values[metric] == round(block["summary"][metric], 2)
    tree = block["kpi_tree"]
    segments = sum(tree[f"{kind}_customer_revenue"] for kind in ("new", "returning", "unknown"))
    assert segments + tree["adjustments"] == values["revenue"]
    for drivers in (block["drivers"], query["comparison"]["drivers"]):
        assert sum(drivers[k] or 0 for k in ("volume_effect", "aov_effect", "mix_effect", "adjustment_effect")) == (
            pytest.approx(drivers["revenue_delta"])
        )
    for group in ("product", "month", "day", "customer_type", "vendor"):
        result = _json(_invoke(*args, "--by", group, "--top", 0, *options).stdout)
        rows = result["breakdown"]["rows"]
        assert sum(row["revenue"] for row in rows) == values["revenue"]
        for row in rows:
            assert row.get("revenue_share") is None or 0 <= row["revenue_share"] <= 1
    assert report["metadata"]["source_format"] == query["data"]["source_format"] == "shopify_api"


def test_hand_computed_post_order_only_customer_and_added_item():
    orders = pd.DataFrame(
        [
            ("1", "2026-01-01", "A", 100, 2, "one", "purchase"),
            ("2", "2026-01-30", "B", 40, 1, "two", "purchase"),
            ("1", "2026-02-02", "A", -30, -1, "one", "post_order"),
            ("2", "2026-02-03", "B", 20, 1, "three", "post_order"),
            ("3", "2026-02-05", "B", 80, 1, "two", "purchase"),
            ("4", "2026-02-27", "C", 20, 1, "two", "purchase"),
            ("5", "2026-02-28", None, 10, 1, "two", "purchase"),
        ],
        columns=["order_id", "order_date", "customer_id", "amount", "quantity", "sku", "row_type"],
    )
    orders["order_date"] = pd.to_datetime(orders["order_date"])
    orders["category"] = orders["sku"]
    vals = run_query(
        orders,
        start="2026-02-01",
        end="2026-02-28",
        by="product",
        top=0,
        metrics="revenue,adjustments,orders,aov,units,items_per_order,customers,new_customers,returning_customers,"
        "new_customer_revenue,returning_customer_revenue,unknown_customer_revenue,repeat_rate",
    )
    assert vals["metrics"] == {
        "revenue": 100,
        "adjustments": -10,
        "orders": 3,
        "aov": 36.67,
        "units": 3,
        "items_per_order": 1,
        "customers": 2,
        "new_customers": 1,
        "returning_customers": 1,
        "new_customer_revenue": 20,
        "returning_customer_revenue": 80,
        "unknown_customer_revenue": 10,
        "repeat_rate": 0,
    }
    by_product = {r["key"]: r for r in vals["breakdown"]["rows"]}
    assert (by_product["one"]["revenue"], by_product["one"]["orders"], by_product["one"]["units"]) == (-30, 0, 0)
    assert (by_product["three"]["revenue"], by_product["three"]["orders"], by_product["three"]["units"]) == (20, 0, 0)
    assert by_product["three"]["aov"] is None
    assert vals["breakdown"]["revenue_share_reason"]
    cohorts = compute_cohort_kpis(orders)
    assert cohorts["total_customers"] == 3
    assert cohorts["repeat_purchase_rate"] == pytest.approx(1 / 3)
    assert cohorts["avg_purchase_interval_days"] == cohorts["avg_days_to_second_purchase"] == 6
    assert compute_product_kpis(orders, pd.DataFrame())["multi_item_order_rate"] == 0
    assert abc_analysis(orders).set_index("sku").loc["one", "revenue"] == 70
    assert product_lifecycle(orders).set_index("sku").loc["one", "total_revenue"] == 70
    assert category_performance(orders).set_index("category").loc["three", ["orders", "revenue"]].tolist() == [0, 20]


def test_legacy_documents_still_affect_only_revenue(tmp_path):
    path = tmp_path / "legacy.csv"
    path.write_text(
        "order_id,order_date,customer_id,amount,quantity,sku\n"
        "P1,2026-01-01,alpha,40,2,A\n"
        "R1,2026-02-01,alpha,-10,-1,A\n"
        "P2,2026-02-02,beta,30,1,B\n"
    )
    frame = load_orders(path)
    assert frame["is_adjustment"].tolist() == [False, True, False]
    result = run_query(
        frame,
        start="2026-02-01",
        end="2026-02-02",
        by="product",
        metrics="revenue,orders,aov,adjustments,units",
    )
    assert result["metrics"] == {"revenue": 20, "orders": 1, "aov": 30, "adjustments": -10, "units": 1}
    assert result["breakdown"]["adjustments"] == -10
    assert [r["key"] for r in result["breakdown"]["rows"]] == ["B"]


def test_explicit_row_roles_in_generic_file_keep_their_event_dates(tmp_path):
    path = Path(tmp_path) / "generic.csv"
    path.write_text(
        "order_id,order_date,customer_id,amount,row_type\n1,2026-01-01,A,20,purchase\n1,2026-02-01,A,-20,post_order\n"
    )
    frame = load_orders(path)
    result = run_query(frame, start="2026-02-01", end="2026-02-01", metrics="revenue,orders,aov,adjustments")
    assert result["metrics"] == {"revenue": -20, "orders": 0, "aov": None, "adjustments": -20}
    review = build_review_data(frame, period="30d", ref_date=date(2026, 2, 1))
    assert review["periods"]["30d"]["summary"]["aov"] is None
