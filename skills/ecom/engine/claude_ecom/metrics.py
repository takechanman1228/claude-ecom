"""KPI calculation engine for ecommerce datasets."""

from __future__ import annotations

import calendar
import math

import pandas as pd


def _safe_float(val: float) -> float:
    """Return NaN if val is NaN or inf, otherwise float(val)."""
    if math.isnan(val) or math.isinf(val):
        return float("nan")
    return float(val)


# The legacy flag describes separate refund and cancellation documents. Sale
# ledgers carry the same order id on purchases and later adjustments.
ADJUSTMENT_COLUMN = "is_adjustment"
ROW_TYPE_COLUMN = "row_type"

ADJUSTMENT_DEFINITION = (
    "Rows flagged is_adjustment, or inferred from negative order totals when the flag is absent. "
    "They are included in revenue, so new + returning + no-customer-id revenue + adjustments = revenue. "
    "They are not orders: orders, customers, new/returning, repeat purchase, purchase intervals, units and "
    "product analyses leave them out, and AOV is revenue before adjustments divided by orders."
)


POST_ORDER_DEFINITION = (
    "Post-order rows record refunds, returns and edits on their event dates. They are included in net revenue "
    "and product revenue, but are not orders. Customer segments, purchase metrics and AOV use purchase rows. "
    "New + returning + unknown customer revenue + adjustments equals revenue."
)


def validate_row_types(orders: pd.DataFrame) -> None:
    if ROW_TYPE_COLUMN in orders and not orders[ROW_TYPE_COLUMN].isin(("purchase", "post_order")).all():
        raise ValueError("row_type must be purchase or post_order on every row.")


def adjustment_mask(orders: pd.DataFrame) -> pd.Series:
    """True for adjustment rows (see :data:`ADJUSTMENT_COLUMN`), aligned to ``orders.index``."""
    if ROW_TYPE_COLUMN in orders:
        return orders[ROW_TYPE_COLUMN].eq("post_order")
    if ADJUSTMENT_COLUMN not in orders.columns:
        return pd.Series(False, index=orders.index)
    col = orders[ADJUSTMENT_COLUMN]
    if pd.api.types.is_bool_dtype(col):
        return col.fillna(False).astype(bool)
    if pd.api.types.is_numeric_dtype(col):
        return col.fillna(0).astype(bool)
    return col.astype(str).str.strip().str.lower().isin(("true", "1", "yes"))


def drop_adjustments(orders: pd.DataFrame) -> pd.DataFrame:
    """*orders* without adjustment rows (the same frame when there are none); ``attrs`` are kept."""
    if ROW_TYPE_COLUMN not in orders and ADJUSTMENT_COLUMN not in orders:
        return orders
    mask = adjustment_mask(orders)
    if not mask.any():
        return orders
    out = orders.loc[~mask]
    out.attrs = dict(getattr(orders, "attrs", None) or {})
    return out


def product_revenue_rows(orders: pd.DataFrame) -> pd.DataFrame:
    """Ledgers attribute post-order revenue to products; legacy documents cannot do so."""
    return orders if ROW_TYPE_COLUMN in orders else drop_adjustments(orders)


def first_purchase_orders(purchases: pd.DataFrame, *, day_column: str) -> pd.DataFrame:
    """Select one purchase per identified customer, using textual order IDs to break calendar-day ties."""
    candidates = purchases.loc[purchases["customer_id"].notna()].copy()
    candidates["_order_key"] = candidates["order_id"].astype(str)
    return candidates.sort_values([day_column, "_order_key"]).drop_duplicates("customer_id").drop(columns="_order_key")


def identified_purchase_revenue(total: float, identified: float) -> tuple[float | None, str | None]:
    """Coverage gate shared by purchasing-customer analyses."""
    if total <= 0:
        return None, "Customer identification cannot be assessed without positive purchase revenue."
    share = float(identified / total)
    if not 0 <= share <= 1:
        return None, "Negative purchase balances prevent a valid identified revenue share."
    if share < 0.5:
        return share, "Less than half of purchase revenue is linked to a customer ID."
    return share, None


