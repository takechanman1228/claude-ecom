"""Tests for claude_ecom.metrics."""

import os
from datetime import date

import pandas as pd
import pytest

from claude_ecom.loader import load_orders
from claude_ecom.metrics import (
    compute_cohort_kpis,
    compute_revenue_kpis,
)

FIXTURES = os.path.join(os.path.dirname(__file__), "fixtures")
ORDERS_CSV = os.path.join(FIXTURES, "sample_orders.csv")


@pytest.fixture
def orders():
    return load_orders(ORDERS_CSV)


class TestRevenueKPIs:
    def test_returns_dict(self, orders):
        kpis = compute_revenue_kpis(orders)
        assert isinstance(kpis, dict)

    def test_total_revenue_positive(self, orders):
        kpis = compute_revenue_kpis(orders)
        assert kpis["total_revenue"] > 0

    def test_aov_positive(self, orders):
        kpis = compute_revenue_kpis(orders)
        assert kpis["aov"] > 0

    def test_repeat_revenue_share_bounded(self, orders):
        kpis = compute_revenue_kpis(orders)
        assert 0 <= kpis["repeat_revenue_share"] <= 1

    def test_discount_rate_bounded(self, orders):
        kpis = compute_revenue_kpis(orders)
        assert 0 <= kpis["avg_discount_rate"] <= 1


class TestCohortKPIs:
    def test_returns_dict(self, orders):
        kpis = compute_cohort_kpis(orders)
        assert isinstance(kpis, dict)

    def test_repeat_purchase_rate_bounded(self, orders):
        kpis = compute_cohort_kpis(orders)
        assert 0 <= kpis["repeat_purchase_rate"] <= 1

    def test_total_customers_positive(self, orders):
        kpis = compute_cohort_kpis(orders)
        assert kpis["total_customers"] > 0


class TestPartialMonthMetrics:
    """Tests for partial last month detection in compute_revenue_kpis."""

    def _make_full_month_orders(self, year, month, days_count, daily_amount=1000.0):
        rows = []
        for i in range(days_count):
            d = pd.Timestamp(year, month, 1) + pd.Timedelta(days=i)
            rows.append(
                {
                    "order_id": f"O-{year}{month:02d}-{i}",
                    "order_date": d,
                    "customer_id": f"C-{i}",
                    "amount": daily_amount,
                }
            )
        return rows

    def test_detects_partial_last_month(self):
        """3 days in January should be flagged as partial."""
        rows = self._make_full_month_orders(2025, 11, 30)
        rows += self._make_full_month_orders(2025, 12, 31)
        # Only 3 days in Jan
        for i in range(3):
            d = pd.Timestamp("2026-01-01") + pd.Timedelta(days=i)
            rows.append(
                {
                    "order_id": f"O-jan-{i}",
                    "order_date": d,
                    "customer_id": f"C-jan-{i}",
                    "amount": 100.0,
                }
            )
        df = pd.DataFrame(rows)
        df["order_date"] = pd.to_datetime(df["order_date"])
        kpis = compute_revenue_kpis(df)
        assert kpis["partial_last_month"] is True
        assert kpis["partial_last_month_days"] == 3
        assert kpis["partial_last_month_label"] == "2026-01"

    def test_full_month_not_partial(self):
        """A full month should not be flagged as partial."""
        rows = self._make_full_month_orders(2025, 11, 30)
        rows += self._make_full_month_orders(2025, 12, 31)
        df = pd.DataFrame(rows)
        df["order_date"] = pd.to_datetime(df["order_date"])
        kpis = compute_revenue_kpis(df)
        assert kpis["partial_last_month"] is False

    def test_mom_uses_complete_months(self):
        """MoM should be computed from complete months when last is partial."""
        rows = self._make_full_month_orders(2025, 11, 30, daily_amount=1000.0)
        rows += self._make_full_month_orders(2025, 12, 31, daily_amount=1100.0)
        # 3 days in Jan (partial)
        for i in range(3):
            d = pd.Timestamp("2026-01-01") + pd.Timedelta(days=i)
            rows.append(
                {
                    "order_id": f"O-jan-{i}",
                    "order_date": d,
                    "customer_id": f"C-jan-{i}",
                    "amount": 50.0,
                }
            )
        df = pd.DataFrame(rows)
        df["order_date"] = pd.to_datetime(df["order_date"])
        kpis = compute_revenue_kpis(df)
        # MoM should be Dec vs Nov (~10% growth), not Jan(150) vs Dec(34100)
        mom = kpis["mom_growth_latest"]
        assert mom > 0, "MoM should be positive (Dec > Nov)"
        assert mom < 0.5, f"MoM {mom:.1%} is too high, likely comparing wrong months"


# ---------------------------------------------------------------------------
# Order grain: files with one row per line item must not inflate order counts
# ---------------------------------------------------------------------------


def _line_items(rows):
    """rows: (order_id, date, customer_id, sku, amount, discount)."""
    df = pd.DataFrame(rows, columns=["order_id", "order_date", "customer_id", "sku", "amount", "discount"])
    df["order_date"] = pd.to_datetime(df["order_date"])
    return df


