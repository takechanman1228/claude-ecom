"""Business review engine — unified period-based model.

Produces review.json with multi-period analysis (30d/90d/365d),
health checks, top issues, and action candidates.
"""

from __future__ import annotations

import math
from datetime import date, datetime, timedelta

import pandas as pd

from .checks import (
    CheckResult,
    build_action_candidates,
    build_top_issues,
)
from .loader import _fmt_money, currency_decimals, require_single_currency, shopify_historical_status_warning
from .metrics import (
    ADJUSTMENT_DEFINITION,
    POST_ORDER_DEFINITION,
    ROW_TYPE_COLUMN,
    adjustment_mask,
    drop_adjustments,
    product_revenue_rows,
    validate_row_types,
)
from .periods import (
    PERIOD_DAYS,
    DataRange,
    PeriodRange,
    apply_data_range,
    complete_month_span,
    compute_data_coverage,
    data_date_range,
    missing_days_rule,
    month_label,
    parse_date_option,
    prior_trailing_window,
    trailing_window,
    window_coverage,
)

# ---------------------------------------------------------------------------
# Period summary
# ---------------------------------------------------------------------------

_EMPTY_SUMMARY = {
    "revenue": 0.0,
    "adjustments": 0.0,
    "adjustment_count": 0,
    "orders": 0,
    "aov": 0.0,
    "customers": 0,
    "new_customers": 0,
    "returning_customers": 0,
    "new_customer_revenue": 0.0,
    "returning_customer_revenue": 0.0,
    "new_customer_aov": 0.0,
    "returning_customer_aov": 0.0,
    "avg_discount_rate": 0.0,
    "unknown_customer_revenue": 0.0,
    "unknown_customer_orders": 0,
    "new_customer_orders": 0,
    "returning_customer_orders": 0,
}


def first_order_by_row(orders: pd.DataFrame) -> pd.Series:
    """Each row's customer's first order date, aligned to ``orders.index``.

    "First" means first in *orders* as supplied — the engine cannot see
    history that predates the export. Compute this once on the full order
    history and pass it to :func:`compute_period_summary` as
    ``row_first_order`` when summarising several periods; rows without a
    customer id get ``NaT`` (never "new"). Adjustment rows (refund or
    cancellation documents) are not orders and never set a first order.
    """
    adj = adjustment_mask(orders)
    dates = orders["order_date"].where(~adj) if adj.any() else orders["order_date"]
    return dates.groupby(orders["customer_id"]).transform("min")


def _day_bounds(order_dates: pd.Series, start: date, end: date) -> tuple[pd.Timestamp, pd.Timestamp]:
    """Half-open Timestamp bounds ``[start 00:00, end + 1 day 00:00)`` in the column's timezone."""
    tz = getattr(order_dates.dt, "tz", None)
    lo = pd.Timestamp(start, tz=tz)
    hi = pd.Timestamp(end + timedelta(days=1), tz=tz)
    return lo, hi


def compute_period_summary(
    orders: pd.DataFrame,
    period: PeriodRange,
    *,
    row_first_order: pd.Series | None = None,
) -> dict:
    """Compute KPIs for the date range ``[period.start, period.end]`` (inclusive).

    Order-level metrics (orders, AOV) count distinct ``order_id`` values, so
    line-item data is handled correctly. A customer is *new* when their first
    order in *orders* falls inside the period, otherwise *returning*.

    Rows without a ``customer_id`` (e.g. Shopify orders placed without an
    email) count toward ``revenue`` and ``orders`` but belong to no customer:
    they are neither new nor returning and are reported as
    ``unknown_customer_revenue`` / ``unknown_customer_orders``, so that
    ``new_customer_revenue + returning_customer_revenue +
    unknown_customer_revenue == revenue``. ``new_customer_orders``,
    ``returning_customer_orders`` and ``unknown_customer_orders`` are the
    distinct orders of each segment (they add up to ``orders`` unless one
    order mixes rows of different segments).

    Post-order sales and legacy refund or cancellation documents are part
    of ``revenue`` and are reported as
    ``adjustments`` (their sum) and ``adjustment_count`` (distinct ids), so
    ``new + returning + unknown customer revenue + adjustments == revenue``.
    They are not orders: orders, customers, the segments and the discount
    rate leave them out, and ``aov`` is ``(revenue - adjustments) / orders``.

    Parameters
    ----------
    orders : DataFrame
        Full order history (``order_id``, ``order_date``, ``customer_id``,
        ``amount``; optional ``discount``). Pass the whole history, not a
        pre-filtered slice, so new/returning is judged against all of it.
    period : PeriodRange
        Inclusive date range to summarise.
    row_first_order : Series, optional
        Output of :func:`first_order_by_row` for *orders*. Supply it when
        calling repeatedly on the same data to avoid recomputing it.
    """
    od = orders["order_date"]
    lo, hi = _day_bounds(od, period.start, period.end)
    mask = (od >= lo) & (od < hi)
    if not mask.any():
        return dict(_EMPTY_SUMMARY)

    if row_first_order is None:
        row_first_order = first_order_by_row(orders)

    amount = orders.loc[mask, "amount"]
    order_id = orders.loc[mask, "order_id"]
    customer_id = orders.loc[mask, "customer_id"]
    first = row_first_order[mask]
    adj = adjustment_mask(orders)[mask]
    sale = ~adj

    revenue = float(amount.sum())
    adjustments = float(amount[adj].sum())
    adjustment_count = int(order_id[adj].nunique())
    n_orders = int(order_id[sale].nunique())
    order_revenue = float(amount[sale].sum())
    aov = order_revenue / n_orders if n_orders else 0.0
    customers = int(customer_id[sale].nunique())

    # New = first-ever order (in the supplied data) falls inside the period.
    # Returning = a known customer whose first order is earlier. Rows without a
    # customer id are neither (their first-order date is NaT, so never "new").
    known = customer_id.notna() & sale
    new_mask = known & (first >= lo) & (first < hi)
    ret_mask = known & ~new_mask
    unknown_mask = customer_id.isna() & sale
    new_customers = int(customer_id[new_mask].nunique())
    returning_customers = customers - new_customers

    new_customer_revenue = float(amount[new_mask].sum())
    returning_customer_revenue = float(amount[ret_mask].sum())
    unknown_customer_revenue = float(amount[unknown_mask].sum())

    new_orders = int(order_id[new_mask].nunique())
    ret_orders = int(order_id[ret_mask].nunique())
    unknown_orders = int(order_id[unknown_mask].nunique())
    new_customer_aov = new_customer_revenue / new_orders if new_orders else 0.0
    returning_customer_aov = returning_customer_revenue / ret_orders if ret_orders else 0.0

    avg_discount_rate = 0.0
    if "discount" in orders.columns:
        discount = orders.loc[mask, "discount"][sale]
        gross_sum = (amount[sale] + discount).sum()
        avg_discount_rate = float(discount.sum() / gross_sum) if gross_sum else 0.0

    return {
        "revenue": revenue,
        "adjustments": adjustments,
        "adjustment_count": adjustment_count,
        "orders": n_orders,
        "aov": aov,
        "customers": customers,
        "new_customers": new_customers,
        "returning_customers": returning_customers,
        "new_customer_revenue": new_customer_revenue,
        "returning_customer_revenue": returning_customer_revenue,
        "new_customer_aov": new_customer_aov,
        "returning_customer_aov": returning_customer_aov,
        "avg_discount_rate": avg_discount_rate,
        "unknown_customer_revenue": unknown_customer_revenue,
        "unknown_customer_orders": unknown_orders,
        "new_customer_orders": new_orders,
        "returning_customer_orders": ret_orders,
    }


def compute_period_comparison(current: dict, previous: dict) -> dict:
    """Proportional change for each KPI between two periods (0.08 = +8%).

    A change from a zero base is undefined and returned as ``None`` (never
    ``inf``); zero to zero is ``0.0``. Callers must first confirm that the
    previous period is actually covered by the data — see
    :func:`claude_ecom.periods.window_coverage`.
    """
    result: dict[str, float | None] = {}
    for key in current:
        cur = current[key]
        prev = previous.get(key, 0)
        if isinstance(cur, (int, float)) and isinstance(prev, (int, float)):
            if prev != 0:
                result[key] = (cur - prev) / abs(prev)
            else:
                result[key] = 0.0 if cur == 0 else None
        else:
            result[key] = None
    return result


# ---------------------------------------------------------------------------
# Period block computation
# ---------------------------------------------------------------------------


