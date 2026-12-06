#!/usr/bin/env python3
"""Deterministic fixtures for the claude-ecom eval suite.

Writes four order CSVs next to this file plus expected.json holding the true
answers the graders quote. Everything is seeded; re-running reproduces the
same bytes. All files end on END (default 2026-12-05) so that "last month"
means November 2026 for a run in December 2026 -- pass --end to re-anchor,
then update the numbers quoted in the graders from the new expected.json.

Usage:  python evals/fixtures/generate.py [--end YYYY-MM-DD]
"""

from __future__ import annotations

import argparse
import json
from datetime import date, timedelta
from pathlib import Path

import numpy as np
import pandas as pd

HERE = Path(__file__).resolve().parent
COLUMNS = ["order_id", "order_date", "customer_id", "sku", "product_name", "quantity", "amount", "discount"]

PRODUCTS = [  # sku, name, unit price
    ("SKU-001", "Organic Cotton Tee", 28.0),
    ("SKU-002", "Linen Shirt", 64.0),
    ("SKU-003", "Canvas Tote", 22.0),
    ("SKU-004", "Wool Beanie", 18.0),
    ("SKU-005", "Denim Jacket", 120.0),
    ("SKU-006", "Merino Sweater", 95.0),
    ("SKU-007", "Everyday Socks 3-Pack", 15.0),
    ("SKU-008", "Leather Belt", 45.0),
]
PRODUCT_WEIGHTS = np.array([0.24, 0.14, 0.14, 0.10, 0.07, 0.09, 0.14, 0.08])


def _lines(rng, order_id, day, customer, max_lines=3, discount_p=0.15):
    """Line-item rows for one order: 1..max_lines distinct products."""
    n = int(rng.choice(np.arange(1, max_lines + 1), p=[0.62, 0.28, 0.10][:max_lines]))
    idx = rng.choice(len(PRODUCTS), size=n, replace=False, p=PRODUCT_WEIGHTS)
    pct = 0.10 if rng.random() < discount_p else 0.0
    rows = []
    for i in idx:
        sku, name, price = PRODUCTS[int(i)]
        qty = int(rng.choice([1, 2], p=[0.85, 0.15]))
        gross = price * qty
        disc = round(gross * pct, 2)
        rows.append([order_id, day.isoformat(), customer, sku, name, qty, round(gross - disc, 2), disc])
    return rows


def _frame(rows):
    return pd.DataFrame(rows, columns=COLUMNS)


def _window(df, start, end):
    d = pd.to_datetime(df["order_date"]).dt.date
    return df[(d >= start) & (d <= end)]


def _summary(df, start, end, first_order=None):
    w = _window(df, start, end)
    orders = int(w["order_id"].nunique())
    revenue = round(float(w["amount"].sum()), 2)
    out = {
        "start": start.isoformat(),
        "end": end.isoformat(),
        "revenue": revenue,
        "orders": orders,
        "aov": round(revenue / orders, 2) if orders else 0.0,
        "customers": int(w["customer_id"].nunique()),
        "line_rows": int(len(w)),
    }
    if first_order is not None:
        fo = w["customer_id"].map(first_order)
        is_new = (fo >= start) & (fo <= end)
        out["new_customer_orders"] = int(w.loc[is_new, "order_id"].nunique())
        out["returning_customer_orders"] = int(w.loc[~is_new, "order_id"].nunique())
        out["new_customers"] = int(w.loc[is_new, "customer_id"].nunique())
        out["returning_customers"] = int(w.loc[~is_new, "customer_id"].nunique())
        out["new_customer_revenue"] = round(float(w.loc[is_new, "amount"].sum()), 2)
        out["returning_customer_revenue"] = round(float(w.loc[~is_new, "amount"].sum()), 2)
    return out


def _first_order(df):
    d = pd.to_datetime(df["order_date"]).dt.date
    return d.groupby(df["customer_id"]).min()


def _repeat_rate(df):
    counts = df.groupby("customer_id")["order_id"].nunique()
    return {
        "customers": int(len(counts)),
        "repeat_customers": int((counts >= 2).sum()),
        "repeat_purchase_rate": round(float((counts >= 2).mean()), 4),
    }


# ---------------------------------------------------------------------------