@pytest.fixture
def line_items():
    return _line_items(
        [
            # Customer A: a 3-line order, then a 1-line order 30 days later
            ("O1", "2025-01-01", "A", "S1", 10.0, 0.0),
            ("O1", "2025-01-01", "A", "S2", 20.0, 5.0),
            ("O1", "2025-01-01", "A", "S3", 30.0, 0.0),
            ("O2", "2025-01-31", "A", "S1", 10.0, 0.0),
            # Customer B: a single 2-line order (never came back)
            ("O3", "2025-01-10", "B", "S1", 10.0, 0.0),
            ("O3", "2025-01-10", "B", "S1", 10.0, 0.0),
            # Customer C: three single-line orders, 10 and 20 days apart
            ("O4", "2025-02-01", "C", "S2", 20.0, 0.0),
            ("O5", "2025-02-11", "C", "S2", 20.0, 2.0),
            ("O6", "2025-03-03", "C", "S3", 30.0, 0.0),
        ]
    )


def _reference_interval(order_rows: pd.DataFrame) -> float:
    """Per-customer Python loop over one row per order: mean gap between calendar dates."""
    per_customer = order_rows.groupby("customer_id")["order_date"].apply(
        lambda s: s.dt.normalize().sort_values().diff().dt.days.mean()
    )
    return float(per_customer.mean())


class TestOrderGrain:
    def test_order_level_one_row_per_order(self, line_items):
        from claude_ecom.metrics import order_level

        ol = order_level(line_items)
        assert len(ol) == 6
        assert set(ol.columns) == {"customer_id", "order_id", "order_date"}

    def test_purchase_interval_ignores_line_items(self, line_items):
        # A: 30 days. C: mean(10, 20) = 15. B has one order and is excluded.
        # Row-level diffing would have given A (0+0+30)/3 = 10 and B 0.
        kpis = compute_cohort_kpis(line_items)
        assert kpis["avg_purchase_interval_days"] == pytest.approx((30 + 15) / 2)

    def test_purchase_interval_same_for_line_and_order_files(self, line_items):
        collapsed = line_items.groupby(["order_id", "customer_id", "order_date"], as_index=False)["amount"].sum()
        a = compute_cohort_kpis(line_items)
        b = compute_cohort_kpis(collapsed)
        assert a == pytest.approx(b)

    def test_purchase_interval_nan_without_repeat_orders(self):
        df = _line_items([("O1", "2025-01-01", "A", "S1", 10.0, 0.0), ("O1", "2025-01-01", "A", "S2", 10.0, 0.0)])
        kpis = compute_cohort_kpis(df)
        assert kpis["avg_purchase_interval_days"] != kpis["avg_purchase_interval_days"]  # NaN
        assert kpis["repeat_purchase_rate"] == 0.0

    def test_purchase_interval_matches_reference_on_order_level_data(self):
        import numpy as np

        rng = np.random.default_rng(0)
        n = 3000
        df = pd.DataFrame(
            {
                "order_id": np.arange(n),
                "order_date": pd.Timestamp("2024-01-01") + pd.to_timedelta(rng.integers(0, 500 * 86400, n), unit="s"),
                "customer_id": rng.integers(0, 700, n),
                "amount": 1.0,
            }
        )
        assert compute_cohort_kpis(df)["avg_purchase_interval_days"] == pytest.approx(_reference_interval(df))

    def test_cohort_kpis_on_fixture_unchanged(self, orders):
        # sample_orders.csv is one row per order, so the order-level fix must not move it
        kpis = compute_cohort_kpis(orders)
        assert kpis["avg_purchase_interval_days"] == pytest.approx(_reference_interval(orders))
        assert kpis["repeat_purchase_rate"] == pytest.approx(0.96)

    def test_revenue_kpis_count_orders_not_rows(self, line_items):
        kpis = compute_revenue_kpis(line_items)
        assert kpis["total_orders"] == 6
        assert kpis["aov"] == pytest.approx(line_items["amount"].sum() / 6)
        assert sum(kpis["monthly_orders"].values()) == 6

    def test_multi_item_rate_counts_distinct_products(self, line_items):
        from claude_ecom.metrics import compute_product_kpis

        products = pd.DataFrame({"product_id": ["S1", "S2", "S3"]})
        kpis = compute_product_kpis(line_items, products)
        # Only O1 has 2+ distinct products; O3 is the same SKU on two rows
        assert kpis["multi_item_order_rate"] == pytest.approx(1 / 6)

    def test_discounted_order_ratio_is_per_order(self, line_items):
        from claude_ecom.pricing import discount_dependency

        dd = discount_dependency(line_items)
        # O1 (one discounted line of three) and O5 -> 2 of 6 orders; row-level would say 2 of 9
        assert dd.discounted_order_ratio == pytest.approx(2 / 6)


# ---------------------------------------------------------------------------
# Vectorised implementations vs straightforward reference implementations
# ---------------------------------------------------------------------------


@pytest.fixture(scope="module")
def baskets():
    """~4k orders / ~10k line items with string SKUs, repeat customers and discounts."""
    import numpy as np

    rng = np.random.default_rng(42)
    n_orders = 4000
    n_lines = rng.choice([1, 1, 2, 2, 3, 5], n_orders)
    oid = np.repeat(np.arange(n_orders), n_lines)
    theme = np.repeat(rng.integers(0, 6, n_orders), n_lines)
    sku = np.where(rng.random(len(oid)) < 0.7, theme * 5 + rng.integers(0, 5, len(oid)), rng.integers(0, 60, len(oid)))
    ts = pd.Timestamp("2024-03-01") + pd.to_timedelta(rng.integers(0, 600 * 86400, n_orders), unit="s")
    return pd.DataFrame(
        {
            "order_id": [f"ORD-{i:05d}" for i in oid],
            "order_date": np.repeat(ts.values, n_lines),
            "customer_id": [f"c{c:04d}" for c in np.repeat(rng.integers(0, 900, n_orders), n_lines)],
            "sku": [f"SKU-{s:02d}" for s in sku],
            "category": [f"CAT-{s % 4}" for s in sku],
            "amount": rng.gamma(2, 30, len(oid)).round(2),
            "discount": np.where(rng.random(len(oid)) < 0.25, 3.0, 0.0),
            "cost": rng.gamma(2, 14, len(oid)).round(2),
        }
    )


