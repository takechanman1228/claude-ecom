"""Product analysis — ABC classification, cross-sell, lifecycle.

Product revenue includes ledger adjustments with a product key.
Purchase-based metrics use the original basket.
"""

from __future__ import annotations

from datetime import date

import numpy as np
import pandas as pd

from .metrics import ROW_TYPE_COLUMN, drop_adjustments, product_revenue_rows
from .periods import complete_month_span, data_date_range, days_in_month, month_index


def abc_analysis(orders: pd.DataFrame, metric: str = "revenue") -> pd.DataFrame:
    """Classify products into A/B/C tiers by cumulative revenue share.

    Classify by the cumulative share before each product. The product
    that reaches or crosses a cutoff belongs to the tier it completes.
    """
    orders = product_revenue_rows(orders) if metric == "revenue" else drop_adjustments(orders)
    key = "sku" if "sku" in orders.columns else "product_name"
    if metric == "revenue":
        prod = orders.groupby(key)["amount"].sum().sort_values(ascending=False)
    else:
        prod = orders.groupby(key).size().sort_values(ascending=False)

    prod = prod.reset_index()
    prod.columns = [key, metric]
    total = prod[metric].sum()
    if ROW_TYPE_COLUMN in orders and (total <= 0 or (prod[metric] < 0).any()):
        return prod.assign(cumulative_share=np.nan, abc_rank=None, revenue_share=np.nan)
    prod["cumulative_share"] = prod[metric].cumsum() / total

    share = prod["cumulative_share"].shift(fill_value=0)
    prod["abc_rank"] = np.select([share < 0.80, share < 0.95], ["A", "B"], default="C")
    prod["revenue_share"] = prod[metric] / total
    return prod


_PAIR_COLUMNS = ["product_a", "product_b", "support", "lift", "count"]
_PAIR_CHUNK = 4_000_000  # max candidate pairs materialised at once


def cross_sell_matrix(orders: pd.DataFrame, min_support: float = 0.01) -> pd.DataFrame:
    """Find co-purchased product pairs.

    Returns a DataFrame with columns: product_a, product_b, support, lift,
    count — one row per pair bought together in at least
    ``max(2, min_support * orders)`` orders, sorted by lift (highest first).

    * ``support`` = share of all orders containing both products.
    * ``lift`` = support / (share with a * share with b); > 1 means bought
      together more often than chance.

    Products are compared by their text form (so numeric SKUs work), each
    product counts once per order however many rows it occupies, and
    ``product_a`` sorts before ``product_b``.
    """
    orders = drop_adjustments(orders)
    key = "sku" if "sku" in orders.columns else "product_name"
    empty = pd.DataFrame(columns=_PAIR_COLUMNS)

    n_orders = int(orders["order_id"].nunique())
    if n_orders == 0:
        return empty
    min_count = max(2, int(n_orders * min_support))

    # One row per (order, product)
    lines = orders[["order_id", key]].dropna()
    lines = lines.assign(**{key: lines[key].astype(str)}).drop_duplicates()
    if lines.empty:
        return empty

    item_codes, items = pd.factorize(lines[key], sort=True)  # codes follow text order
    item_counts = np.bincount(item_codes, minlength=len(items))

    # A pair can only reach min_count if both of its products do, so drop rare
    # products before pairing (exact, and it bounds the work on long-tail catalogs).
    keep = item_counts[item_codes] >= min_count
    order_codes = pd.factorize(lines["order_id"])[0][keep]
    item_codes = item_codes[keep]
    n = len(item_codes)
    if n < 2:
        return empty

    idx = np.lexsort((item_codes, order_codes))
    order_codes, item_codes = order_codes[idx], item_codes[idx]

    # For row i, pair it with every later row of the same order.
    starts = np.flatnonzero(np.r_[True, order_codes[1:] != order_codes[:-1]])
    sizes = np.diff(np.r_[starts, n])
    later = np.repeat(starts + sizes, sizes) - np.arange(n) - 1
    cum = np.cumsum(later)
    if cum[-1] == 0:
        return empty

    n_items = np.int64(len(items))
    codes_parts, counts_parts = [], []
    i0 = 0
    while i0 < n:
        done = cum[i0 - 1] if i0 else 0
        i1 = max(i0 + 1, int(np.searchsorted(cum, done + _PAIR_CHUNK, side="right")))
        cnt = later[i0:i1]
        total = int(cnt.sum())
        if total:
            left = np.repeat(np.arange(i0, i1), cnt)
            right = left + 1 + np.arange(total) - np.repeat(np.cumsum(cnt) - cnt, cnt)
            pair_code = item_codes[left].astype(np.int64) * n_items + item_codes[right]
            u, c = np.unique(pair_code, return_counts=True)
            codes_parts.append(u)
            counts_parts.append(c)
        i1 = min(i1, n)
        i0 = i1

    pair_codes, inverse = np.unique(np.concatenate(codes_parts), return_inverse=True)
    pair_counts = np.bincount(inverse, weights=np.concatenate(counts_parts)).astype(np.int64)

    frequent = pair_counts >= min_count
    pair_codes, pair_counts = pair_codes[frequent], pair_counts[frequent]
    if len(pair_codes) == 0:
        return empty

    a, b = pair_codes // n_items, pair_codes % n_items
    support = pair_counts / n_orders
    pa = item_counts[a] / n_orders
    pb = item_counts[b] / n_orders
    df = pd.DataFrame(
        {
            "product_a": np.asarray(items)[a],
            "product_b": np.asarray(items)[b],
            "support": support,
            "lift": support / (pa * pb),
            "count": pair_counts,
        }
    )
    return df.sort_values(["lift", "product_a", "product_b"], ascending=[False, True, True]).reset_index(drop=True)


