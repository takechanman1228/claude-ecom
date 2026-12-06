"""Hand-calculated tests for the offline converter and the sale-row engine."""

import json
from datetime import date
from pathlib import Path

import pandas as pd
import pytest
from click.testing import CliRunner
from shopify_fixtures import agreement_obj, build_delta, build_edge, build_main, item, order_obj, sale_obj, write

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
    ("2026-11", 28000, 500, 27500, -5000, 22500, 6, 4583),
    ("2026-12", 4500, 0, 4500, -4100, 400, 2, 2250),
    ("2026-12", 14500, 0, 14500, -7100, 7400, 3, 4833),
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
    assert [warning["type"] for warning in report["warnings"]] == ["shopify_order_status"]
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
    metadata = json.loads(pq.read_schema(path).metadata[b"claude_ecom"])
    del metadata["order_status_exceptions"]
    assert frame.attrs == metadata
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


@pytest.mark.parametrize("old_schema", [False, True])
def test_cancelled_orders_warn_across_conversion_merge_and_reports(tmp_path, context, old_schema):
    purchase_day = "2026-01-15T00:00:00Z"
    cancellation_day = "2026-02-15T00:00:00Z"
    refunded = order_obj(1, purchase_day, 1, cancelled=cancellation_day) | {"displayFinancialStatus": "REFUNDED"}
    other = order_obj(2, purchase_day, 2, cancelled=cancellation_day)
    original = agreement_obj(refunded["id"], "ORDER", purchase_day)
    refund = agreement_obj(refunded["id"], "REFUND", cancellation_day)
    other_original = agreement_obj(other["id"], "ORDER", purchase_day)
    path, initial = _convert(
        tmp_path,
        context,
        [
            refunded,
            original,
            sale_obj(original["id"], "PRODUCT", "ORDER", 1, 100, 0),
            refund,
            sale_obj(refund["id"], "PRODUCT", "RETURN", -1, -100, 0),
            other,
            other_original,
            sale_obj(other_original["id"], "PRODUCT", "ORDER", 1, 60, 0),
        ],
    )
    initial_warning = next(w for w in _json(initial.stdout)["warnings"] if w["type"] == "shopify_order_status")
    assert "1 retain non-zero net sales (combined net 60 JPY)" in initial_warning["message"]
    if old_schema:
        table = pq.read_table(path).drop(["financial_status"])
        metadata = json.loads(table.schema.metadata[b"claude_ecom"])
        del metadata["order_status_exceptions"]
        metadata["load_warnings"] = []
        pq.write_table(table.replace_schema_metadata({b"claude_ecom": json.dumps(metadata).encode()}), path)

    voided = order_obj(3, purchase_day, 3) | {"displayFinancialStatus": "VOIDED"}
    expired = order_obj(4, purchase_day, 4) | {"displayFinancialStatus": "EXPIRED"}
    delta = []
    for order in (voided, expired):
        agreement = agreement_obj(order["id"], "ORDER", purchase_day)
        delta.extend([order, agreement, sale_obj(agreement["id"], "PRODUCT", "ORDER", 1, 25, 0)])
    path, result = _convert(tmp_path, context, delta, "--merge")

    report = _json(result.output)
    assert report["diagnostics"]["cancelled_orders"] == 2
    assert report["diagnostics"]["cancelled_orders_with_nonzero_net"] == 1
    warning = next(w for w in report["warnings"] if w["type"] == "shopify_order_status")
    assert "2 cancelled order(s)" in warning["message"]
    assert "1 retain non-zero net sales (combined net 60 JPY)" in warning["message"]
    assert "1 voided and 1 expired order(s)" in warning["message"]
    assert "CSV route leaves cancelled orders out" in warning["message"]
    assert warning in json.loads(pq.read_schema(path).metadata[b"claude_ecom"])["load_warnings"]
    assert warning["message"] in _invoke("validate", path).output
    frame = load_orders(path)
    assert set(frame.loc[frame.order_id.isin(["3", "4"]), "financial_status"]) == {"VOIDED", "EXPIRED"}
    for day, expected in (("2026-01-15", (210, 4, 0)), ("2026-02-15", (-100, 0, -100))):
        metrics = ("revenue", "orders", "adjustments")
        query = _json(_invoke("query", path, "--start", day, "--end", day, "--metrics", ",".join(metrics)).stdout)
        assert tuple(query["metrics"][name] for name in metrics) == expected
        assert warning in query["warnings"]
    _invoke("review", path, "--output", tmp_path)
    assert warning in _json((tmp_path / "review.json").read_text())["data_quality"]

    other_refund = agreement_obj(other["id"], "REFUND", cancellation_day)
    _, updated = _convert(
        tmp_path,
        context,
        [
            other | {"displayFinancialStatus": "REFUNDED"},
            other_original,
            sale_obj(other_original["id"], "PRODUCT", "ORDER", 1, 60, 0),
            other_refund,
            sale_obj(other_refund["id"], "PRODUCT", "RETURN", -1, -60, 0),
        ],
        "--merge",
    )
    assert _json(updated.stdout)["diagnostics"]["cancelled_orders_with_nonzero_net"] == 0