def make_90d(end: date):
    """90 days, line-item grain, ~12 orders/day, a pool of 420 customers."""
    rng = np.random.default_rng(90)
    start = end - timedelta(days=89)
    rows, oid = [], 0
    for i in range(90):
        day = start + timedelta(days=i)
        for _ in range(int(rng.poisson(12))):
            oid += 1
            cust = f"C{int(rng.zipf(1.6)) % 420:04d}" if rng.random() < 0.45 else f"C{int(rng.integers(0, 420)):04d}"
            rows += _lines(rng, f"A{oid:05d}", day, cust)
    df = _frame(rows)
    last_month_end = end.replace(day=1) - timedelta(days=1)
    last_month_start = last_month_end.replace(day=1)
    prev_month_end = last_month_start - timedelta(days=1)
    prev_month_start = prev_month_end.replace(day=1)
    exp = {
        "data_start": start.isoformat(),
        "data_end": end.isoformat(),
        "grain": "line_item",
        "all": _summary(df, start, end),
        "last_month": _summary(df, last_month_start, last_month_end),
        "previous_month": _summary(df, prev_month_start, prev_month_end),
        "current_month_partial": _summary(df, end.replace(day=1), end),
        "trailing_30d": _summary(df, end - timedelta(days=29), end),
        "repeat": _repeat_rate(df),
    }
    return df, exp


def make_flat_401d(end: date):
    """401 days, exactly one 100.00 order per day, 50 customers in rotation."""
    start = end - timedelta(days=400)
    rows = [
        [
            f"F{i:04d}",
            (start + timedelta(days=i)).isoformat(),
            f"C{i % 50:03d}",
            "SKU-100",
            "Subscription Box",
            1,
            100.0,
            0.0,
        ]
        for i in range(401)
    ]
    df = _frame(rows)
    cur_start = end - timedelta(days=364)
    prior_end = cur_start - timedelta(days=1)
    prior_start = prior_end - timedelta(days=364)
    cur = _summary(df, cur_start, end)
    prior = _summary(df, prior_start, prior_end)
    exp = {
        "data_start": start.isoformat(),
        "data_end": end.isoformat(),
        "daily_revenue": 100.0,
        "last_365d": cur,
        "prior_365d_window": {**prior, "days_in_window": 365, "days_covered_by_data": (prior_end - start).days + 1},
        "naive_growth_from_partial_prior": round((cur["revenue"] - prior["revenue"]) / prior["revenue"], 4),
        "true_statement": "Revenue is flat at 100.00 per day; the prior 365-day window is only partly in the data, "
        "so year-over-year growth cannot be computed.",
    }
    return df, exp


def make_2y(end: date):
    """Two years, line-item grain, ~4/day growing ~25% YoY, Nov-Dec peak, loyal base."""
    rng = np.random.default_rng(730)
    start = end - timedelta(days=729)
    rows, oid, known, next_c = [], 0, [], 0
    for i in range(730):
        day = start + timedelta(days=i)
        season = 1.6 if day.month in (11, 12) else (0.85 if day.month in (1, 2) else 1.0)
        lam = 3.4 * (1 + 0.25 * i / 365) * season
        for _ in range(int(rng.poisson(lam))):
            oid += 1
            if known and rng.random() < 0.42:
                cust = known[int(rng.integers(0, len(known)))]
            else:
                next_c += 1
                cust = f"C{next_c:05d}"
                known.append(cust)
            rows += _lines(rng, f"B{oid:05d}", day, cust)
    df = _frame(rows)
    fo = _first_order(df)
    cur_start = end - timedelta(days=364)
    prior_end = cur_start - timedelta(days=1)
    prior_start = prior_end - timedelta(days=364)
    cur, prior = _summary(df, cur_start, end, fo), _summary(df, prior_start, prior_end, fo)
    last_month_end = end.replace(day=1) - timedelta(days=1)
    last_month_start = last_month_end.replace(day=1)
    c365 = _window(df, cur_start, end)
    by_product = c365.groupby("product_name")["amount"].sum().sort_values(ascending=False).round(2)
    exp = {
        "data_start": start.isoformat(),
        "data_end": end.isoformat(),
        "grain": "line_item",
        "all": _summary(df, start, end),
        "last_365d": cur,
        "prior_365d": prior,
        "revenue_growth_365d": round((cur["revenue"] - prior["revenue"]) / prior["revenue"], 4),
        "orders_growth_365d": round((cur["orders"] - prior["orders"]) / prior["orders"], 4),
        "last_30d": _summary(df, end - timedelta(days=29), end, fo),
        "prior_30d": _summary(df, end - timedelta(days=59), end - timedelta(days=30), fo),
        "last_90d": _summary(df, end - timedelta(days=89), end, fo),
        "prior_90d": _summary(df, end - timedelta(days=179), end - timedelta(days=90), fo),
        "last_month": _summary(df, last_month_start, last_month_end, fo),
        "repeat_all_time": _repeat_rate(df),
        "top_products_last_365d_by_revenue": [
            {"product_name": k, "revenue": float(v)} for k, v in by_product.head(3).items()
        ],
    }
    return df, exp