def _comparison_block(data_range: tuple[date, date] | None, prior_window: PeriodRange, days: int) -> dict:
    """Describe whether the prior window can be compared against.

    The prior window must be complete under the same rule as the current one
    (:func:`claude_ecom.periods.window_coverage`): at most ``days // 100`` of
    its days may fall outside the data range.
    """
    if data_range is None:
        return {"available": False, "prior": None, "reason": "No dated orders in the data."}
    data_start, data_end = data_range
    prior = window_coverage(data_start, data_end, prior_window)
    if prior["complete"]:
        return {"available": True, "prior": prior, "reason": None}
    reason = (
        f"The prior {days}-day window ({prior['start']} to {prior['end']}) is only partly inside the data "
        f"({data_start.isoformat()} to {data_end.isoformat()}): {prior['days_covered']} of {prior['days']} days, "
        f"and {missing_days_rule(days)}. Days outside the data are unknown, not zero, so no period-over-period "
        "change is reported. If the export does cover earlier days on which there were no orders, declare its real "
        "start with --data-start."
    )
    return {"available": False, "prior": prior, "reason": reason}


def customer_split_comparison(data_start: date, prior_start: date, days: int) -> dict:
    """Judge new/returning changes using the same history rule for query and review.

    A customer who bought before the supplied data looks new in a window
    with no prior history. Require at least one analysis window of history
    before the comparison starts.
    """
    history = max(0, (prior_start - data_start).days)
    if history >= days:
        return {"available": True, "history_days": history, "reason": None}
    reason = (
        f"The comparison window starts {history} days after the start of the data {data_start.isoformat()}. "
        f"At least {days} days of earlier data are needed to compare new and returning customers. Customers who "
        "bought before the data starts may look new in the comparison window, so changes in those figures and "
        "drivers.mix_effect are null."
    )
    return {"available": False, "history_days": history, "reason": reason}


def _compute_period_block(
    orders: pd.DataFrame,
    ref_date: date,
    days: int,
    *,
    row_first_order: pd.Series | None = None,
    data_range: tuple[date, date] | None = None,
) -> dict:
    """Compute a single period block: window + comparison + summary + kpi_tree + drivers.

    Change fields and ``drivers`` are ``None`` when the prior window is not
    fully covered by the data (``comparison.available`` is false).
    ``new_customers_change`` and ``returning_customers_change`` are also
    ``None`` when the prior window has too little earlier data to tell new
    from returning customers (``new_vs_returning_comparison.available`` false).
    """
    if row_first_order is None:
        row_first_order = first_order_by_row(orders)
    if data_range is None:
        data_range = data_date_range(orders)

    current_window = trailing_window(ref_date, days)
    prior_window = prior_trailing_window(ref_date, days)
    comparison = _comparison_block(data_range, prior_window, days)

    current_summary = compute_period_summary(orders, current_window, row_first_order=row_first_order)
    if comparison["available"]:
        prior_summary = compute_period_summary(orders, prior_window, row_first_order=row_first_order)
        changes = compute_period_comparison(current_summary, prior_summary)
        split = customer_split_comparison(data_range[0], prior_window.start, days)
        drivers = _compute_drivers(
            current_summary,
            prior_summary,
            split_comparable=split["available"],
            decimals=currency_decimals(orders.attrs.get("currency")),
        )
        if not split["available"]:
            changes["new_customers"] = None
            changes["returning_customers"] = None
        if not (current_summary["orders"] and prior_summary["orders"]):
            changes["aov"] = None  # AOV of a window without orders is undefined, not zero
    else:
        changes = {}
        drivers = None
        split = None

    cur = current_summary
    summary = {
        "revenue": cur["revenue"],
        "revenue_change": changes.get("revenue"),
        # Refund / cancellation documents with their own id: inside revenue, not orders.
        "adjustments": cur["adjustments"],
        "orders": cur["orders"],
        "orders_change": changes.get("orders"),
        "aov": cur["aov"] if cur["orders"] else None,
        "aov_change": changes.get("aov"),
        "customers": cur["customers"],
        "customers_change": changes.get("customers"),
    }

    shares, share_reason = segment_revenue_shares(cur)
    kpi_tree = {
        "new_customer_revenue": cur["new_customer_revenue"],
        "new_customer_revenue_share": shares["new_customer_revenue"],
        "new_customers": cur["new_customers"],
        "new_customers_change": changes.get("new_customers"),
        "new_customer_orders": cur["new_customer_orders"],
        # A segment without orders has no AOV (null, not zero).
        "new_customer_aov": cur["new_customer_aov"] if cur["new_customer_orders"] else None,
        "returning_customer_revenue": cur["returning_customer_revenue"],
        "returning_customer_revenue_share": shares["returning_customer_revenue"],
        "returning_customers": cur["returning_customers"],
        "returning_customers_change": changes.get("returning_customers"),
        "returning_customer_orders": cur["returning_customer_orders"],
        "returning_customer_aov": cur["returning_customer_aov"] if cur["returning_customer_orders"] else None,
        # Orders with no customer id: in revenue and orders, but neither new nor returning.
        "unknown_customer_revenue": cur["unknown_customer_revenue"],
        "unknown_customer_revenue_share": shares["unknown_customer_revenue"],
        "unknown_customer_orders": cur["unknown_customer_orders"],
        # new + returning + unknown customer revenue + adjustments = summary.revenue
        "adjustments": cur["adjustments"],
        "adjustment_count": cur["adjustment_count"],
        # Why the three shares are null, when they are.
        "revenue_share_reason": share_reason,
    }

    if data_range is not None:
        window = window_coverage(data_range[0], data_range[1], current_window)
    else:
        window = None

    return {
        "window": window,
        "comparison": comparison,
        "summary": summary,
        "kpi_tree": kpi_tree,
        "drivers": drivers,
        # Whether new/returning counts may be compared with the prior window
        # (None when there is no comparison at all).
        "new_vs_returning_comparison": split,
    }


_SHARE_KEYS = ("new_customer_revenue", "returning_customer_revenue", "unknown_customer_revenue")


def segment_revenue_shares(summary: dict) -> tuple[dict[str, float | None], str | None]:
    """Shares of new, returning and no-customer-id revenue, and the reason when they are undefined.

    The base is revenue from orders, before adjustments (the sum of the three
    segments), so the shares lie between 0 and 1 and add up to 1 whatever
    refunds were booked in the period. They are all ``None`` when that base
    is zero or negative, or when a segment's revenue is negative (credits not
    marked as adjustments), because a share would then fall outside 0 to 1.
    """
    parts = {k: float(summary.get(k, 0.0) or 0.0) for k in _SHARE_KEYS}
    base = sum(parts.values())
    if base <= 0:
        reason = (
            "Revenue from orders before adjustments is zero or negative in this range, so shares of it are undefined."
        )
    elif any(v < 0 for v in parts.values()):
        reason = (
            "A customer segment has negative revenue (refunds or credits that are not marked as adjustments), so its "
            "share of revenue would fall outside 0 to 1."
        )
    else:
        return {k: v / base for k, v in parts.items()}, None
    return {k: None for k in parts}, reason


# Customer segments of the driver decomposition: (orders key, revenue key) in a period summary.
_DRIVER_SEGMENTS = (
    ("new_customer_orders", "new_customer_revenue"),
    ("returning_customer_orders", "returning_customer_revenue"),
    ("unknown_customer_orders", "unknown_customer_revenue"),
)


def _round_to_total(parts: dict[str, float], total: float, decimals: int) -> dict[str, float]:
    """Round each part to the minor unit, adding the residual to the largest part."""
    rounded = {k: round(v, decimals) + 0.0 for k, v in parts.items()}  # + 0.0 turns -0.0 into 0.0
    residual = round(round(total, decimals) - sum(rounded.values()), decimals)
    if residual:
        key = max(parts, key=lambda k: abs(parts[k]))
        rounded[key] = round(rounded[key] + residual, decimals) + 0.0
    return rounded