def _reference_pairs(orders: pd.DataFrame, min_support: float) -> pd.DataFrame:
    from collections import Counter
    from itertools import combinations

    basket = orders.groupby("order_id")["sku"].apply(set)
    n_orders = len(basket)
    min_count = max(2, int(n_orders * min_support))
    item_counts, pair_counts = Counter(), Counter()
    for items in basket:
        item_counts.update(items)
        pair_counts.update(combinations(sorted(items), 2))
    rows = [
        {
            "product_a": a,
            "product_b": b,
            "support": c / n_orders,
            "lift": (c / n_orders) / ((item_counts[a] / n_orders) * (item_counts[b] / n_orders)),
            "count": c,
        }
        for (a, b), c in pair_counts.items()
        if c >= min_count
    ]
    return pd.DataFrame(rows, columns=["product_a", "product_b", "support", "lift", "count"])


def _sorted_pairs(df: pd.DataFrame) -> pd.DataFrame:
    return df.sort_values(["product_a", "product_b"]).reset_index(drop=True)


class TestCrossSellMatrix:
    @pytest.mark.parametrize("min_support", [0.00001, 0.002, 0.01])
    def test_matches_reference(self, baskets, min_support):
        from claude_ecom.product import cross_sell_matrix

        got = cross_sell_matrix(baskets, min_support)
        want = _reference_pairs(baskets, min_support)
        assert len(got) == len(want)
        pd.testing.assert_frame_equal(_sorted_pairs(got), _sorted_pairs(want), check_dtype=False)

    def test_sorted_by_lift_and_pairs_ordered(self, baskets):
        from claude_ecom.product import cross_sell_matrix

        got = cross_sell_matrix(baskets, 0.002)
        assert len(got) > 0
        assert got["lift"].is_monotonic_decreasing
        assert (got["product_a"] < got["product_b"]).all()

    def test_chunking_does_not_change_result(self, baskets, monkeypatch):
        from claude_ecom import product

        want = product.cross_sell_matrix(baskets, 0.002)
        monkeypatch.setattr(product, "_PAIR_CHUNK", 5)
        pd.testing.assert_frame_equal(product.cross_sell_matrix(baskets, 0.002), want)

    def test_repeated_line_counts_once_per_order(self):
        from claude_ecom.product import cross_sell_matrix

        rows = []
        for i in range(4):
            rows += [(f"O{i}", "A"), (f"O{i}", "A"), (f"O{i}", "B")]
        rows += [("O9", "A")]
        df = pd.DataFrame(rows, columns=["order_id", "sku"])
        got = cross_sell_matrix(df, 0.01)
        assert got[["product_a", "product_b", "count"]].values.tolist() == [["A", "B", 4]]
        assert got["support"].iloc[0] == pytest.approx(4 / 5)
        assert got["lift"].iloc[0] == pytest.approx((4 / 5) / ((5 / 5) * (4 / 5)))

    def test_numeric_and_missing_skus(self):
        from claude_ecom.product import cross_sell_matrix

        df = pd.DataFrame(
            {
                "order_id": ["O1", "O1", "O2", "O2", "O3", "O3", "O4"],
                "sku": [101, 202, 101, 202, 101, None, 303],
            }
        )
        got = cross_sell_matrix(df, 0.01)
        assert len(got) == 1
        assert {str(got["product_a"].iloc[0])[:3], str(got["product_b"].iloc[0])[:3]} == {"101", "202"}
        assert got["count"].iloc[0] == 2
        assert got["support"].iloc[0] == pytest.approx(2 / 4)  # all 4 orders are the denominator

    def test_no_pairs_returns_empty_frame_with_columns(self):
        from claude_ecom.product import cross_sell_matrix

        df = pd.DataFrame({"order_id": ["O1", "O2"], "sku": ["A", "B"]})
        got = cross_sell_matrix(df)
        assert len(got) == 0
        assert list(got.columns) == ["product_a", "product_b", "support", "lift", "count"]
        assert len(got[got["lift"] > 2.0]) == 0  # how review_engine consumes it