def top_decile(balances: pd.Series) -> tuple[int, float | None]:
    """Top tenth of identified purchase revenue, rounding the group size up."""
    count = (len(balances) + 9) // 10
    total = balances.sum()
    return count, float(balances.nlargest(count).sum() / total) if total > 0 and balances.ge(0).all() else None


def compute_revenue_kpis(orders: pd.DataFrame) -> dict:
    """Compute revenue-related KPIs from an orders DataFrame.

    Expected columns: ``order_date``, ``amount``, ``order_id``, ``customer_id``.
    Optional: ``discount``, ``is_adjustment``.

    ``total_revenue`` and ``monthly_revenue`` include adjustment rows (net
    revenue); ``total_adjustments`` is their sum and ``order_revenue`` the
    revenue before them. Order counts, AOV (order revenue / orders) and every
    customer-based share are computed on orders only. A share whose base is
    zero or negative is NaN, never a number outside 0 to 1.
    ``mom_growth_latest`` compares average revenue per day of two calendar
    months, so a short February is not a decline.
    """
    orders = orders.copy()
    adj = adjustment_mask(orders)
    sales = orders.loc[~adj]
    month = orders["order_date"].dt.to_period("M")

    monthly = pd.DataFrame(
        {
            "revenue": orders["amount"].groupby(month).sum(),
            "order_revenue": sales["amount"].groupby(month[~adj]).sum(),
            "order_count": sales["order_id"].groupby(month[~adj]).nunique(),
        }
    )
    monthly["order_revenue"] = monthly["order_revenue"].fillna(0.0)
    monthly["order_count"] = monthly["order_count"].fillna(0).astype(int)
    monthly["aov"] = monthly["order_revenue"] / monthly["order_count"].where(monthly["order_count"] > 0)
    month_days = pd.Series([p.days_in_month for p in monthly.index], index=monthly.index, dtype=float)
    monthly["mom_growth"] = (monthly["revenue"] / month_days).pct_change()

    total_revenue = orders["amount"].sum()
    order_revenue = sales["amount"].sum()
    total_adjustments = orders.loc[adj, "amount"].sum()
    total_orders = sales["order_id"].nunique()
    avg_aov = order_revenue / total_orders if total_orders else 0

    # New vs repeat: revenue booked on the customer's first order *day* counts as new.
    # Rows without a customer id (e.g. Shopify orders with no email) are neither:
    # the customer-based shares below are taken over revenue that can be
    # attributed to a customer, and the unattributed share is reported alongside.
    known = sales["customer_id"].notna()
    attributed_revenue = sales.loc[known, "amount"].sum()
    unattributed_share = (order_revenue - attributed_revenue) / order_revenue if order_revenue > 0 else float("nan")
    order_day = sales["order_date"].dt.normalize()
    first = first_purchase_orders(
        sales[["customer_id", "order_id"]]
        .assign(day=order_day)
        .groupby(["customer_id", "order_id"], as_index=False, sort=False)["day"]
        .min(),
        day_column="day",
    )
    is_new = sales["order_id"].eq(sales["customer_id"].map(first.set_index("customer_id")["order_id"]))
    repeat_revenue = sales.loc[known & ~is_new, "amount"].sum()
    repeat_revenue_share = repeat_revenue / attributed_revenue if attributed_revenue > 0 else float("nan")

    # Discount: share of pre-discount order value given away (orders only)
    avg_discount_rate = 0.0
    if "discount" in sales.columns:
        gross = sales["amount"] + sales["discount"]
        avg_discount_rate = (sales["discount"].sum() / gross.sum()) if gross.sum() else 0

    # Revenue concentration (top 10% customers)
    cust_rev = sales.groupby("customer_id")["amount"].sum()
    _, top10_share = top_decile(cust_rev)
    if top10_share is None:
        top10_share = float("nan")

    # Daily CV of order revenue (a refund dated on a day is not sales volatility)
    daily = sales.groupby(order_day)["amount"].sum()
    if len(daily) > 1 and daily.mean():
        daily_cv = daily.std() / daily.mean()
        daily_cv = _safe_float(daily_cv)
    else:
        daily_cv = float("nan")

    # Partial last month detection
    last_period = monthly.index[-1] if len(monthly) else None
    partial_last_month = False
    partial_last_month_days = 0
    partial_last_month_label = ""
    if last_period is not None:
        lp_year = last_period.start_time.year
        lp_month = last_period.start_time.month
        days_in_month = calendar.monthrange(lp_year, lp_month)[1]
        # Count actual days with data in the last month
        last_month_dates = orders["order_date"].dt.normalize()[month == last_period].nunique()
        partial_last_month_days = int(last_month_dates)
        partial_last_month_label = f"{lp_year}-{lp_month:02d}"
        if last_month_dates < days_in_month / 2:
            partial_last_month = True

    # MoM growth — guard NaN/inf; skip partial last month
    if partial_last_month and len(monthly) > 2:
        # Use the two most recent complete months
        raw_mom = monthly["mom_growth"].iloc[-2]
        mom_growth_latest = _safe_float(raw_mom)
    elif not partial_last_month and len(monthly) > 1:
        raw_mom = monthly["mom_growth"].iloc[-1]
        mom_growth_latest = _safe_float(raw_mom)
    else:
        mom_growth_latest = float("nan")

    return {
        "total_revenue": float(total_revenue),
        "order_revenue": float(order_revenue),
        "total_adjustments": float(total_adjustments),
        "total_orders": int(total_orders),
        "aov": float(avg_aov),
        "mom_growth_latest": float(mom_growth_latest),
        "repeat_revenue_share": float(repeat_revenue_share),
        "unattributed_revenue_share": float(unattributed_share),
        "avg_discount_rate": float(avg_discount_rate),
        "top10_customer_share": float(top10_share),
        "daily_revenue_cv": float(daily_cv),
        "monthly_revenue": monthly["revenue"].to_dict(),
        "monthly_aov": monthly["aov"].to_dict(),
        "monthly_orders": monthly["order_count"].to_dict(),
        "partial_last_month": partial_last_month,
        "partial_last_month_days": partial_last_month_days,
        "partial_last_month_label": partial_last_month_label,
    }