def _compute_drivers(current: dict, prior: dict, *, split_comparable: bool = True, decimals: int = 2) -> dict | None:
    """Split the revenue change between two period summaries into volume, mix, AOV and adjustment effects.

    Revenue includes adjustments (refund or cancellation documents with their
    own id); ``adjustment_effect`` is their change, current minus prior. The
    other three effects split the change in revenue from orders, before
    adjustments. Below, ``R`` is that order revenue.

    With orders ``O``, revenue ``R`` and AOV ``A = R / O`` overall, and
    ``O_s``, ``R_s``, ``A_s`` for each customer segment *s* (new, returning,
    no customer id), prior period 0 and current period 1:

    * ``volume_effect = (O1 - O0) * A0`` -- more or fewer orders at the prior AOV;
    * ``mix_effect = sum_s (O1_s - O1 * O0_s / O0) * A0_s`` -- the current
      orders redistributed from the prior segment shares to the current ones,
      each valued at its segment's prior AOV;
    * ``aov_effect = sum_s O1_s * (A1_s - A0_s)`` -- the change in AOV within
      each segment, on the current orders.

    The three add up to ``R1 - R0`` exactly: the sum telescopes to
    ``O1 * A0 - R0 + R1 - O1 * A0``. A segment with no prior orders has no
    prior AOV; its current AOV stands in, so its arrival counts as mix and
    it adds no AOV effect. A segment with no current orders weighs nothing
    in the AOV effect, and its disappearance counts as mix. No step divides
    by a segment's order count when it is zero.

    ``mix_effect`` is ``None`` when *split_comparable* is false (the prior
    window has too little earlier data to tell new from returning customers,
    so a shift between them would be an artefact) or when the summaries carry
    no segment order counts. ``aov_effect`` then holds the whole change in
    AOV, ``O1 * (A1 - A0)``, and ``volume_effect + aov_effect`` is the change.

    Returns ``None`` when the prior period has no order revenue or no orders:
    there is no base to decompose against. Effects are rounded to the cent
    and still add up to ``revenue_delta`` (revenue change including
    adjustments, rounded) exactly.
    """
    prev_rev = float(prior.get("revenue", 0) or 0)
    prev_adj = float(prior.get("adjustments", 0) or 0)
    prev_order_rev = prev_rev - prev_adj
    prev_orders = int(prior.get("orders", 0) or 0)
    if prev_order_rev == 0 or prev_orders == 0:
        return None
    cur_rev = float(current.get("revenue", 0) or 0)
    cur_adj = float(current.get("adjustments", 0) or 0)
    cur_order_rev = cur_rev - cur_adj
    cur_orders = int(current.get("orders", 0) or 0)
    prev_aov = prev_order_rev / prev_orders
    delta = cur_rev - prev_rev
    adjustment = cur_adj - prev_adj

    has_segments = any(k in current and k in prior for k, _ in _DRIVER_SEGMENTS)
    use_mix = split_comparable and has_segments
    if use_mix:
        segments = [
            (
                int(prior.get(ok, 0) or 0),
                float(prior.get(rk, 0) or 0),
                int(current.get(ok, 0) or 0),
                float(current.get(rk, 0) or 0),
            )
            for ok, rk in _DRIVER_SEGMENTS
        ]
    else:
        segments = [(prev_orders, prev_order_rev, cur_orders, cur_order_rev)]

    volume = (cur_orders - prev_orders) * prev_aov
    mix = 0.0
    within = 0.0
    for o0, r0, o1, r1 in segments:
        if o0:
            base_aov = r0 / o0
        elif o1:
            base_aov = r1 / o1  # new segment: no within-segment change to measure
        else:
            continue
        mix += (o1 - cur_orders * o0 / prev_orders) * base_aov
        within += r1 - o1 * base_aov
    # The identity makes this remainder zero apart from float noise; it is only
    # material for rows with revenue but no order id (in revenue, in no segment's
    # orders). Giving it to the AOV effect keeps the parts summing exactly.
    remainder = delta - adjustment - volume - mix - within
    within += remainder

    parts = {"volume_effect": volume, "mix_effect": mix, "aov_effect": within, "adjustment_effect": adjustment}
    if not use_mix:
        del parts["mix_effect"]
    rounded = _round_to_total(parts, delta, decimals)
    return {
        "revenue_delta": round(delta, decimals) + 0.0,
        "volume_effect": rounded["volume_effect"],
        "mix_effect": rounded.get("mix_effect"),
        "aov_effect": rounded["aov_effect"],
        "adjustment_effect": rounded["adjustment_effect"],
    }


# ---------------------------------------------------------------------------
# Monthly trend (for 365d block)
# ---------------------------------------------------------------------------


def _compute_monthly_trend(
    orders: pd.DataFrame,
    ref: date,
    days: int = 365,
    *,
    row_first_order: pd.Series | None = None,
    data_range: tuple[date, date] | None = None,
) -> list[dict]:
    """Compute monthly KPI series for the trailing window ``[ref - days + 1, ref]``.

    Only months with orders inside the window are included. Each entry
    carries ``days_with_data`` (distinct order dates) and ``days_covered``
    (days of the calendar month that fall inside both the window and the
    data's date range). ``partial`` is set when the calendar month is not
    wholly inside both, so some of its days have unknown sales: such a month
    must not be compared with a full one. A month inside them with few order
    days is not partial; its days without orders had zero sales.

    ``history_days_before_month`` is the number of days of data before the
    first day the entry covers (the month's first day, or the window start
    when the window begins mid-month). A customer counts as new in a month
    when their first order *in the data* falls in it, so with little history
    customers who bought before the data starts are counted as new.

    Returns list of dicts with keys: month, revenue, adjustments, orders, aov
    (``None`` without orders), customers, new_customers, returning_customers,
    history_days_before_month, days_with_data, days_covered and, when
    applicable, partial. Months are calendar months of unequal length:
    compare them per day (revenue / days_covered), not by their totals.
    """
    import calendar

    if row_first_order is None:
        row_first_order = first_order_by_row(orders)
    if data_range is None:
        data_range = data_date_range(orders)

    window_start = ref - timedelta(days=days - 1)
    window_end = ref
    # The part of the window we actually have data for
    known_start = max(window_start, data_range[0]) if data_range else window_start
    known_end = min(window_end, data_range[1]) if data_range else window_end

    od = orders["order_date"]
    trend = []
    y, m = window_start.year, window_start.month
    while (y, m) <= (window_end.year, window_end.month):
        month_first = date(y, m, 1)
        month_last_day = calendar.monthrange(y, m)[1]
        month_last = date(y, m, month_last_day)
        label = f"{y}-{m:02d}"
        y, m = (y + 1, 1) if m == 12 else (y, m + 1)

        # Clip to window bounds
        period_start = max(month_first, window_start)
        period_end = min(month_last, window_end)
        summary = compute_period_summary(
            orders, PeriodRange(label=label, start=period_start, end=period_end), row_first_order=row_first_order
        )

        # Skip months with zero data
        if summary["orders"] == 0 and summary["revenue"] == 0.0:
            continue

        lo, hi = _day_bounds(od, period_start, period_end)
        days_with_data = int(od[(od >= lo) & (od < hi)].dt.normalize().nunique())
        month_cov = window_coverage(known_start, known_end, PeriodRange(label, month_first, month_last))
        # Days inside the data range without orders had zero sales, so only coverage makes a month partial.
        is_partial = not month_cov["complete"]

        entry = {
            "month": label,
            "revenue": summary["revenue"],
            "adjustments": summary["adjustments"],
            "orders": summary["orders"],
            "aov": summary["aov"] if summary["orders"] else None,
            "customers": summary["customers"],
            "new_customers": summary["new_customers"],
            "returning_customers": summary["returning_customers"],
            "history_days_before_month": max(0, (period_start - data_range[0]).days) if data_range else 0,
            "days_with_data": days_with_data,
            "days_covered": month_cov["days_covered"],
        }
        if is_partial:
            entry["partial"] = True
        trend.append(entry)

    return trend


# ---------------------------------------------------------------------------
# Metadata
# ---------------------------------------------------------------------------

# Months of the 365d monthly trend with less order history than this before them are flagged in data_quality
# (short_customer_history): most returning customers of a store with healthy repeat behaviour come back within
# 90 days (days_to_second_purchase fails at 90 days or more), so with less history a material share of a month's
# returning customers have their earlier order outside the data and are counted as new.
MIN_TREND_HISTORY_DAYS = 90


def annualised_revenue(total_revenue: float, span_days: int) -> float:
    """Revenue over *span_days* (inclusive) scaled to 365 days; 0.0 when there is nothing to scale.

    Scales both ways: a 200-day file is scaled up, a two-year file down, so
    ``estimated_annual_impact`` is a share of one year's revenue either way.
    """
    if span_days <= 0 or not math.isfinite(total_revenue) or total_revenue <= 0:
        return 0.0
    return float(total_revenue) * 365 / span_days


DEFAULT_REVENUE_BASIS = "as_supplied"
DEFAULT_REVENUE_DEFINITION = "Amount column used as supplied; tax, shipping and refund treatment not verified"
NEW_CUSTOMER_DEFINITION = "First order in the supplied data falls inside the period"


def _iso(d: date | None) -> str | None:
    return d.isoformat() if d else None