class TestProductLifecycle:
    @staticmethod
    def _reference(orders: pd.DataFrame, data_range=None) -> pd.DataFrame:
        """Per-product loop: complete months only, revenue per day, least-squares slope of the last three."""
        import numpy as np

        o = orders.copy()
        o["month"] = o["order_date"].dt.to_period("M")
        first, last = data_range or (o["order_date"].min().date(), o["order_date"].max().date())
        monthly = o.groupby(["sku", "month"])["amount"].sum().reset_index().sort_values("month")
        rows = []
        for sku, grp in monthly.groupby("sku"):
            whole = grp[[m.start_time.date() >= first and m.end_time.date() <= last for m in grp["month"]]]
            per_day = (whole["amount"] / [m.days_in_month for m in whole["month"]]).values
            recent = per_day[-3:]
            if len(recent) == 0:
                stage = None
            elif len(recent) < 2:
                stage = "Launch"
            else:
                rel = np.polyfit(range(len(recent)), recent, 1)[0] / recent.mean() if recent.mean() else 0
                stage = "Growth" if rel > 0.10 else ("Decline" if rel < -0.10 else "Mature")
            rows.append(
                {
                    "sku": sku,
                    "total_revenue": float(grp["amount"].sum()),
                    "months_active": int(grp["month"].nunique()),
                    "lifecycle_stage": stage,
                }
            )
        return pd.DataFrame(rows)

    def test_matches_reference(self, baskets):
        from claude_ecom.product import product_lifecycle

        pd.testing.assert_frame_equal(product_lifecycle(baskets), self._reference(baskets), check_dtype=False)

    def test_matches_reference_on_fixture(self, orders):
        from claude_ecom.product import product_lifecycle

        pd.testing.assert_frame_equal(product_lifecycle(orders), self._reference(orders), check_dtype=False)

    def test_stages(self):
        from claude_ecom.product import product_lifecycle

        def rows(sku, amounts, start="2025-01-15"):
            dates = pd.date_range(start, periods=len(amounts), freq="MS") + pd.Timedelta(days=3)
            return [
                {"order_id": f"{sku}-{i}", "order_date": d, "sku": sku, "amount": a}
                for i, (d, a) in enumerate(zip(dates, amounts))
            ]

        df = pd.DataFrame(
            rows("launch", [100])
            + rows("growth", [50, 100, 100, 200])  # last three: 100, 100, 200
            + rows("decline", [300, 200, 100])
            + rows("mature", [100, 104, 101])
            + rows("two", [100, 150])
        )
        # The export covers February to May in full; the orders fall on the 4th of each month.
        got = product_lifecycle(df, data_range=(date(2025, 2, 1), date(2025, 5, 31))).set_index("sku")
        assert got["lifecycle_stage"].to_dict() == {
            "launch": "Launch",
            "growth": "Growth",
            "decline": "Decline",
            "mature": "Mature",
            "two": "Growth",
        }
        assert got.loc["growth", "months_active"] == 4
        assert got.loc["growth", "total_revenue"] == pytest.approx(450.0)

    def test_flat_sales_with_unfinished_last_month_is_not_decline(self):
        """Regression (steady.csv): flat daily sales ending 10 March gave 'Decline-stage products: 100.0%'."""
        from claude_ecom.product import product_lifecycle
        from claude_ecom.review_engine import build_review_data

        days = pd.date_range("2025-01-01", "2025-03-10", freq="D")
        df = pd.DataFrame(
            {
                "order_id": [f"O{i}-{p}" for i in range(len(days)) for p in range(3)],
                "order_date": [d for d in days for _ in range(3)],
                "customer_id": [f"C{(i * 3 + p) % 90}" for i in range(len(days)) for p in range(3)],
                "amount": 10.0,
                "product_name": [f"P{p}" for _ in days for p in range(3)],
            }
        )
        stages = product_lifecycle(df)["lifecycle_stage"]
        # Only January and February are complete; per day they are equal (31 vs 28 days would read -9.7%).
        assert set(stages) == {"Mature"}
        check = {c["id"]: c for c in build_review_data(df)["health"]["checks"]}["lifecycle_stage_distribution"]
        assert check["result"] == "pass"
        assert check["value"] == 0.0
        assert "revenue per day" in check["message"]

    def test_partial_month_only_products_have_no_stage(self):
        from claude_ecom.product import product_lifecycle

        df = pd.DataFrame(
            {
                "order_id": ["a", "b", "c"],
                "order_date": pd.to_datetime(["2025-01-01", "2025-01-31", "2025-02-05"]),
                "sku": ["A", "A", "NEW"],
                "amount": 10.0,
            }
        )
        got = product_lifecycle(df).set_index("sku")["lifecycle_stage"].to_dict()
        assert got == {"A": "Launch", "NEW": None}

    def test_check_is_na_with_fewer_than_two_complete_months(self):
        from claude_ecom.review_engine import build_review_data

        df = pd.DataFrame(
            {
                "order_id": [f"O{i}" for i in range(45)],
                "order_date": pd.date_range("2025-01-01", periods=45, freq="D"),
                "customer_id": [f"C{i}" for i in range(45)],
                "amount": 10.0,
                "sku": ["A", "B", "C"] * 15,
            }
        )
        check = {c["id"]: c for c in build_review_data(df)["health"]["checks"]}["lifecycle_stage_distribution"]
        assert check["result"] == "na"
        assert "1 complete calendar month" in check["message"]