def compute_product_kpis(orders: pd.DataFrame, products: pd.DataFrame) -> dict:
    """Compute product-level KPIs.

    ``orders`` should have per-line-item rows with ``sku`` or ``product_name``.
    Adjustment rows (refund or cancellation documents) are left out.
    """
    revenue_rows = product_revenue_rows(orders)
    orders = drop_adjustments(orders)
    total_revenue = revenue_rows["amount"].sum()

    # Product revenue ranking
    if "sku" in orders.columns:
        prod_rev = revenue_rows.groupby("sku")["amount"].sum().sort_values(ascending=False)
    elif "product_name" in orders.columns:
        prod_rev = revenue_rows.groupby("product_name")["amount"].sum().sort_values(ascending=False)
    else:
        prod_rev = pd.Series(dtype=float)

    # Pareto — top 20% share
    top20_n = int(max(1, len(prod_rev) * 0.2))
    top20_share = prod_rev.iloc[:top20_n].sum() / total_revenue if total_revenue else 0
    if ROW_TYPE_COLUMN in orders and (total_revenue <= 0 or (prod_rev < 0).any() or not 0 <= top20_share <= 1):
        top20_share = float("nan")

    # Multi-item order rate: orders with 2+ *distinct* products (a product split
    # across two rows of the same order is still one product). Falls back to
    # rows per order only when the file has no product column.
    product_col = next((c for c in ("sku", "product_name") if c in orders.columns), None)
    if product_col:
        items_per_order = orders.groupby("order_id")[product_col].nunique()
    else:
        items_per_order = orders.groupby("order_id").size()
    multi_item_rate = (items_per_order > 1).mean() if len(items_per_order) else 0

    total_skus = int(products["product_id"].nunique()) if "product_id" in products.columns else 0

    return {
        "total_skus": total_skus,
        "top20_revenue_share": float(top20_share),
        "multi_item_order_rate": float(multi_item_rate),
    }