def _build_metadata(orders: pd.DataFrame, attrs: dict | None = None, data_range: DataRange | None = None) -> dict:
    """Build metadata block from orders data.

    Currency, revenue definition and grain come from ``orders.attrs`` as set
    by the loader (or *attrs* when given). Nothing is assumed when they are
    missing: currency is ``None`` and the revenue basis is ``"as_supplied"``.

    ``data_start`` / ``data_end`` are the range the analysis treats as
    covered (*data_range*; by default the first and last order date).
    ``total_orders`` and ``total_customers`` leave adjustment rows out;
    ``total_revenue`` includes them and ``total_adjustments`` is their sum.
    """
    if attrs is None:
        attrs = dict(getattr(orders, "attrs", None) or {})
    if data_range is None:
        _, data_range = apply_data_range(orders)
    grain = attrs.get("grain")
    if not grain:
        grain = "line_item" if orders["order_id"].duplicated().any() else "order"
    adj = adjustment_mask(orders)
    sales = orders.loc[~adj]
    dr = data_range
    purchase_bounds = (
        data_date_range(sales) if ROW_TYPE_COLUMN in orders else (dr.first_order, dr.last_order) if dr else None
    )
    first_purchase, last_purchase = purchase_bounds or (None, None)
    return {
        "generated_at": datetime.now().isoformat(timespec="seconds"),
        "data_start": _iso(dr.start) if dr else None,
        "data_end": _iso(dr.end) if dr else None,
        "first_order_date": _iso(first_purchase),
        "last_order_date": _iso(last_purchase),
        "declared_data_start": _iso(dr.declared_start) if dr else None,
        "declared_data_end": _iso(dr.declared_end) if dr else None,
        "as_of": _iso(dr.as_of) if dr else None,
        "total_orders": int(sales["order_id"].nunique()),
        "total_customers": int(sales["customer_id"].nunique()),
        "total_revenue": float(orders["amount"].sum()),
        "total_adjustments": float(orders.loc[adj, "amount"].sum()),
        "adjustment_count": int(orders.loc[adj, "order_id"].nunique()),
        "currency": attrs.get("currency") or None,
        "revenue_basis": attrs.get("revenue_basis") or DEFAULT_REVENUE_BASIS,
        "revenue_definition": attrs.get("revenue_definition") or DEFAULT_REVENUE_DEFINITION,
        "grain": grain,
        "new_customer_definition": NEW_CUSTOMER_DEFINITION,
        "adjustment_definition": POST_ORDER_DEFINITION if ROW_TYPE_COLUMN in orders else ADJUSTMENT_DEFINITION,
        **(
            {key: attrs[key] for key in ("source_format", "timezone", "synced_through") if key in attrs}
            if ROW_TYPE_COLUMN in orders
            else {}
        ),
    }


def _load_warnings(attrs: dict) -> list[dict]:
    """Loader warnings (``attrs["load_warnings"]``) as data_quality entries."""
    out = []
    for w in attrs.get("load_warnings") or []:
        if isinstance(w, dict) and w.get("message"):
            entry = dict(w)
            entry.setdefault("type", "load_warning")
            out.append(entry)
        elif isinstance(w, str) and w:
            out.append({"type": "load_warning", "message": w})
    return out


# ---------------------------------------------------------------------------
# Health checks (moved from cli.py, adapted for 3-category model)
# ---------------------------------------------------------------------------


def _to_float(value) -> float:
    """Coerce to float; anything unusable (None, NaN, inf, text) becomes NaN."""
    try:
        f = float(value)
    except (ValueError, TypeError):
        return float("nan")
    return f if math.isfinite(f) else float("nan")


def _pct_change(current, base) -> float:
    """Proportional change, NaN when the base is zero or either side is unusable."""
    cur, prev = _to_float(current), _to_float(base)
    if math.isnan(cur) or math.isnan(prev) or prev == 0:
        return float("nan")
    return (cur - prev) / abs(prev)


def _month_bounds(month) -> tuple[date, date] | None:
    """First and last day of a month key (pandas Period or 'YYYY-MM' text)."""
    try:
        per = month if isinstance(month, pd.Period) else pd.Period(str(month), freq="M")
        return per.start_time.date(), per.end_time.date()
    except (ValueError, TypeError):
        return None


def _mom_pair(rev_kpis: dict, orders: pd.DataFrame, data_range: tuple[date, date] | None = None) -> dict:
    """Pick the two months a month-over-month check may compare.

    Returns ``{"current": i, "base": j, "excluded_latest": bool, "reason": str | None}``
    where *i*/*j* are negative indices into the ``monthly_*`` series of
    *rev_kpis*. When no valid pair exists both are ``None`` and *reason* is
    the text every month-over-month check reports after its label, e.g.
    ``"not evaluated, 2025-01 is only partly covered by the data"``.

    The latest month is skipped when the data range ends before the month
    does (without a range, when the revenue KPIs flagged it as partial). A
    month the range covers counts whatever its number of order days, because
    days inside the range without orders had zero sales. Both months of the pair
    must be fully inside the data's date range (*data_range*, default: first
    to last order date) and adjacent on the calendar: a month the data only
    partly covers has unknown, not zero, sales for the missing days. A month
    inside the data with no orders at all is a zero base, so the change from
    it is undefined.

    The monthly series only holds months with orders. When the latest
    complete month of the data range is not among them, it had no sales:
    the result then carries ``"zero_current": "YYYY-MM"`` with ``current``
    ``None`` and ``base`` pointing at the month before it, so the checks
    report a fall to zero instead of an older, healthier pair.
    """
    none = {"current": None, "base": None, "excluded_latest": False, "reason": None}
    months = list(rev_kpis.get("monthly_revenue", {}).keys())
    if not months:
        # KPI dict without a monthly series: trust its own partial flag.
        partial = bool(rev_kpis.get("partial_last_month", False))
        cur = -2 if partial else -1
        return {"current": cur, "base": cur - 1, "excluded_latest": partial, "reason": None}

    rng = data_range or data_date_range(orders)

    def _complete(month) -> bool | None:
        bounds = _month_bounds(month)
        if bounds is None or rng is None:
            return None  # cannot tell
        return window_coverage(rng[0], rng[1], PeriodRange(str(month), bounds[0], bounds[1]))["complete"]

    # Judged by the data range alone: days inside it without orders are days of zero sales, so a quiet month
    # that the data covers is a real month. Only without a range does the KPI dict's own flag decide.
    latest_complete = _complete(months[-1])
    if latest_complete is None:
        latest_partial = bool(rev_kpis.get("partial_last_month", False))
    else:
        latest_partial = not latest_complete
    span = complete_month_span(rng[0], rng[1]) if rng is not None else None
    if span is not None:
        labels = [str(m) for m in months]
        latest_label = month_label(span[1])
        if latest_label not in labels:
            # The data covers this month from its first to its last day and it has no orders.
            if span[1] - 1 < span[0]:
                reason = "not evaluated, fewer than two complete months"
                return {**none, "excluded_latest": latest_partial, "reason": reason}
            prev_label = month_label(span[1] - 1)
            if prev_label not in labels:
                reason = f"undefined (no orders in {prev_label} or {latest_label})"
                return {**none, "excluded_latest": latest_partial, "reason": reason}
            return {
                "current": None,
                "base": labels.index(prev_label) - len(labels),
                "excluded_latest": latest_partial,
                "reason": None,
                "zero_current": latest_label,
            }

    cur = -2 if latest_partial else -1
    base = cur - 1
    if len(months) < -base:
        return {**none, "excluded_latest": latest_partial, "reason": "not evaluated, fewer than two complete months"}

    for idx in (cur, base):
        if _complete(months[idx]) is False:
            return {
                **none,
                "excluded_latest": latest_partial,
                "reason": f"not evaluated, {months[idx]} is only partly covered by the data",
            }

    cur_b, base_b = _month_bounds(months[cur]), _month_bounds(months[base])
    if cur_b and base_b and (cur_b[0] - base_b[1]).days != 1:
        before = cur_b[0] - timedelta(days=1)
        return {
            **none,
            "excluded_latest": latest_partial,
            "reason": f"undefined (no orders in base month {before.year}-{before.month:02d})",
        }

    return {"current": cur, "base": base, "excluded_latest": latest_partial, "reason": None}


def _month_days(month) -> int | None:
    """Calendar days of a month key (pandas Period or 'YYYY-MM' text)."""
    bounds = _month_bounds(month)
    return (bounds[1] - bounds[0]).days + 1 if bounds else None