class TestRFMSegmentation:
    @staticmethod
    def _reference_label(r, f):
        if r >= 4 and f >= 4:
            return "Champions"
        if r >= 3 and f >= 3:
            return "Loyal"
        if r >= 4 and f <= 2:
            return "New Customers"
        if r <= 2 and f >= 3:
            return "At Risk"
        if r <= 2 and f <= 2:
            return "Lost"
        return "Potential"

    def test_recency_frequency_monetary(self, baskets):
        from claude_ecom.cohort import rfm_segmentation

        rfm = rfm_segmentation(baskets).set_index("customer_id")
        now = baskets["order_date"].max().normalize()
        by_cust = baskets.groupby("customer_id")
        want_recency = by_cust["order_date"].apply(lambda s: (now - s.max().normalize()).days)  # calendar days
        assert (rfm["recency_days"] == want_recency.reindex(rfm.index)).all()
        assert (rfm["frequency"] == by_cust["order_id"].nunique().reindex(rfm.index)).all()  # orders, not rows
        assert rfm["monetary"].sum() == pytest.approx(baskets["amount"].sum())

    def test_segment_labels_follow_rules(self, baskets):
        from claude_ecom.cohort import rfm_segmentation

        rfm = rfm_segmentation(baskets)
        want = [self._reference_label(r, f) for r, f in zip(rfm["r_score"], rfm["f_score"])]
        assert rfm["segment"].tolist() == want
        assert set(rfm["segment"]) >= {"Champions", "Lost", "At Risk"}
        assert list(rfm.columns[:4]) == ["customer_id", "recency_days", "frequency", "monetary"]

    def test_scores_are_tie_safe_and_monotonic(self, baskets):
        from claude_ecom.cohort import rfm_segmentation

        rfm = rfm_segmentation(baskets)
        # Same order count -> same frequency score; one order -> the lowest score.
        assert (rfm.groupby("frequency")["f_score"].nunique() == 1).all()
        assert (rfm.loc[rfm["frequency"] == 1, "f_score"] == 1).all()
        assert (rfm["f_score"] == rfm["frequency"].clip(upper=5)).all()
        # Same recency -> same score, and a longer silence never scores higher.
        assert (rfm.groupby("recency_days")["r_score"].nunique() == 1).all()
        by_recency = rfm.sort_values("recency_days")["r_score"]
        assert by_recency.is_monotonic_decreasing
        assert set(rfm["r_score"]) == {1, 2, 3, 4, 5}
        assert (rfm.groupby("monetary")["m_score"].nunique() == 1).all()

    def test_recency_bands_follow_the_typical_interval(self, baskets):
        from claude_ecom.cohort import RECENCY_BANDS, rfm_segmentation, typical_purchase_interval

        rfm = rfm_segmentation(baskets)
        interval, n = typical_purchase_interval(baskets)
        assert n >= 10 and rfm.attrs["interval_basis"] == "data"
        assert rfm.attrs["typical_interval_days"] == pytest.approx(max(interval, 7.0))
        x = rfm["recency_days"] / rfm.attrs["typical_interval_days"]
        want = [
            5
            if v < RECENCY_BANDS[0]
            else 4
            if v < RECENCY_BANDS[1]
            else 3
            if v < RECENCY_BANDS[2]
            else 2
            if v < RECENCY_BANDS[3]
            else 1
            for v in x
        ]
        assert rfm["r_score"].tolist() == want

    def test_one_time_buyers_are_never_champions_or_loyal(self):
        """Regression (realistic.csv): rank(method='first') made 146 one-time buyers Champions or Loyal."""
        from claude_ecom.cohort import rfm_segmentation

        rows = []
        for i in range(70):  # one-time buyers, all on the last day
            rows.append((f"S{i}", "2025-06-30", f"one{i}"))
        for i in range(30):  # repeat buyers every 30 days
            rows += [
                (f"R{i}-{k}", str((pd.Timestamp("2025-06-30") - pd.Timedelta(days=30 * k)).date()), f"rep{i}")
                for k in range(2)
            ]
        df = pd.DataFrame(rows, columns=["order_id", "order_date", "customer_id"]).assign(amount=50.0)
        df["order_date"] = pd.to_datetime(df["order_date"])
        rfm = rfm_segmentation(df).set_index("customer_id")
        one_time = rfm[rfm["frequency"] == 1]
        assert set(one_time["f_score"]) == {1}
        assert not one_time["segment"].isin(["Champions", "Loyal"]).any()

    def test_long_inactive_customers_are_at_risk_or_lost(self):
        """Regression (rfm.csv): customers silent for 300-354 days scored recency 5 or 3; lost share read 0%."""
        from claude_ecom.cohort import rfm_segmentation

        rows = []
        for i in range(45):  # two orders 200 days apart, the second on the last day
            rows += [(f"A{i}a", "2024-12-12", f"A{i}"), (f"A{i}b", "2025-06-30", f"A{i}")]
        for i in range(55):  # one order 300 to 354 days before the last day
            rows.append((f"L{i}", str((pd.Timestamp("2025-06-30") - pd.Timedelta(days=300 + i)).date()), f"L{i}"))
        df = pd.DataFrame(rows, columns=["order_id", "order_date", "customer_id"]).assign(amount=50.0)
        df["order_date"] = pd.to_datetime(df["order_date"])
        rfm = rfm_segmentation(df).set_index("customer_id")
        assert rfm.attrs["typical_interval_days"] == 200.0
        lapsed = rfm[rfm.index.str.startswith("L")]
        assert (lapsed["r_score"] <= 2).all()
        assert set(lapsed["segment"]) == {"Lost"}
        assert set(rfm.loc[rfm.index.str.startswith("A"), "r_score"]) == {5}

    def test_default_interval_when_too_few_repeat_customers(self):
        from claude_ecom.cohort import DEFAULT_INTERVAL_DAYS, rfm_segmentation

        df = pd.DataFrame(
            {
                "order_id": ["a", "b", "c"],
                "order_date": pd.to_datetime(["2025-01-01", "2025-01-20", "2025-03-01"]),
                "customer_id": ["x", "x", "y"],
                "amount": 10.0,
            }
        )
        rfm = rfm_segmentation(df)
        assert rfm.attrs["interval_basis"] == "default"
        assert rfm.attrs["typical_interval_days"] == DEFAULT_INTERVAL_DAYS


