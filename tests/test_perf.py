"""Performance regression tests.

The pre-0.3 engine looped over customers in Python (``groupby().apply(lambda)``
and friends), which made a full review take about a minute per 200k rows.
These tests run the engine on a synthetic store of that size and fail if the
per-customer loops ever come back. Bounds are deliberately loose (about ten
times the expected runtime) so slow CI runners pass.
"""

import time

import numpy as np
import pandas as pd
import pytest

N_LINES = 200_000
N_ORDERS = 150_000
N_CUSTOMERS = 120_000
N_SKUS = 1_500

# Seconds. Measured on an M-series laptop for this fixture:
#   0.3 engine  -> full review ~1s, each function <0.4s
#   0.2 engine  -> full review ~19s, compute_cohort_kpis ~18s, rfm_segmentation ~3.4s
FUNCTION_BOUND = 3.0
REVIEW_BOUND = 10.0


@pytest.fixture(scope="module")
def big_orders() -> pd.DataFrame:
    """200k line items, ~110k orders, ~70k customers over two years (fixed seed)."""
    rng = np.random.default_rng(20260101)
    order_of_line = np.sort(rng.integers(0, N_ORDERS, N_LINES))
    order_customer = rng.integers(0, N_CUSTOMERS, N_ORDERS)
    order_ts = pd.Timestamp("2024-01-01") + pd.to_timedelta(rng.integers(0, 730 * 86_400, N_ORDERS), unit="s")
    sku = rng.zipf(1.3, N_LINES) % N_SKUS
    amount = rng.gamma(2.0, 30.0, N_LINES).round(2)
    return pd.DataFrame(
        {
            "order_id": np.char.add("ORD-", order_of_line.astype(str)),
            "order_date": order_ts.values[order_of_line],
            "customer_id": np.char.add("c", order_customer[order_of_line].astype(str)),
            "sku": np.char.add("SKU-", sku.astype(str)),
            "category": np.char.add("CAT-", (sku % 12).astype(str)),
            "quantity": rng.integers(1, 4, N_LINES),
            "amount": amount,
            "discount": np.where(rng.random(N_LINES) < 0.2, (amount * 0.1).round(2), 0.0),
        }
    )


def _timed(fn, *args):
    start = time.perf_counter()
    result = fn(*args)
    return result, time.perf_counter() - start


def test_fixture_shape(big_orders):
    assert len(big_orders) == N_LINES
    assert big_orders["customer_id"].nunique() > 60_000
    assert big_orders["order_id"].nunique() > 100_000
    assert big_orders.groupby("order_id").size().max() > 1  # line-item grain


@pytest.mark.parametrize(
    "module, name",
    [
        ("claude_ecom.metrics", "compute_revenue_kpis"),
        ("claude_ecom.metrics", "compute_cohort_kpis"),
        ("claude_ecom.cohort", "rfm_segmentation"),
        ("claude_ecom.product", "cross_sell_matrix"),
        ("claude_ecom.product", "product_lifecycle"),
        ("claude_ecom.product", "abc_analysis"),
        ("claude_ecom.pricing", "discount_dependency"),
        ("claude_ecom.pricing", "free_shipping_threshold"),
    ],
)
def test_metric_functions_scale(big_orders, module, name):
    import importlib

    fn = getattr(importlib.import_module(module), name)
    _, seconds = _timed(fn, big_orders)
    assert seconds < FUNCTION_BOUND, f"{name} took {seconds:.1f}s on {N_LINES:,} rows (bound {FUNCTION_BOUND}s)"


def test_full_review_scales(big_orders):
    from claude_ecom.review_engine import build_review_data

    review, seconds = _timed(build_review_data, big_orders)
    assert set(review["periods"]) == {"30d", "90d", "365d"}
    assert len(review["health"]["checks"]) == 15  # The fixture has no cost data.
    assert seconds < REVIEW_BOUND, f"build_review_data took {seconds:.1f}s on {N_LINES:,} rows (bound {REVIEW_BOUND}s)"


@pytest.mark.parametrize("analysis", ["overview", "cohorts", "ltv", "tiers", "retention", "second-order", "lapsed"])
def test_customer_analyses_scale(big_orders, analysis):
    from claude_ecom.customer_report import customer_report

    started = time.perf_counter()
    data, _ = customer_report(
        big_orders, analysis, complete_history=True, data_start="2024-01-01", data_end="2025-12-31"
    )
    elapsed = time.perf_counter() - started
    assert data["analysis"] == analysis
    assert data["customers"]["usable"]
    assert elapsed < FUNCTION_BOUND, f"{analysis} took {elapsed:.1f}s on {N_LINES:,} rows"