def _mom_checks(rev_kpis: dict, orders: pd.DataFrame, data_range: tuple[date, date] | None = None) -> list[CheckResult]:
    """The three month-over-month checks, on one month pair and with one wording.

    Revenue and order count are compared as averages per day over each
    month's calendar days, so a 28-day February is not a 10% fall from a
    31-day January; AOV is a per-order figure and is compared as it is.

    Each check is present in every case: evaluated, or ``na`` with the same
    reason for all three (no comparable pair of months), or ``na`` because its
    own base value is zero. Every message ends with "(partial month
    excluded)" when the latest month was skipped.
    """
    pair = _mom_pair(rev_kpis, orders, data_range)
    suffix = " (partial month excluded)" if pair["excluded_latest"] else ""
    cur_i, base_i = pair["current"], pair["base"]
    zero_current = pair.get("zero_current")
    months = list(rev_kpis.get("monthly_revenue", {}).keys())

    def revenue_grade(v: float) -> str:
        return "pass" if v > 0 else ("watch" if v > -0.05 else "fail")

    def driver_grade(v: float) -> str:
        return "pass" if v > -0.05 else ("watch" if v > -0.1 else "fail")

    out = []
    for check_id, series_key, label, threshold, grade, per_day in (
        ("monthly_revenue_trend", "monthly_revenue", "MoM revenue growth", 0.0, revenue_grade, "revenue"),
        ("aov_trend", "monthly_aov", "AOV MoM change", -0.05, driver_grade, None),
        ("order_count_trend", "monthly_orders", "MoM order count change", -0.05, driver_grade, "orders"),
    ):
        vals = list(rev_kpis.get(series_key, {}).values())
        change, reason, basis = float("nan"), pair["reason"], ""
        if cur_i is not None:
            if len(vals) >= -base_i:
                cur_val, base_val = _to_float(vals[cur_i]), _to_float(vals[base_i])
                if len(months) >= -base_i:
                    pair_text = f"{months[cur_i]} vs {months[base_i]}"
                    cur_days, base_days = _month_days(months[cur_i]), _month_days(months[base_i])
                    if per_day and cur_days and base_days:
                        cur_val, base_val = cur_val / cur_days, base_val / base_days
                        basis = f" (average {per_day} per day, {pair_text})"
                    else:
                        basis = f" ({pair_text})"
                change = _pct_change(cur_val, base_val)
                if math.isnan(change):
                    reason = (
                        f"undefined (zero base month {months[base_i]})"
                        if base_val == 0
                        else "not evaluated, the monthly value is not a usable number"
                    )
            elif check_id == "monthly_revenue_trend":
                change = _to_float(rev_kpis.get("mom_growth_latest"))  # KPI dict without a monthly series
                reason = "not evaluated, fewer than two complete months"
            else:
                reason = "not evaluated, no monthly series"
        elif zero_current:
            # The latest complete month had no orders: revenue and orders fell to zero, AOV has no orders to average.
            base_val = _to_float(vals[base_i]) if len(vals) >= -base_i else float("nan")
            if not per_day:
                reason = f"undefined (no orders in {zero_current})"
            elif base_val > 0:
                change = -1.0
                basis = f" (no orders in {zero_current}, vs {months[base_i]})"
            else:
                reason = f"undefined (zero base month {months[base_i]})"
        if math.isnan(change):
            out.append(CheckResult(check_id, "revenue", "high", "na", f"{label}: {reason}{suffix}", None, threshold))
        else:
            message = f"{label}: {change:.1%}{basis}{suffix}"
            out.append(CheckResult(check_id, "revenue", "high", grade(change), message, change, threshold))
    return out


_SEGMENT_CHECKS = (
    # check id, severity, threshold, label, segments counted
    ("champions_loyal_share", "medium", 0.2, "Champions + Loyal segment share", ("Champions", "Loyal")),
    ("at_risk_segment_share", "high", 0.25, "At-Risk segment share", ("At Risk",)),
    ("lost_segment_share", "medium", 0.3, "Lost segment share", ("Lost",)),
)


def _segment_grade(check_id: str, share: float) -> str:
    if check_id == "champions_loyal_share":
        return "pass" if share >= 0.2 else ("watch" if share >= 0.1 else "fail")
    if check_id == "at_risk_segment_share":
        return "pass" if share < 0.25 else ("watch" if share < 0.35 else "fail")
    return "pass" if share < 0.3 else ("watch" if share < 0.45 else "fail")


def _segment_checks(orders: pd.DataFrame, data_range: tuple[date, date] | None) -> list[CheckResult]:
    """The three RFM segment-share checks (see :func:`claude_ecom.cohort.rfm_segmentation`).

    Recency is scored in bands of the store's typical purchase interval, so
    the checks are ``na`` when too few customers ordered on two different
    days to measure that interval. Each message states the rule in days.
    """
    from .cohort import MIN_INTERVAL_CUSTOMERS, RECENCY_BANDS, rfm_segmentation

    if not orders["customer_id"].notna().any():
        return []
    rfm = rfm_segmentation(orders, as_of=data_range[1] if data_range else None)
    info = rfm.attrs
    if info.get("interval_basis") != "data":
        n = int(info.get("interval_customers", 0))
        reason = (
            f"not evaluated, only {n} customer{'s' if n != 1 else ''} ordered on two or more different days, too few "
            f"to measure the store's typical purchase interval (at least {MIN_INTERVAL_CUSTOMERS} are needed)"
        )
        return [
            CheckResult(cid, "customer", severity, "na", f"{label}: {reason}", None, threshold)
            for cid, severity, threshold, label, _ in _SEGMENT_CHECKS
        ]

    interval = float(info["typical_interval_days"])
    # R 1-2 from 1.5 intervals on; recency is whole days, so "under 234.6 days" is "under 235 days".
    quiet = math.ceil(RECENCY_BANDS[2] * interval - 1e-9)
    rule = {
        "champions_loyal_share": f"3 or more orders, last order less than {quiet} days ago",
        "at_risk_segment_share": f"3 or more orders, no order for {quiet} days or more",
        "lost_segment_share": f"1 or 2 orders, no order for {quiet} days or more",
    }
    seg_dist = rfm["segment"].value_counts(normalize=True)
    out = []
    for cid, severity, threshold, label, segments in _SEGMENT_CHECKS:
        share = float(sum(seg_dist.get(s, 0.0) for s in segments))
        message = f"{label}: {share:.1%} ({rule[cid]}; typical purchase interval {interval:.0f} days)"
        out.append(CheckResult(cid, "customer", severity, _segment_grade(cid, share), message, share, threshold))
    return out