class TestPricingVectorised:
    def test_monthly_discount_rates(self, baskets):
        from claude_ecom.pricing import discount_dependency

        dd = discount_dependency(baskets)
        o = baskets.assign(month=baskets["order_date"].dt.to_period("M"))
        want = {str(m): g["discount"].sum() / (g["amount"] + g["discount"]).sum() for m, g in o.groupby("month")}
        assert dd.monthly_discount_rates == pytest.approx(want)
        assert dd.avg_discount_rate == pytest.approx(o["discount"].sum() / (o["amount"] + o["discount"]).sum())
        assert dd.discounted_order_ratio == pytest.approx((o.groupby("order_id")["discount"].max() > 0).mean())

    def test_margin_by_category(self):
        from claude_ecom.pricing import margin_analysis

        df = pd.DataFrame(
            {
                "category": ["a", "a", "b", "c"],
                "amount": [100.0, 100.0, 50.0, 0.0],
                "cost": [60.0, 40.0, 80.0, 5.0],
            }
        )
        ma = margin_analysis(df)
        assert ma.margin_by_category == pytest.approx({"a": 0.5, "b": -0.6, "c": 0.0})
        assert ma.negative_margin_categories == ["b"]
        assert ma.overall_margin == pytest.approx((250 - 185) / 250)

    def test_abc_ranks(self):
        from claude_ecom.product import abc_analysis

        df = pd.DataFrame({"sku": ["a", "b", "c", "d"], "amount": [70.0, 15.0, 10.0, 5.0]})
        got = abc_analysis(df).set_index("sku")["abc_rank"].to_dict()
        # cumulative shares: 0.70, 0.85, 0.95, 1.00
        assert got == {"a": "A", "b": "A", "c": "B", "d": "C"}

    @pytest.mark.parametrize("largest", [80.0, 85.0])
    def test_abc_includes_product_that_reaches_or_crosses_80_percent(self, largest):
        from claude_ecom.product import abc_analysis

        df = pd.DataFrame({"sku": ["a", "b", "c"], "amount": [largest, 95 - largest, 5.0]})
        assert abc_analysis(df).set_index("sku")["abc_rank"].to_dict() == {"a": "A", "b": "B", "c": "C"}


def _daily_discount_orders(months_and_rates, year=2025):
    """One order a day of 100 net in each listed month, discounted at the given rate of gross."""
    frames = []
    for month, rate in months_and_rates:
        days = pd.date_range(f"{year}-{month:02d}-01", periods=pd.Period(f"{year}-{month:02d}").days_in_month)
        gross = 100.0 / (1 - rate)
        frames.append(
            pd.DataFrame(
                {
                    "order_id": [f"O{month}-{i}" for i in range(len(days))],
                    "order_date": days,
                    "customer_id": [f"c{i}" for i in range(len(days))],
                    "amount": 100.0,
                    "discount": round(gross - 100.0, 2),
                }
            )
        )
    return pd.concat(frames, ignore_index=True)


class TestDiscountDependency:
    """Items 7 and 10: what counts as a discounted order, and how the trend is fitted."""

    def test_currency_unit_comes_from_the_data(self):
        from claude_ecom.pricing import currency_unit

        assert currency_unit(pd.Series([1200.0, 980.0, 15000.0])) == 1.0  # whole units, e.g. yen
        assert currency_unit(pd.Series([12.5, 9.99, 0.1 + 0.2])) == 0.01  # float residue ignored
        assert currency_unit(pd.Series([1.234, 2.0])) == 0.001
        assert currency_unit(pd.Series([0.0, 0.0])) == 1.0

    def test_float_residue_is_not_a_discount(self):
        """Regression: a summed discount of 1e-12 counted the order as discounted."""
        from claude_ecom.pricing import discount_dependency

        df = pd.DataFrame(
            {
                "order_id": ["A", "A", "B", "C"],
                "order_date": pd.to_datetime(["2025-01-05"] * 4),
                "amount": [10.0, 20.0, 30.0, 40.0],
                "discount": [0.1 + 0.2 - 0.3, 0.0, 0.01, 0.0],  # A sums to 5.6e-17
            }
        )
        dd = discount_dependency(df)
        assert dd.currency_unit == 0.01
        assert dd.discounted_order_ratio == pytest.approx(1 / 3)  # B only

    def test_yen_store_unit_is_read_from_order_totals(self):
        """An order discount of 100 yen spread over three lines has cents per line, but the store has none."""
        from claude_ecom.pricing import discount_dependency

        df = pd.DataFrame(
            {
                "order_id": ["A", "A", "A", "B", "C"],
                "order_date": pd.to_datetime(["2025-01-05"] * 5),
                "amount": [366.67, 366.67, 366.66, 980.0, 1500.0],
                "discount": [33.33, 33.33, 33.34, 0.0, 1e-9],  # C: float residue, not a discount
            }
        )
        dd = discount_dependency(df)
        assert dd.currency_unit == 1.0
        assert dd.discounted_order_ratio == pytest.approx(1 / 3)

    def test_trend_uses_true_month_positions(self):
        """Regression: months without sales were skipped, so Jan, Feb, Dec were fitted as three adjacent months."""
        from claude_ecom.pricing import discount_dependency

        df = _daily_discount_orders([(1, 0.0), (2, 0.0), (12, 0.03)])
        dd = discount_dependency(df)
        # On a calendar axis the slope is about 0.0028 per month (stable); adjacent it was 0.015 (increasing).
        assert dd.discount_rate_trend == "stable"
        assert dd.trend_months == ["2025-01", "2025-02", "2025-12"]

    def test_trend_excludes_partial_months(self):
        from claude_ecom.pricing import discount_dependency

        df = _daily_discount_orders([(1, 0.0), (2, 0.0), (3, 0.0), (4, 0.2)])
        df = df[df["order_date"] <= "2025-04-03"]  # three days of a heavily discounted April
        dd = discount_dependency(df)
        assert dd.trend_months == ["2025-01", "2025-02", "2025-03"]
        assert dd.discount_rate_trend == "stable"

    def test_too_few_complete_months_is_not_a_trend(self):
        from claude_ecom.pricing import discount_dependency

        df = _daily_discount_orders([(1, 0.0), (2, 0.1), (3, 0.2)])
        df = df[df["order_date"] >= "2025-01-15"]  # January is partial: two complete months
        dd = discount_dependency(df)
        assert dd.discount_rate_trend is None
        assert "only 2 complete calendar months" in dd.trend_reason

    def test_check_is_na_with_reason(self):
        from claude_ecom.metrics import compute_cohort_kpis, compute_revenue_kpis
        from claude_ecom.review_engine import _build_checks

        df = _daily_discount_orders([(1, 0.0), (2, 0.1)])
        checks = {c.check_id: c for c in _build_checks(compute_revenue_kpis(df), compute_cohort_kpis(df), df)}
        check = checks["discount_depth_trend"]
        assert check.result == "na"
        assert check.message.startswith("Discount depth trend: not evaluated, only 2 complete calendar months")