def test_all_rows_and_purchase_only_both_miss_a_metric(converted, context, tmp_path):
    delta, _ = build_delta()
    path, _ = _convert(tmp_path, context, delta, "--merge")
    rows = load_orders(path)
    for start, end, expected, incorrect_all, incorrect_purchase in (
        ("2026-11-01", "2026-11-30", (22500, 6, 4583), (22500, 6, 3750), (27500, 6, 4583)),
        ("2026-12-01", "2026-12-05", (7400, 3, 4833), (7400, 4, 1850), (14500, 3, 4833)),
    ):
        part = rows[rows.order_date.dt.normalize().between(pd.Timestamp(start), pd.Timestamp(end))]
        purchases = part[part.row_type.eq("purchase")]

        def naive(frame):
            count = frame.order_id.nunique()
            return frame.amount.sum(), count, round(frame.amount.sum() / count)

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
    error = _json(_invoke("query", path, code=2).stdout)["error"]
    assert error["type"] == "mixed_currency"
    assert error["message"] in _invoke("validate", path).output
    assert error["message"] in _invoke("review", path, code=1).stderr


def test_only_currency_on_mixed_ledger_keeps_sale_roles(tmp_path, context):
    objects, _ = build_edge()
    refund = agreement_obj("gid://shopify/Order/2003", "REFUND", "2026-11-05T00:00:00Z", refund=True)
    objects.extend([refund, sale_obj(refund["id"], "ADJUSTMENT", "UPDATE", 0, -2, 0, cur="USD")])
    path, _ = _convert(tmp_path, context, objects, "--allow-incomplete")

    error = _json(_invoke("query", path, code=2).stdout)["error"]
    assert error["currencies"] == [
        {"currency": "JPY", "rows": 1, "orders": 1, "amount": 1000},
        {"currency": "USD", "rows": 2, "orders": 1, "amount": 8},
    ]
    query = _json(
        _invoke("query", path, "--only-currency", "usd", "--metrics", "revenue,orders,aov,adjustments").stdout
    )
    assert query["metrics"] == {"revenue": 8, "orders": 1, "aov": 10, "adjustments": -2}
    assert query["data"]["currency"] == "USD"
    assert query["data"]["first_order_date"] == "2026-11-03"
    assert query["data"]["source_format"] == "shopify_api"
    assert next(w for w in query["warnings"] if w["type"] == "currency_filtered")["excluded"] == [
        {"currency": "JPY", "rows": 1}
    ]
    assert all(w["type"] != "mixed_currency" for w in query["warnings"])

    _invoke("review", path, "--only-currency", "JPY", "--output", tmp_path)
    report = _json((tmp_path / "review.json").read_text())
    assert report["metadata"]["currency"] == "JPY"
    assert report["metadata"]["total_revenue"] == 1000
    assert next(w for w in report["data_quality"] if w["type"] == "currency_filtered")["excluded"] == [
        {"currency": "USD", "rows": 2}
    ]
    assert all(w["type"] != "mixed_currency" for w in report["data_quality"])