def _build_checks(
    rev_kpis: dict,
    cohort_kpis: dict,
    orders: pd.DataFrame,
    *,
    data_range: tuple[date, date] | None = None,
) -> list[CheckResult]:
    """Build check results from computed KPIs.

    3 categories: revenue, customer, product.
    Orders-only input (no products/inventory params). *data_range* is the
    range the data covers (default: first to last order date); it decides
    which calendar months are complete. Adjustment rows (refund or
    cancellation documents) are left out of every check that counts or
    describes orders, customers or products.
    """
    checks: list[CheckResult] = []
    if data_range is None:
        data_range = data_date_range(orders)
    all_rows = orders
    orders = drop_adjustments(orders)

    # ===== Revenue checks =====
    # Month-over-month checks compare the two most recent months that the
    # data fully covers; a month cut short by the start or end of the data
    # is never used as either side of the comparison. A change from a zero
    # base is undefined: reported as "na", never as 0%.
    checks.extend(_mom_checks(rev_kpis, all_rows, data_range))

    # repeat_customer_revenue_share — Repeat Customer Revenue Share
    repeat_share = _to_float(rev_kpis.get("repeat_revenue_share", 0))
    rpr_for_cross_check = _to_float(cohort_kpis.get("repeat_purchase_rate", 0))
    unattributed = _to_float(rev_kpis.get("unattributed_revenue_share", 0.0))
    # Taken over revenue that has a customer id; say how much has none.
    notes = [f"of revenue with a customer id; {unattributed:.1%} of revenue has none"] if unattributed > 0 else []
    if math.isnan(repeat_share):
        checks.append(
            CheckResult(
                "repeat_customer_revenue_share",
                "revenue",
                "critical",
                "na",
                "Repeat customer revenue share: not evaluated, no order revenue with a customer id",
                None,
                0.3,
            )
        )
    else:
        if repeat_share == 0 and rpr_for_cross_check > 0.3:
            notes.insert(0, f"data quality issue: repeat purchase rate={rpr_for_cross_check:.1%}")
            repeat_result = "watch"
        else:
            repeat_result = "pass" if repeat_share >= 0.3 else ("watch" if repeat_share >= 0.2 else "fail")
        checks.append(
            CheckResult(
                "repeat_customer_revenue_share",
                "revenue",
                "critical",
                repeat_result,
                f"Repeat customer revenue share: {repeat_share:.1%}" + (f" ({'; '.join(notes)})" if notes else ""),
                repeat_share,
                0.3,
            )
        )

    # revenue_concentration_top10 — Revenue Concentration (Top 10% Customers)
    top10 = _to_float(rev_kpis.get("top10_customer_share", 0))
    if math.isnan(top10) or rev_kpis.get("total_revenue", 0) == 0:
        checks.append(
            CheckResult(
                "revenue_concentration_top10",
                "revenue",
                "medium",
                "na",
                "No revenue data for concentration analysis",
                None,
                0.6,
            )
        )
    else:
        # The top group is at least one customer, so with fewer than ten customers it is more than a tenth.
        n_customers = int(orders["customer_id"].nunique())
        notes = [f"the top 1 of {n_customers} customers"] if 0 < n_customers < 10 else []
        if unattributed > 0:
            notes.append(f"of revenue with a customer id; {unattributed:.1%} has none")
        checks.append(
            CheckResult(
                "revenue_concentration_top10",
                "revenue",
                "medium",
                "pass" if top10 < 0.6 else ("watch" if top10 < 0.8 else "fail"),
                f"Top 10% customer revenue share: {top10:.1%}" + (f" ({'; '.join(notes)})" if notes else ""),
                top10,
                0.6,
            )
        )

    # avg_discount_rate_trend — Average Discount Rate (subsumes old PR01)
    discount_rate = rev_kpis.get("avg_discount_rate", 0)
    if "discount" not in orders.columns and discount_rate == 0:
        checks.append(
            CheckResult(
                "avg_discount_rate_trend",
                "revenue",
                "high",
                "na",
                "No discount data available",
                None,
                0.15,
            )
        )
    else:
        checks.append(
            CheckResult(
                "avg_discount_rate_trend",
                "revenue",
                "high",
                "pass" if discount_rate < 0.15 else ("watch" if discount_rate < 0.25 else "fail"),
                f"Average discount rate: {discount_rate:.1%}",
                discount_rate,
                0.15,
            )
        )

    # Revenue from orders, before adjustments: the base of the order-level checks below.
    order_revenue = _to_float(rev_kpis.get("order_revenue", rev_kpis.get("total_revenue", 0)))
    if math.isnan(order_revenue):
        order_revenue = 0.0

    # daily_revenue_volatility — Daily Revenue Volatility (CV)
    daily_cv = rev_kpis.get("daily_revenue_cv", 0)
    if isinstance(daily_cv, float) and math.isnan(daily_cv):
        checks.append(
            CheckResult(
                "daily_revenue_volatility",
                "revenue",
                "medium",
                "na",
                "Insufficient daily data for CV calculation",
                None,
                0.5,
            )
        )
    elif order_revenue <= 0:
        checks.append(
            CheckResult(
                "daily_revenue_volatility",
                "revenue",
                "medium",
                "na",
                "No revenue data for CV calculation",
                None,
                0.5,
            )
        )
    else:
        checks.append(
            CheckResult(
                "daily_revenue_volatility",
                "revenue",
                "medium",
                "pass" if daily_cv < 0.5 else ("watch" if daily_cv < 0.8 else "fail"),
                f"Daily revenue coefficient of variation: {daily_cv:.2f}",
                daily_cv,
                0.5,
            )
        )

    # large_order_dependency — Large Order Dependency (largest order / revenue from orders)
    if order_revenue > 0 and len(orders):
        order_amounts = orders.groupby("order_id")["amount"].sum()
        largest_share = order_amounts.max() / order_revenue
        checks.append(
            CheckResult(
                "large_order_dependency",
                "revenue",
                "medium",
                "pass" if largest_share < 0.05 else ("watch" if largest_share < 0.1 else "fail"),
                f"Largest order share of revenue: {largest_share:.1%}",
                largest_share,
                0.05,
            )
        )

    # ===== Pricing checks (now under revenue) =====
    if "discount" in orders.columns:
        from .pricing import discount_dependency as dd_fn

        dd = dd_fn(orders, data_range=data_range)
        checks.append(
            CheckResult(
                "discounted_order_ratio",
                "revenue",
                "high",
                "pass" if dd.discounted_order_ratio < 0.4 else ("watch" if dd.discounted_order_ratio < 0.6 else "fail"),
                f"Discounted order ratio: {dd.discounted_order_ratio:.1%}",
                dd.discounted_order_ratio,
                0.4,
            )
        )
        trend = dd.discount_rate_trend
        if trend is None:
            checks.append(
                CheckResult(
                    "discount_depth_trend",
                    "revenue",
                    "critical",
                    "na",
                    f"Discount depth trend: not evaluated, {dd.trend_reason}",
                    None,
                    "stable",
                )
            )
        else:
            months = dd.trend_months
            checks.append(
                CheckResult(
                    "discount_depth_trend",
                    "revenue",
                    "critical",
                    "pass" if trend in ("stable", "decreasing") else "watch",
                    f"Discount depth trend: {trend} ({len(months)} complete months, {months[0]} to {months[-1]})",
                    trend,
                    "stable",
                )
            )

    # category_margin_variance — Category Margin Variance (if cost data available)
    if "cost" in orders.columns:
        from .pricing import margin_analysis

        ma = margin_analysis(orders)
        neg_cats = len(ma.negative_margin_categories)
        checks.append(
            CheckResult(
                "category_margin_variance",
                "revenue",
                "medium",
                "pass" if neg_cats == 0 else ("watch" if neg_cats == 1 else "fail"),
                f"Categories with negative margin: {neg_cats}",
                neg_cats,
                0,
            )
        )

    # free_shipping_threshold_effectiveness — Free-Shipping Threshold
    from .pricing import FREE_SHIPPING_BAND, MIN_BAND_ORDERS, MIN_BAND_SHARE, free_shipping_threshold

    fst = free_shipping_threshold(orders)
    fs_label = "Free-shipping threshold AOV lift potential"
    in_band = f"{fst.orders_in_band:,} order sits" if fst.orders_in_band == 1 else f"{fst.orders_in_band:,} orders sit"
    band = (
        f"suggested: {fst.suggested_threshold:,.0f}; {in_band} up to {FREE_SHIPPING_BAND:.0%} below it, "
        f"{fst.orders_in_band_share:.1%} of all orders"
    )
    if fst.suggested_threshold == 0 or fst.current_aov == 0:
        checks.append(
            CheckResult(
                "free_shipping_threshold_effectiveness",
                "revenue",
                "high",
                "na",
                "Insufficient order data for free-shipping threshold analysis",
                None,
                0.1,
            )
        )
    elif fst.orders_in_band < MIN_BAND_ORDERS or fst.orders_in_band_share < MIN_BAND_SHARE:
        checks.append(
            CheckResult(
                "free_shipping_threshold_effectiveness",
                "revenue",
                "high",
                "na",
                f"{fs_label}: not evaluated, too few orders near the level ({band}; at least {MIN_BAND_ORDERS} orders "
                f"and {MIN_BAND_SHARE:.0%} of all orders are needed)",
                None,
                0.1,
            )
        )
    else:
        checks.append(
            CheckResult(
                "free_shipping_threshold_effectiveness",
                "revenue",
                "high",
                "pass" if fst.potential_aov_lift >= 0.1 else ("watch" if fst.potential_aov_lift >= 0.05 else "fail"),
                f"{fs_label}: {fst.potential_aov_lift:.1%} ({band})",
                fst.potential_aov_lift,
                0.1,
            )
        )

    # ===== Customer checks =====
    rpr = _to_float(cohort_kpis.get("repeat_purchase_rate", 0))
    if math.isnan(rpr) or not cohort_kpis.get("total_customers", 1):
        checks.append(
            CheckResult(
                "repeat_purchase_rate",
                "customer",
                "critical",
                "na",
                "Repeat purchase rate: not evaluated, no orders with a customer id",
                None,
                0.25,
            )
        )
    else:
        checks.append(
            CheckResult(
                "repeat_purchase_rate",
                "customer",
                "critical",
                "pass" if rpr >= 0.25 else ("watch" if rpr >= 0.15 else "fail"),
                f"Repeat purchase rate: {rpr:.1%}",
                rpr,
                0.25,
            )
        )

    # First-to-second order gap only; the gap between all consecutive orders
    # (avg_purchase_interval_days) is a different figure and is not used here.
    days_to_second = _to_float(cohort_kpis.get("avg_days_to_second_purchase"))
    if math.isnan(days_to_second):
        checks.append(
            CheckResult(
                "days_to_second_purchase",
                "customer",
                "high",
                "na",
                "No customer has a second order; days to 2nd purchase cannot be measured",
                None,
                60,
            )
        )
    else:
        checks.append(
            CheckResult(
                "days_to_second_purchase",
                "customer",
                "high",
                "pass" if days_to_second < 60 else ("watch" if days_to_second < 90 else "fail"),
                f"Avg days from first to second order: {days_to_second:.0f} (customers with 2+ orders)",
                days_to_second,
                60,
            )
        )

    # C08/C09/C10 — RFM Segment Distribution
    checks.extend(_segment_checks(orders, data_range))

    # ===== Product checks =====
    key = "sku" if "sku" in orders.columns else "product_name" if "product_name" in orders.columns else None

    # top20_revenue_concentration — Top-20% Revenue Concentration
    if key:
        product_rev = product_revenue_rows(all_rows).groupby(key)["amount"].sum().sort_values(ascending=False)
        total_rev = product_rev.sum()
        if ROW_TYPE_COLUMN in orders and (total_rev <= 0 or (product_rev < 0).any()):
            checks.append(
                CheckResult(
                    "top20_revenue_concentration",
                    "product",
                    "medium",
                    "na",
                    "Product revenue concentration is undefined with negative SKU revenue or a nonpositive total.",
                    None,
                    0.8,
                )
            )
        elif total_rev > 0 and len(product_rev) > 0:
            top20_count = max(1, int(len(product_rev) * 0.2))
            top20_share = product_rev.head(top20_count).sum() / total_rev
            # At least one product, so with fewer than five products the top group is more than a fifth.
            small = f" (the top 1 of {len(product_rev)} products)" if len(product_rev) < 5 else ""
            checks.append(
                CheckResult(
                    "top20_revenue_concentration",
                    "product",
                    "medium",
                    "pass" if 0.5 <= top20_share <= 0.8 else ("watch" if top20_share <= 0.9 else "fail"),
                    f"Top 20% SKU revenue concentration: {top20_share:.1%}{small}",
                    top20_share,
                    0.8,
                )
            )

    # converting_sku_rate — Converting SKU Rate
    if key:
        total_active = orders[key].nunique()
        selling = orders.groupby(key)["amount"].sum()
        converting = (selling > 0).sum()
        convert_rate = converting / total_active if total_active else 0
        if total_active == 0:
            checks.append(
                CheckResult(
                    "converting_sku_rate",
                    "product",
                    "high",
                    "na",
                    "No SKU/product data available for conversion analysis",
                    None,
                    0.7,
                )
            )
        else:
            checks.append(
                CheckResult(
                    "converting_sku_rate",
                    "product",
                    "high",
                    "pass" if convert_rate >= 0.7 else ("watch" if convert_rate >= 0.5 else "fail"),
                    f"Converting SKU rate: {convert_rate:.1%} ({converting}/{total_active})",
                    convert_rate,
                    0.7,
                )
            )

    # A file with one row per order holds one product per order, so it cannot
    # show an order with several products: the basket checks would read 0 and
    # fail whatever the store sells.
    one_row_per_order = key is not None and not orders["order_id"].duplicated().any()
    no_baskets = "not evaluated, the file has one row per order, so it cannot show orders with several products"

    # multi_item_order_rate — Multi-Item Order Rate
    if key and one_row_per_order:
        checks.append(
            CheckResult(
                "multi_item_order_rate", "product", "medium", "na", f"Multi-item order rate: {no_baskets}", None, 0.25
            )
        )
    elif key:
        items_per_order = orders.groupby("order_id")[key].nunique()
        multi_item = (items_per_order > 1).mean() if len(items_per_order) else 0
        checks.append(
            CheckResult(
                "multi_item_order_rate",
                "product",
                "medium",
                "pass" if multi_item >= 0.25 else ("watch" if multi_item >= 0.15 else "fail"),
                f"Multi-item order rate: {multi_item:.1%}",
                multi_item,
                0.25,
            )
        )

    # cross_sell_pair_lift — Cross-Sell Pair Lift
    if key and one_row_per_order:
        checks.append(
            CheckResult(
                "cross_sell_pair_lift",
                "product",
                "medium",
                "na",
                f"Cross-sell pairs with lift > 2.0: {no_baskets}",
                None,
                3,
            )
        )
    elif key:
        from .product import cross_sell_matrix

        xs = cross_sell_matrix(orders)
        high_lift = len(xs[xs["lift"] > 2.0]) if len(xs) else 0
        checks.append(
            CheckResult(
                "cross_sell_pair_lift",
                "product",
                "medium",
                "pass" if high_lift >= 3 else ("watch" if high_lift >= 1 else "fail"),
                f"Cross-sell pairs with lift > 2.0: {high_lift}",
                high_lift,
                3,
            )
        )

    # lifecycle_stage_distribution — Lifecycle Stage Distribution (complete months, revenue per day)
    if key:
        from .periods import complete_month_span
        from .product import product_lifecycle

        lifecycle = product_lifecycle(all_rows, data_range=data_range)
        span = complete_month_span(*data_range) if data_range else None
        n_months = span[1] - span[0] + 1 if span else 0
        staged = lifecycle["lifecycle_stage"].dropna() if len(lifecycle) else pd.Series(dtype=object)
        nonpositive = lifecycle.attrs.get("unstaged_nonpositive_mean", 0)
        partial = len(lifecycle) - len(staged) - nonpositive
        notes = []
        if nonpositive:
            notes.append(f"{nonpositive} unstaged with nonpositive mean daily revenue and no falling trend")
        if partial:
            notes.append(f"{partial} sold only in partial months and are not staged")
        note = f" ({', '.join(notes)})" if notes else ""
        if len(lifecycle) and (n_months < 2 or staged.empty):
            why = (
                f"the data covers {n_months} complete calendar month{'s' if n_months != 1 else ''} "
                "(at least 2 are needed)"
                if n_months < 2
                else "no product has a lifecycle stage"
            )
            checks.append(
                CheckResult(
                    "lifecycle_stage_distribution",
                    "product",
                    "medium",
                    "na",
                    f"Decline-stage products: not evaluated, {why}{note}",
                    None,
                    0.3,
                )
            )
        elif len(lifecycle):
            decline_pct = float((staged == "Decline").mean())
            checks.append(
                CheckResult(
                    "lifecycle_stage_distribution",
                    "product",
                    "medium",
                    "pass" if decline_pct < 0.3 else ("watch" if decline_pct < 0.5 else "fail"),
                    f"Decline-stage products: {decline_pct:.1%} (of {len(staged)} products, complete months "
                    f"compared by revenue per day){note}",
                    decline_pct,
                    0.3,
                )
            )

    # price_tier_distribution — Price Tier Distribution
    if key:
        prices = orders.groupby(key)["amount"].mean()
        if len(prices) == 0:
            checks.append(
                CheckResult(
                    "price_tier_distribution",
                    "product",
                    "medium",
                    "na",
                    "No price data available for tier analysis",
                    None,
                    3,
                )
            )
        else:
            try:
                n_tiers = len(pd.qcut(prices, q=min(4, len(prices)), duplicates="drop").cat.categories)
            except (ValueError, TypeError):
                n_tiers = 1
            checks.append(
                CheckResult(
                    "price_tier_distribution",
                    "product",
                    "medium",
                    "pass" if n_tiers >= 3 else ("watch" if n_tiers >= 2 else "fail"),
                    f"Distinct price tiers: {n_tiers}",
                    n_tiers,
                    3,
                )
            )

    return checks