# ---------------------------------------------------------------------------
# Days to second purchase (first order -> second order, order level)
# ---------------------------------------------------------------------------


def _reference_days_to_second(orders: pd.DataFrame) -> float:
    """Per-customer Python loop: calendar days from first to second distinct order."""
    first_dates = orders.groupby(["customer_id", "order_id"])["order_date"].min()
    gaps = []
    for _, dates in first_dates.groupby(level="customer_id"):
        ordered = dates.sort_values()
        if len(ordered) >= 2:
            gaps.append((ordered.iloc[1].normalize() - ordered.iloc[0].normalize()).days)
    return float(sum(gaps) / len(gaps)) if gaps else float("nan")


class TestDaysToSecondPurchase:
    def test_line_item_grain(self, line_items):
        # A: O1 (3 lines) then O2 30 days later -> 30. C: 10 then 20 more -> 10. B never returned.
        # Row-level diffing would see A's second *row* 0 days after the first.
        kpis = compute_cohort_kpis(line_items)
        assert kpis["avg_days_to_second_purchase"] == pytest.approx((30 + 10) / 2)
        assert kpis["avg_purchase_interval_days"] == pytest.approx((30 + 15) / 2)  # still its own figure

    def test_same_for_line_and_order_files(self, line_items):
        collapsed = line_items.groupby(["order_id", "customer_id", "order_date"], as_index=False)["amount"].sum()
        assert compute_cohort_kpis(collapsed)["avg_days_to_second_purchase"] == pytest.approx(
            compute_cohort_kpis(line_items)["avg_days_to_second_purchase"]
        )

    def test_line_items_with_different_timestamps_use_earliest(self):
        # One order whose lines carry different times must not become two purchases.
        df = _line_items(
            [
                ("O1", "2025-01-01 09:00", "A", "S1", 10.0, 0.0),
                ("O1", "2025-01-03 09:00", "A", "S2", 10.0, 0.0),
                ("O2", "2025-01-21 09:00", "A", "S1", 10.0, 0.0),
            ]
        )
        assert compute_cohort_kpis(df)["avg_days_to_second_purchase"] == 20.0

    def test_nan_without_second_orders(self):
        df = _line_items([("O1", "2025-01-01", "A", "S1", 10.0, 0.0), ("O2", "2025-02-01", "B", "S1", 10.0, 0.0)])
        value = compute_cohort_kpis(df)["avg_days_to_second_purchase"]
        assert value != value  # NaN

    def test_missing_customer_ids_are_ignored(self):
        df = _line_items(
            [
                ("O1", "2025-01-01", "A", "S1", 10.0, 0.0),
                ("O2", "2025-01-08", "A", "S1", 10.0, 0.0),
                ("O3", "2025-01-02", None, "S1", 10.0, 0.0),
                ("O4", "2025-03-02", None, "S1", 10.0, 0.0),
            ]
        )
        assert compute_cohort_kpis(df)["avg_days_to_second_purchase"] == 7.0

    def test_calendar_days_not_elapsed_time(self):
        """Regression: 23:00 then 01:00 the next day was 0 days (elapsed time rounded down); it is 1 calendar day."""
        df = _line_items(
            [
                ("O1", "2025-01-01 23:00", "A", "S1", 10.0, 0.0),
                ("O2", "2025-01-02 01:00", "A", "S1", 10.0, 0.0),
                ("O3", "2025-01-05 22:00", "B", "S1", 10.0, 0.0),
                ("O4", "2025-01-08 06:00", "B", "S1", 10.0, 0.0),
            ]
        )
        kpis = compute_cohort_kpis(df)
        assert kpis["avg_days_to_second_purchase"] == pytest.approx((1 + 3) / 2)
        assert kpis["avg_purchase_interval_days"] == pytest.approx((1 + 3) / 2)  # same calendar-day rule

    def test_matches_reference_on_random_line_items(self):
        import numpy as np

        rng = np.random.default_rng(7)
        n_orders = 2000
        order_customer = rng.integers(0, 600, n_orders)
        order_ts = pd.Timestamp("2024-01-01") + pd.to_timedelta(rng.integers(0, 400 * 86400, n_orders), unit="s")
        lines = rng.integers(1, 4, n_orders)
        idx = np.repeat(np.arange(n_orders), lines)
        df = pd.DataFrame(
            {
                "order_id": idx,
                "order_date": order_ts.values[idx],
                "customer_id": order_customer[idx],
                "amount": 1.0,
            }
        )
        assert compute_cohort_kpis(df)["avg_days_to_second_purchase"] == pytest.approx(_reference_days_to_second(df))