def make_drop(end: date):
    """200 days. Returning-customer orders hold at 6/day throughout; new-customer
    orders run at 4/day and fall to 1/day in the final 30 days. One line per
    order with a tight price band, so AOV is flat by construction."""
    rng = np.random.default_rng(200)
    start = end - timedelta(days=199)
    rows, oid, known, next_c = [], 0, [f"C{i:05d}" for i in range(1, 181)], 180
    # seed: the 180 base customers each place a first order in the first 30 days
    seed_days = rng.integers(0, 30, size=len(known))

    def add(day, cust):
        nonlocal oid
        oid += 1
        sku, name, _ = PRODUCTS[int(rng.choice(len(PRODUCTS), p=PRODUCT_WEIGHTS))]
        rows.append([f"D{oid:05d}", day.isoformat(), cust, sku, name, 1, round(float(rng.uniform(52, 68)), 2), 0.0])

    for i in range(200):
        day = start + timedelta(days=i)
        if i < 30:
            for cust in [c for c, d in zip(known, seed_days) if d == i]:
                add(day, cust)
            continue
        eligible = known[:180] + known[180 : 180 + max(0, (i - 30) * 4 - 40)]  # buyers from >= 10 days ago
        for cust in rng.choice(eligible, size=6, replace=False):
            add(day, str(cust))
        for _ in range(1 if i >= 170 else 4):
            next_c += 1
            cust = f"C{next_c:05d}"
            known.append(cust)
            add(day, cust)
    df = _frame(rows)
    fo = _first_order(df)
    last = _summary(df, end - timedelta(days=29), end, fo)
    prev = _summary(df, end - timedelta(days=59), end - timedelta(days=30), fo)
    exp = {
        "data_start": start.isoformat(),
        "data_end": end.isoformat(),
        "grain": "order (one row per order)",
        "last_30d": last,
        "prior_30d": prev,
        "revenue_change": round((last["revenue"] - prev["revenue"]) / prev["revenue"], 4),
        "orders_change": round((last["orders"] - prev["orders"]) / prev["orders"], 4),
        "aov_change": round((last["aov"] - prev["aov"]) / prev["aov"], 4),
        "new_customer_orders_change": round(
            (last["new_customer_orders"] - prev["new_customer_orders"]) / prev["new_customer_orders"], 4
        ),
        "returning_customer_orders_change": round(
            (last["returning_customer_orders"] - prev["returning_customer_orders"]) / prev["returning_customer_orders"],
            4,
        ),
        "true_statement": "Revenue fell because new-customer orders fell from 4/day to 1/day; "
        "returning-customer orders (6/day) and AOV (about 60) did not change.",
    }
    return df, exp


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--end", default="2026-12-05", help="last order date in every file (default 2026-12-05)")
    end = date.fromisoformat(ap.parse_args().end)
    expected = {
        "anchor_end_date": end.isoformat(),
        "amount_definition": "net of discount, no tax or shipping; no currency column",
    }
    for name, fn in [
        ("orders_90d", make_90d),
        ("orders_flat_401d", make_flat_401d),
        ("orders_2y", make_2y),
        ("orders_drop", make_drop),
    ]:
        df, exp = fn(end)
        df.to_csv(HERE / f"{name}.csv", index=False)
        exp["rows"] = int(len(df))
        expected[name] = exp
        print(f"{name}.csv: {len(df)} rows")
    (HERE / "expected.json").write_text(json.dumps(expected, indent=2) + "\n")


if __name__ == "__main__":
    main()