def product_lifecycle(
    orders: pd.DataFrame,
    products: pd.DataFrame | None = None,
    *,
    data_range: tuple[date, date] | None = None,
) -> pd.DataFrame:
    """Assign lifecycle stage (Launch / Growth / Mature / Decline) per product.

    Only calendar months that lie wholly inside *data_range* (default: first
    to last order date) are used, and each month's revenue is taken as an
    average per day over its calendar days. A month cut short by the start
    or end of the data would otherwise look like a collapse or a launch, and
    a 28-day February like a 10% fall.

    Looks at the product's last three complete months *with sales*: the
    least-squares slope of revenue per day relative to its mean decides the
    stage (> +10% per month = Growth, < -10% = Decline, otherwise Mature).
    A falling slope still indicates Decline on a nonpositive mean. Other
    slopes on that base have no stage (``None``). Products with a
    single complete month of positive sales are Launch. Products that sold
    only in partial months have no stage. ``total_revenue`` and
    ``months_active`` count every month with sales.
    """
    orders = product_revenue_rows(orders)
    key = "sku" if "sku" in orders.columns else "product_name"
    columns = [key, "total_revenue", "months_active", "lifecycle_stage"]

    # Month index as an integer (year * 12 + month - 1): cheap, timezone-safe, sortable.
    month_idx = month_index(orders["order_date"].dt.year, orders["order_date"].dt.month)
    monthly = orders["amount"].groupby([orders[key], month_idx.rename("month")]).sum().reset_index()  # key, month order
    if monthly.empty:
        return pd.DataFrame(columns=columns)

    by_product = monthly.groupby(key)["amount"]
    totals = by_product.agg(total_revenue="sum", months_active="size")

    if data_range is None:
        data_range = data_date_range(orders)
    span = complete_month_span(*data_range) if data_range else None
    if span is None:
        complete = monthly.iloc[0:0]
    else:
        complete = monthly[(monthly["month"] >= span[0]) & (monthly["month"] <= span[1])]
    month_days = {int(m): days_in_month(int(m)) for m in complete["month"].unique()}
    rate = complete["amount"] / complete["month"].map(month_days)

    recent_rows = complete.groupby(key).cumcount(ascending=False) < 3
    recent = rate[recent_rows].groupby(complete.loc[recent_rows, key])
    k = recent.size()
    mean = recent.mean()
    # Least-squares slope through 2 or 3 equally spaced points is (last - first) / (k - 1).
    slope = (recent.last() - recent.first()) / (k - 1).where(k > 1)
    positive_mean = mean > 0
    rel_slope = slope / mean.where(positive_mean)
    falling = ~positive_mean & np.isfinite(slope) & (slope < 0)
    unstaged = ~positive_mean & ~falling

    stage = pd.Series(
        np.select(
            [unstaged, k < 2, rel_slope > 0.10, (rel_slope < -0.10) | falling],
            [None, "Launch", "Growth", "Decline"],
            default="Mature",
        ),
        index=k.index,
        dtype=object,
    )
    out = totals.assign(lifecycle_stage=stage.reindex(totals.index)).reset_index()
    out["lifecycle_stage"] = out["lifecycle_stage"].astype(object).where(out["lifecycle_stage"].notna(), None)
    out["total_revenue"] = out["total_revenue"].astype(float)
    out["months_active"] = out["months_active"].astype(int)
    out.attrs["unstaged_nonpositive_mean"] = int(unstaged.sum())
    return out[columns]


def category_performance(orders: pd.DataFrame) -> pd.DataFrame:
    """Revenue and order stats by product category."""
    all_rows = orders
    orders = drop_adjustments(orders)
    if "category" not in orders.columns:
        return pd.DataFrame()
    agg = orders.groupby("category").agg(
        revenue=("amount", "sum"),
        orders=("order_id", "nunique"),
        avg_price=("amount", "mean"),
    )
    total = agg["revenue"].sum()
    if ROW_TYPE_COLUMN in orders:
        revenue = product_revenue_rows(all_rows).groupby("category")["amount"].sum()
        agg = agg.reindex(revenue.index)
        agg["revenue"] = revenue
        agg["orders"] = agg["orders"].fillna(0).astype(int)
        total = revenue.sum()
    agg["revenue_share"] = agg["revenue"] / total if total else 0
    if ROW_TYPE_COLUMN in orders and (total <= 0 or (agg["revenue"] < 0).any()):
        agg["revenue_share"] = np.nan
    return agg.sort_values("revenue", ascending=False).reset_index()
