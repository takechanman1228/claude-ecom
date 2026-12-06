"""Regressions reproduced in the third review of 0.3.0."""

from claude_ecom.loader import load_orders
from claude_ecom.query import run_query

GENERIC = "order_id,order_date,customer_id,amount"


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