@pytest.mark.parametrize(
    "currency, amounts, refund, expected, omitted, adjustment_text",
    [
        ("KWD", ("1.2344", "2.0024"), "-0.1234", (3.113, 1.618, -0.123), 1.111, "-0.123"),
        ("JPY", ("501.2", "502.2"), "-40.2", (963, 502, -40), 461, "-40"),
    ],
)
def test_converted_currency_precision(tmp_path, context, currency, amounts, refund, expected, omitted, adjustment_text):
    objects = []
    products = [item("M", "Mug"), item("C", "Cup")]
    for n, day, amount, product in zip((1, 2), ("2026-02-01", "2026-03-01"), amounts, products):
        timestamp = f"{day}T00:00:00Z"
        order = order_obj(n, timestamp, n, cur=currency)
        agreement = agreement_obj(order["id"], "ORDER", timestamp)
        objects.extend(
            [order, agreement, sale_obj(agreement["id"], "PRODUCT", "ORDER", 1, amount, 0, item=product, cur=currency)]
        )
    later = agreement_obj("gid://shopify/Order/1", "REFUND", "2026-02-02T00:00:00Z", refund=True)
    objects.extend([later, sale_obj(later["id"], "PRODUCT", "RETURN", -1, refund, 0, item=products[0], cur=currency)])
    path, _ = _convert(tmp_path, context, objects)

    args = ("--period", "30d", "--as-of", "2026-03-02", "--data-end", "2026-03-02")
    metrics = ("revenue", "aov", "adjustments")
    query = _json(_invoke("query", path, "--metrics", ",".join(metrics), "--by", "product", "--top", 1, *args).stdout)
    assert query["data"]["currency"] == currency
    assert tuple(query["metrics"][key] for key in metrics) == expected
    assert query["breakdown"]["truncated"]["omitted_revenue"] == omitted
    warning = next(w["message"] for w in query["warnings"] if w["type"] == "adjustments")
    assert f"({adjustment_text})." in warning

    _invoke("review", path, "--output", tmp_path, *args)
    report = _json((tmp_path / "review_30d.json").read_text())
    summary = report["periods"]["30d"]["summary"]
    assert report["metadata"]["currency"] == currency
    assert tuple(summary[key] for key in metrics) == expected
    warning = next(w["message"] for w in report["data_quality"] if w["type"] == "adjustments")
    assert f"({adjustment_text} {currency} in all)." in warning


def test_converted_as_of_uses_sale_dates_without_csv_status_warning(converted, tmp_path):
    path, _ = converted
    args = ("--as-of", "2026-11-20")
    query = _json(_invoke("query", path, "--start", "2026-11-20", "--end", "2026-11-20", *args).stdout)
    assert query["metrics"]["revenue"] == 6000
    assert query["metrics"]["orders"] == 1
    assert all(w["type"] != "shopify_historical_status" for w in query["warnings"])

    _invoke("review", path, "--output", tmp_path, *args)
    report = _json((tmp_path / "review.json").read_text())
    assert report["metadata"]["total_adjustments"] == 0
    assert report["metadata"]["total_revenue"] == 32000
    assert all(w["type"] != "shopify_historical_status" for w in report["data_quality"])


def test_converted_fills_missing_customer_on_purchase_row(converted, tmp_path):
    path, _ = converted
    table = pq.read_table(path)
    missing = [
        order == "1005" and role == "purchase"
        for order, role in zip(table["order_id"].to_pylist(), table["row_type"].to_pylist())
    ]
    customers = [None if blank else customer for blank, customer in zip(missing, table["customer_id"].to_pylist())]
    sparse = tmp_path / "sparse.parquet"
    pq.write_table(
        table.set_column(table.schema.get_field_index("customer_id"), "customer_id", pa.array(customers)), sparse
    )
    order = load_orders(sparse).loc[lambda frame: frame["order_id"] == "1005"]
    assert order["customer_id"].tolist() == ["gid://shopify/Customer/3"] * 3
    assert set(order["order_date"].dt.month) == {11, 12}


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
    assert {w["type"] for w in attrs["load_warnings"]} == {"history_limited", "shopify_order_status"}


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