def order_level(orders: pd.DataFrame) -> pd.DataFrame:
    """Collapse line-item rows to one row per (customer, order).

    Order files may carry one row per line item; anything counted or timed per
    *order* (purchase intervals, repeat purchase) has to start from this view.
    ``order_date`` is the earliest timestamp seen for the order. Rows with a
    missing customer or order id are dropped.
    """
    orders = drop_adjustments(orders)
    return orders.groupby(["customer_id", "order_id"], sort=False)["order_date"].min().reset_index()


def compute_cohort_kpis(orders: pd.DataFrame) -> dict:
    """Compute retention / cohort KPIs from orders (order-level, not row-level).

    ``avg_purchase_interval_days`` is the mean gap between *consecutive* orders
    (per customer, then averaged over customers with 2+ orders);
    ``avg_days_to_second_purchase`` is the mean number of days from a
    customer's first order to their second, over customers with 2+ orders.
    Gaps are differences between calendar dates, so an order at 23:00 and the
    next at 01:00 the following day are one day apart. Both are NaN when no
    customer has a second order, and ``repeat_purchase_rate`` is NaN when
    there is no customer at all. Rows without a customer id and adjustment
    rows (refund or cancellation documents) are ignored.
    """
    orders = drop_adjustments(orders)
    total_customers = orders["customer_id"].nunique()

    # Repeat purchase rate: customers who ordered at least twice
    order_counts = orders.groupby("customer_id")["order_id"].nunique()
    _, coverage_reason = identified_purchase_revenue(
        orders["amount"].sum(), orders.loc[orders["customer_id"].notna(), "amount"].sum()
    )
    repeat_purchase_rate = (order_counts >= 2).mean() if len(order_counts) and not coverage_reason else float("nan")

    # Average purchase interval: for each customer with 2+ orders, the mean gap
    # (calendar days) between consecutive orders; then the mean over those customers.
    # Computed on one row per order so that two line items of the same order are
    # not mistaken for two purchases zero days apart.
    ol = order_level(orders)
    ol["_cust"] = pd.factorize(ol["customer_id"])[0]
    ol = ol.sort_values(["_cust", "order_date"], kind="stable")
    same_customer = ol["_cust"].eq(ol["_cust"].shift())
    gap_days = ol["order_date"].dt.normalize().diff().dt.days
    gap_days = gap_days.where(same_customer)
    per_customer = gap_days.groupby(ol["_cust"]).mean()
    avg_purchase_interval = float(per_customer.mean()) if per_customer.notna().any() else float("nan")

    # Days to second purchase: for each customer with 2+ orders, calendar days from
    # the first order to the second. With orders sorted per customer, the second
    # order is the row whose predecessor is the customer's first row, so its gap
    # to the previous row is exactly second - first.
    first_row = ~same_customer
    second_row = same_customer & first_row.shift(fill_value=False)
    to_second = gap_days[second_row]
    avg_days_to_second = float(to_second.mean()) if len(to_second) else float("nan")

    return {
        "total_customers": int(total_customers),
        "repeat_purchase_rate": float(repeat_purchase_rate),
        "avg_purchase_interval_days": avg_purchase_interval,
        "avg_days_to_second_purchase": avg_days_to_second,
    }


def compute_inventory_kpis(inventory: pd.DataFrame, orders: pd.DataFrame) -> dict:
    """Compute inventory-level KPIs."""
    total_skus = int(inventory["sku"].nunique())

    # Stockout SKUs
    stockout_skus = int((inventory["quantity_on_hand"] <= 0).sum())
    stockout_rate = stockout_skus / total_skus if total_skus else 0

    # Overstock (90+ days)
    if "days_on_hand" in inventory.columns:
        overstock_skus = int((inventory["days_on_hand"] > 90).sum())
    else:
        overstock_skus = 0

    # Inventory value
    if "cost" in inventory.columns:
        total_inventory_value = float((inventory["quantity_on_hand"] * inventory["cost"]).sum())
    else:
        total_inventory_value = float("nan")

    return {
        "total_skus": total_skus,
        "stockout_skus": stockout_skus,
        "stockout_rate": float(stockout_rate),
        "overstock_skus": overstock_skus,
        "total_inventory_value": total_inventory_value,
    }