# ---------------------------------------------------------------------------
# Free-shipping threshold: rounding scales with the order values
# ---------------------------------------------------------------------------


def _orders_with_values(values):
    return pd.DataFrame(
        {
            "order_id": [f"O{i}" for i in range(len(values))],
            "order_date": pd.date_range("2025-01-01", periods=len(values)),
            "customer_id": [f"c{i}" for i in range(len(values))],
            "amount": values,
        }
    )


class TestFreeShippingThreshold:
    def test_yen_scale_fixture_unchanged(self, orders):
        from claude_ecom.pricing import free_shipping_threshold

        # 1.2 x median 25,791.5 = 30,949.8 -> nearest 100, as before
        fst = free_shipping_threshold(orders)
        assert fst.suggested_threshold == 30900.0
        assert fst.potential_aov_lift == pytest.approx(0.1015064485842223)

    def test_dollar_scale_gets_a_usable_threshold(self):
        from claude_ecom.pricing import free_shipping_threshold

        # Median 40 -> 1.2 x 40 = 48: the old nearest-100 rounding gave 0 (check reported "na").
        fst = free_shipping_threshold(_orders_with_values([25.0, 32.0, 38.0, 40.0, 42.0, 45.0, 60.0]))
        assert fst.suggested_threshold == 48.0
        assert fst.orders_below_threshold_pct == pytest.approx(6 / 7)
        assert fst.potential_aov_lift > 0

    @pytest.mark.parametrize(
        "raw, expected",
        [(30949.8, 30900.0), (5730.0, 5730.0), (123456.0, 123000.0), (59.8, 60.0), (130.4, 130.0), (7.4, 7.0)],
    )
    def test_rounding_steps(self, raw, expected):
        from claude_ecom.pricing import _round_threshold

        assert _round_threshold(raw) == expected

    def test_no_orders_is_zero_not_nan(self):
        from claude_ecom.pricing import free_shipping_threshold

        fst = free_shipping_threshold(_orders_with_values([]))
        assert fst.suggested_threshold == 0.0
        assert fst.current_aov == 0.0

    def test_dollar_scale_check_is_evaluated(self):
        from claude_ecom.review_engine import build_review_data

        df = _orders_with_values([25.0, 32.0, 38.0, 40.0, 42.0, 45.0, 60.0] * 10)
        check = {c["id"]: c for c in build_review_data(df)["health"]["checks"]}["free_shipping_threshold_effectiveness"]
        assert check["result"] != "na"
        assert "suggested: 48" in check["message"]
        # 40, 42 and 45 sit in [38.4, 48): 30 of 70 orders
        assert "30 orders sit up to 20% below it, 42.9% of all orders" in check["message"]


def _fs_check(values):
    from claude_ecom.review_engine import build_review_data

    df = _orders_with_values(values)
    return {c["id"]: c for c in build_review_data(df)["health"]["checks"]}["free_shipping_threshold_effectiveness"]


class TestFreeShippingBand:
    """The check reports how many orders sit just below the level and is na when too few do."""

    def test_band_count_and_share(self):
        from claude_ecom.pricing import free_shipping_threshold

        fst = free_shipping_threshold(_orders_with_values([25.0, 32.0, 38.0, 40.0, 42.0, 45.0, 60.0]))
        assert fst.orders_in_band == 3  # 40, 42, 45 in [38.4, 48)
        assert fst.orders_in_band_share == pytest.approx(3 / 7)

    def test_few_orders_in_band_is_na_not_a_score(self):
        # 3 orders in the band: before, they scored a 14.1% lift and "pass", as a thousand would.
        check = _fs_check([25.0, 32.0, 38.0, 40.0, 42.0, 45.0, 60.0])
        assert check["result"] == "na"
        assert check["value"] is None
        assert "3 orders sit up to 20% below it, 42.9% of all orders" in check["message"]
        assert "at least 10 orders and 5% of all orders are needed" in check["message"]

    def test_empty_band_is_na_not_fail(self):
        # median 125 -> level 150; nothing in [120, 150). Before: lift 0.0 and "fail".
        check = _fs_check([50.0] * 500 + [200.0] * 500)
        assert check["result"] == "na"
        assert "suggested: 150; 0 orders sit" in check["message"]

    def test_small_share_of_many_orders_is_na(self):
        # median 90 -> level 108; the 15 orders at 90 are 1.5% of 1,000: enough by count, not by share.
        check = _fs_check([50.0] * 499 + [90.0] * 15 + [200.0] * 486)
        assert check["result"] == "na"
        assert "15 orders sit up to 20% below it, 1.5% of all orders" in check["message"]

    def test_enough_orders_are_scored_with_count_in_message(self, orders):
        from claude_ecom.review_engine import build_review_data

        check = {c["id"]: c for c in build_review_data(orders)["health"]["checks"]}[
            "free_shipping_threshold_effectiveness"
        ]
        assert check["result"] == "pass"
        assert check["value"] == pytest.approx(0.1015064485842223)
        assert "(suggested: 30,900; 53 orders sit up to 20% below it, 10.6% of all orders)" in check["message"]