@pytest.mark.parametrize("flags", [[False] * 5, ["Y", "Y", "N", "N", "Y"]])
def test_supplied_adjustment_flags_do_not_override_legacy_order_totals(tmp_path, flags):
    rows = pd.DataFrame(
        {
            "order_id": ["P1", "P1", "P2", "R1", "R1"],
            "order_date": ["2026-01-01"] * 5,
            "customer_id": ["a@example.com"] * 5,
            "amount": [33, -3, 40, -15, 5],
            "quantity": [1, 0, 1, -1, 0],
        }
    )
    path = tmp_path / "orders.csv"
    rows.to_csv(path, index=False)
    legacy = load_orders(path)
    rows.assign(is_adjustment=flags).to_csv(path, index=False)
    supplied = load_orders(path)
    pd.testing.assert_frame_equal(supplied, legacy)
    assert supplied["is_adjustment"].tolist() == [False, False, False, True, True]
    # These are the 0.3 metrics, including both rows of the negative document.
    metrics = run_query(supplied, metrics="orders,revenue,adjustments,units,aov")["metrics"]
    assert metrics == {"orders": 2, "revenue": 60, "adjustments": -10, "units": 2, "aov": 35}
    assert {w["type"] for w in supplied.attrs["load_warnings"]} - {
        w["type"] for w in legacy.attrs["load_warnings"]
    } == {"ignored_is_adjustment"}


@pytest.mark.parametrize(
    ("amounts", "expected_stage", "expected_check", "expected_value"),
    [
        ([100, 31, -60, -31], "Decline", "fail", 1),
        ([31, -30], "Decline", "fail", 1),
        ([-31, -30], None, "na", None),
        ([-62, -30], None, "na", None),
    ],
)
def test_lifecycle_nonpositive_daily_mean(tmp_path, amounts, expected_stage, expected_check, expected_value):
    # March and April have 31 and 30 days, respectively.
    months = pd.period_range(end="2026-04", periods=len(amounts), freq="M")
    frame = pd.DataFrame(
        {
            "order_id": [f"order-{i}" for i in range(len(amounts))],
            "order_date": [month.start_time for month in months],
            "customer_id": "a@example.com",
            "amount": amounts,
            "sku": "A",
            "row_type": ["purchase" if amount > 0 else "post_order" for amount in amounts],
        }
    )
    path = tmp_path / "sales.parquet"
    pq.write_table(pa.Table.from_pandas(frame), path)
    frame = load_orders(path)
    start, end = months[0].start_time.date(), months[-1].end_time.date()
    lifecycle = product_lifecycle(frame, data_range=(start, end))
    assert lifecycle.loc[0, "lifecycle_stage"] == expected_stage
    review = build_review_data(frame, data_start=start, data_end=end)
    check = next(c for c in review["health"]["checks"] if c["id"] == "lifecycle_stage_distribution")
    assert (check["result"], check["value"]) == (expected_check, expected_value)
    if expected_stage is None:
        assert "1 unstaged with nonpositive mean daily revenue" in check["message"]