# ---------------------------------------------------------------------------
# Main entry point
# ---------------------------------------------------------------------------


def build_review_data(
    orders: pd.DataFrame,
    period: str | None = None,
    ref_date: date | None = None,
    *,
    data_start: date | str | None = None,
    data_end: date | str | None = None,
    reference_date: date | None = None,
) -> dict:
    """Build the full review.json data structure.

    Parameters
    ----------
    orders : DataFrame
        Order transaction data with columns: order_id, order_date, customer_id, amount
        (optional ``is_adjustment``, see :data:`claude_ecom.metrics.ADJUSTMENT_COLUMN`).
    period : str, optional
        One of ``"30d"``, ``"90d"``, ``"365d"``, or ``None`` (auto-select all covered).
    ref_date : date, optional
        The review's "as of" date (``--as-of``): orders after it are ignored
        everywhere, and the trailing windows end on it. Defaults to the end of
        the data.
    data_start, data_end : date or ``YYYY-MM-DD``, optional
        The range the export really covers, when wider than the first and last
        order date (``--data-start`` / ``--data-end``); days inside it without
        orders count as days of zero sales. Raises
        :class:`claude_ecom.periods.DataRangeError` when the declared range
        would exclude an order in the file.
    reference_date : date, optional
        Default anchor for trailing windows, without extending coverage.
    """
    from .metrics import compute_cohort_kpis, compute_revenue_kpis

    # Loader-provided facts about the file (currency, revenue definition, ...).
    # Read before anything can copy the frame and drop them.
    attrs = dict(getattr(orders, "attrs", None) or {})
    validate_row_types(orders)
    require_single_currency(orders)
    ref_date = parse_date_option(ref_date, "--as-of")
    orders, drange = apply_data_range(orders, data_start=data_start, data_end=data_end, as_of=ref_date)
    data_range = drange.bounds if drange else None
    ref = ref_date or reference_date or (data_range[1] if data_range else date.today())

    # 1. Metadata
    metadata = _build_metadata(orders, attrs, drange)

    # 2. Data coverage: which trailing windows the data fully covers
    data_coverage = compute_data_coverage(orders, ref, data_range=data_range)

    # 3. Determine which periods to compute
    if period:
        periods_to_compute = [period] if data_coverage.get(period, False) else []
    else:
        periods_to_compute = [p for p in PERIOD_DAYS if data_coverage[p]]

    # 4. Compute period blocks (first-order dates computed once, shared by all windows)
    row_first_order = first_order_by_row(orders)
    periods_data: dict[str, dict] = {}
    for p in periods_to_compute:
        periods_data[p] = _compute_period_block(
            orders, ref, PERIOD_DAYS[p], row_first_order=row_first_order, data_range=data_range
        )

    # 5. Monthly trend for 365d
    if "365d" in periods_data:
        periods_data["365d"]["monthly_trend"] = _compute_monthly_trend(
            orders, ref, days=365, row_first_order=row_first_order, data_range=data_range
        )

    # 6. Health checks on all supplied data
    rev_kpis = compute_revenue_kpis(orders)
    cohort_kpis = compute_cohort_kpis(orders)
    checks = _build_checks(rev_kpis, cohort_kpis, orders, data_range=data_range)

    # 6a. Add repeat_purchase_rate to 365d block (computed from all data)
    if "365d" in periods_data:
        periods_data["365d"]["repeat_purchase_rate"] = cohort_kpis.get("repeat_purchase_rate", 0.0)

    # 6b. Data quality warnings
    data_quality: list[dict] = _load_warnings(attrs)
    # Both the first and the last day count: 2025-01-01 to 2025-12-30 is 364 days.
    data_span_days = (data_range[1] - data_range[0]).days + 1 if data_range else 0
    currency = metadata["currency"] if metadata["currency"] not in (None, "mixed") else None
    decimals = currency_decimals(currency)

    if drange and (drange.declared_start or drange.declared_end):
        date_label = "dated sale rows" if ROW_TYPE_COLUMN in orders else "orders"
        data_quality.append(
            {
                "type": "declared_data_range",
                "message": (
                    f"The data is treated as covering {drange.start.isoformat()} to {drange.end.isoformat()} "
                    f"({drange.source_text()}); {date_label} run from {drange.first_order.isoformat()} to "
                    f"{drange.last_order.isoformat()}. Days inside the range without orders count as days of zero "
                    "sales."
                ),
            }
        )
    if drange and drange.as_of:
        data_quality.append(
            {
                "type": "as_of",
                "message": (
                    f"Data after {drange.as_of.isoformat()} (--as-of) is ignored everywhere: every figure, check and "
                    f"comparison describes the store as of that day. The data analysed ends {drange.end.isoformat()}."
                ),
            }
        )

    if drange and drange.as_of:
        status_warning = shopify_historical_status_warning(
            attrs, drange.declared_start or date.min, drange.as_of, historical=True
        )
        if status_warning:
            data_quality.append(status_warning)

    if metadata["adjustment_count"]:
        amount = f"{metadata['total_adjustments']:,.{decimals}f}" + (f" {currency}" if currency else "")
        detail = (
            f"{metadata['adjustment_count']:,} order(s) have post-order sales ({amount} in all). "
            f"{POST_ORDER_DEFINITION}"
            if ROW_TYPE_COLUMN in orders
            else (
                f"{metadata['adjustment_count']:,} refund or cancellation document(s) with their own order id "
                f"(amounts summing to a negative total, {amount} in all) are included in revenue as adjustments "
                "and are not counted as orders, customers or purchases. Each period's summary.adjustments and "
                "kpi_tree.adjustments show them; AOV is revenue before adjustments divided by orders."
            )
        )
        data_quality.append(
            {
                "type": "adjustments",
                "count": metadata["adjustment_count"],
                "amount": metadata["total_adjustments"],
                "message": detail,
            }
        )

    sales = drop_adjustments(orders)
    no_customer = sales["customer_id"].isna()
    if no_customer.any() and not any(w.get("type") == "missing_customer_id" for w in data_quality):
        n_unknown = int(sales.loc[no_customer, "order_id"].nunique())
        unknown_revenue = _fmt_money(float(sales.loc[no_customer, "amount"].sum()), currency)
        data_quality.append(
            {
                "type": "missing_customer_id",
                "message": (
                    f"{n_unknown:,} of {metadata['total_orders']:,} orders have no customer id "
                    f"(revenue {unknown_revenue}). They count toward revenue and "
                    "orders but are neither new nor returning: see kpi_tree.unknown_customer_revenue."
                ),
            }
        )

    for p, block in periods_data.items():
        comparison = block["comparison"]
        split = block.get("new_vs_returning_comparison")
        if comparison["available"] and split and not split["available"]:
            data_quality.append(
                {
                    "type": "new_vs_returning_comparison_unavailable",
                    "period": p,
                    "message": f"{p}: {split['reason']}",
                }
            )
        if not comparison["available"]:
            prior = comparison.get("prior") or {}
            data_quality.append(
                {
                    "type": "comparison_unavailable",
                    "period": p,
                    "prior_days_covered": prior.get("days_covered", 0),
                    "prior_days": prior.get("days", PERIOD_DAYS[p]),
                    "message": (
                        f"{p}: no period-over-period comparison. The prior {PERIOD_DAYS[p]}-day window has data for "
                        f"{prior.get('days_covered', 0)} of {prior.get('days', PERIOD_DAYS[p])} days, so change "
                        "figures and revenue drivers are null. Report the period's own figures only. If the export "
                        "covers earlier days without orders, --data-start declares its real start."
                    ),
                }
            )

    trend = (periods_data.get("365d") or {}).get("monthly_trend") or []
    short_history = [e["month"] for e in trend if e["history_days_before_month"] < MIN_TREND_HISTORY_DAYS]
    if short_history:
        span = short_history[0] if len(short_history) == 1 else f"{short_history[0]} to {short_history[-1]}"
        data_quality.append(
            {
                "type": "short_customer_history",
                "period": "365d",
                "months": short_history,
                "message": (
                    f"365d monthly_trend: {span} have less than {MIN_TREND_HISTORY_DAYS} days of order data before "
                    "them (history_days_before_month), so customers who bought before the data starts are counted "
                    "as new there. Their new_customers and returning_customers are not comparable with later "
                    "months; a fall in new customers across them is not evidence of weaker acquisition."
                ),
            }
        )

    mom_pair = _mom_pair(rev_kpis, orders, data_range)
    if mom_pair["excluded_latest"]:
        label = rev_kpis.get("partial_last_month_label", "")
        days_with_data = rev_kpis.get("partial_last_month_days", 0)
        bounds = _month_bounds(label)
        entry = {"type": "partial_period", "period": label, "days_with_data": days_with_data}
        if bounds and data_range:
            month_cov = window_coverage(data_range[0], data_range[1], PeriodRange(label, bounds[0], bounds[1]))
            entry["days_covered"] = month_cov["days_covered"]
            entry["message"] = (
                f"Latest month ({label}) is inside the data for {month_cov['days_covered']} of its "
                f"{month_cov['days']} days and has orders on {days_with_data} of them, so it is treated as partial "
                "and the month-over-month checks leave it out."
            )
        else:
            entry["message"] = (
                f"Latest month ({label}) has orders on only {days_with_data} days, so it is treated as partial "
                "and the month-over-month checks leave it out."
            )
        data_quality.append(entry)

    unavailable = [p for p, ok in data_coverage.items() if not ok]
    if data_span_days < 90:
        data_quality.append(
            {
                "type": "short_data_span",
                "days": data_span_days,
                "message": (
                    f"Data spans only {data_span_days} days. "
                    f"Unavailable analyses: {', '.join(unavailable) or 'none'}; interpret results with caution."
                ),
            }
        )
    elif data_span_days < 365:
        data_quality.append(
            {
                "type": "limited_data_span",
                "days": data_span_days,
                "message": (
                    f"Data spans {data_span_days} days (<1 year). "
                    f"Unavailable analyses: {', '.join(unavailable) or 'none'}; "
                    "year-over-year comparison is not possible."
                ),
            }
        )

    # Annualise revenue: the data's total (net of adjustments) scaled to 365 days,
    # up for a span shorter than a year and down for a longer one.
    annual_revenue = annualised_revenue(rev_kpis["total_revenue"], data_span_days)

    # 8. Top issues + action candidates + finding clusters
    from .report import _build_clusters

    top_issues = build_top_issues(checks, annual_revenue, decimals=decimals if currency else 0)
    action_candidates = build_action_candidates(top_issues)

    for key in ("total_revenue", "total_adjustments"):
        metadata[key] = round(metadata[key], decimals)
    for block in periods_data.values():
        for metrics in (block["summary"], block["kpi_tree"], *block.get("monthly_trend", [])):
            for key, value in metrics.items():
                if value is not None and (
                    key in ("revenue", "adjustments", "aov") or key.endswith(("_revenue", "_aov"))
                ):
                    metrics[key] = round(value, decimals)

    # 9. Assemble review.json
    from . import __version__

    review_data = {
        "version": __version__,
        "metadata": metadata,
        "data_quality": data_quality,
        "data_coverage": data_coverage,
        "periods": periods_data,
        "health": {
            "checks": [
                {
                    "id": c.check_id,
                    "category": c.category,
                    "severity": c.severity,
                    "result": c.result,
                    "message": c.message,
                    "value": c.current_value,
                    "threshold": c.threshold,
                }
                for c in checks
            ],
            "top_issues": top_issues,
            # Themes with two or more watch/fail checks (see finding-clusters.md).
            "clusters": _build_clusters(checks),
        },
        "action_candidates": action_candidates,
    }

    return review_data