@pytest.mark.parametrize("ledger", [False, True])
def test_basket_checks_skip_one_purchase_row_per_order(tmp_path, ledger):
    rows = [
        ("A", "2026-01-01", 20, "one", "purchase"),
        ("B", "2026-02-28", 30, "two", "purchase"),
    ]
    if ledger:
        rows.append(("A", "2026-02-01", -5, "one", "post_order"))
    frame = pd.DataFrame(rows, columns=["order_id", "order_date", "amount", "sku", "row_type"])
    if not ledger:
        frame = frame.drop(columns="row_type")
    path = tmp_path / "orders.csv"
    frame.assign(customer_id="a@example.com").to_csv(path, index=False)
    report = build_review_data(load_orders(path))
    checks = {check["id"]: check for check in report["health"]["checks"]}
    for name in ("multi_item_order_rate", "cross_sell_pair_lift"):
        assert (checks[name]["result"], checks[name]["value"]) == ("na", None)
        assert "one row per order" in checks[name]["message"]


def test_missing_quantity_warning_follows_the_affected_range(tmp_path):
    path = tmp_path / "sales.csv"
    path.write_text(
        "order_id,order_date,customer_id,amount,quantity,row_type\n"
        "A,2026-01-01,a@example.com,20,,purchase\n"
        "B,2026-01-02,a@example.com,30,3,purchase\n"
        "B,2026-01-02,a@example.com,-5,,post_order\n"
    )
    frame = load_orders(path)

    def query(day, compare="none"):
        result = run_query(frame, start=day, end=day, metrics="units,items_per_order", compare=compare)
        return result, [w["message"] for w in result["warnings"] if w["type"] == "missing_quantity"]

    current, warnings = query("2026-01-02")
    known = {"units": 3, "items_per_order": 3}
    unknown = {"units": None, "items_per_order": None}
    assert current["metrics"] == known
    assert warnings == []

    current, warnings = query("2026-01-02", "prior")
    assert current["metrics"] == known
    assert current["comparison"]["metrics"] == unknown
    assert len(warnings) == 1 and "comparison range (2026-01-01" in warnings[0]

    current, warnings = query("2026-01-01", "prior")
    assert current["metrics"] == unknown
    assert not current["comparison"]["available"]
    assert len(warnings) == 1 and "requested range (2026-01-01" in warnings[0]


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


def test_ledger_customer_comparison_requires_history_before_prior_window(tmp_path):
    path = tmp_path / "sales.csv"
    path.write_text(
        "order_id,order_date,customer_id,amount,row_type\n"
        "old,2025-12-31,B,-10,post_order\n"
        "1,2026-01-01,A,50,purchase\n"
        "1,2026-01-01,,50,purchase\n"
        "2,2026-01-30,B,100,purchase\n"
        "3,2026-01-31,A,100,purchase\n"
        "1,2026-02-05,,-10,post_order\n"
        "4,2026-03-01,B,100,purchase\n"
    )
    frame = load_orders(path)
    assert frame.loc[frame["order_id"].eq("1"), "customer_id"].tolist() == ["A", "A", "A"]
    assert frame.loc[frame["row_type"].eq("post_order"), "order_date"].dt.day.tolist() == [31, 5]

    query = run_query(frame, period="30d", by="customer_type", metrics="all", sort="delta")
    diff = query["comparison"]
    split = diff["new_vs_returning_comparison"]
    assert diff["available"]
    assert split["available"] is False and split["history_days"] == 1 and split["reason"]
    assert diff["metrics"]["new_customers"] == 2
    assert query["metrics"]["returning_customers"] == 2
    assert diff["change"]["new_customers"] is diff["change"]["returning_customer_revenue"] is None
    assert diff["drivers"]["mix_effect"] is None
    assert diff["change"]["revenue"] == -0.05
    assert query["breakdown"]["comparison_reason"] == split["reason"]
    assert all(row["revenue_delta"] is None for row in query["breakdown"]["rows"])
    review = build_review_data(frame, period="30d")["periods"]["30d"]
    assert review["new_vs_returning_comparison"] == split
    assert review["kpi_tree"]["new_customers_change"] is None

    with_history = run_query(frame, period="30d", by="customer_type", metrics="all", data_start="2025-12-02")
    assert with_history["comparison"]["new_vs_returning_comparison"]["available"]
    assert with_history["comparison"]["change"]["new_customers"] == -1.0
