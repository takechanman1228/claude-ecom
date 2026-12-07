"""Focused queries over order data: one date range, a few metrics, one breakdown.

``ecom review`` builds the whole business review (three trailing windows, up to 16
health checks). ``ecom query`` answers one question: any date range, the
metrics asked for, an optional breakdown, and an optional comparison that is
only reported when the comparison window is actually inside the data.

Core figures come from :func:`claude_ecom.review_engine.compute_period_summary`
so that a query and a review cannot disagree about what revenue, an order or a
new customer is.
"""

from __future__ import annotations

import calendar
import math
import re
from dataclasses import dataclass
from datetime import date, timedelta

import numpy as np
import pandas as pd

from .loader import (
    MixedCurrencyError,
    currency_decimals,
    require_single_currency,
    shopify_historical_status_warning,
)
from .metrics import (
    POST_ORDER_DEFINITION,
    ROW_TYPE_COLUMN,
    adjustment_mask,
    first_purchase_orders,
    identified_purchase_revenue,
    validate_row_types,
)
from .periods import (
    DataRangeError,
    PeriodRange,
    apply_data_range,
    missing_days_rule,
    prior_trailing_window,
    trailing_window,
    window_coverage,
)

# ---------------------------------------------------------------------------
# Metric registry
# ---------------------------------------------------------------------------

# name -> (kind, required optional column or None, definition)
# kind drives rounding: "money" currency precision, "count" int, "ratio" 4 dp, "number" 2 dp.
METRICS: dict[str, tuple[str, str | None, str]] = {
    "revenue": (
        "money",
        None,
        "Sum of the amount column over the range, adjustments included (see data.revenue_definition).",
    ),
    "adjustments": (
        "money",
        None,
        "Sum of adjustment rows in the range. Includes explicit flags or, without them, refunds and cancellations "
        "inferred from negative order totals. Part of revenue, but not orders: no order, customer, unit or "
        "product figure counts them. new + returning + unknown customer revenue + adjustments = revenue.",
    ),
    "orders": (
        "count",
        None,
        "Distinct order ids in the range (never row counts); adjustment documents are not orders.",
    ),
    "aov": ("money", None, "Average order value: revenue from orders (revenue - adjustments) / orders."),
    "customers": (
        "count",
        None,
        "Distinct customers who ordered in the range (orders without a customer id are not counted).",
    ),
    "new_customers": (
        "count",
        None,
        "Customers whose first order in the supplied data falls inside the range.",
    ),
    "returning_customers": (
        "count",
        None,
        "Customers who ordered in the range and whose first order in the supplied data is before the range.",
    ),
    "new_customer_revenue": ("money", None, "Revenue in the range from new customers (all their orders in the range)."),
    "returning_customer_revenue": ("money", None, "Revenue in the range from returning customers."),
    "first_order_revenue": (
        "money",
        None,
        "Purchase revenue from each identified customer's first observed order, when it falls "
        "in the range. Ties on the first day use the textual order ID.",
    ),
    "later_order_revenue": (
        "money",
        None,
        "Purchase revenue from identified customers' orders other than their first observed order.",
    ),
    "identified_revenue_share": ("ratio", None, "Purchase revenue with a customer ID divided by all purchase revenue."),
    "unknown_customer_revenue": (
        "money",
        None,
        "Revenue in the range from orders without a customer id (e.g. no email): neither new nor returning. "
        "new + returning + unknown customer revenue = revenue.",
    ),
    "unknown_customer_orders": ("count", None, "Distinct orders in the range without a customer id."),
    "new_customer_aov": ("money", None, "New-customer revenue / new-customer orders."),
    "returning_customer_aov": ("money", None, "Returning-customer revenue / returning-customer orders."),
    "new_customer_revenue_share": (
        "ratio",
        None,
        "New-customer revenue / revenue from orders before adjustments (new + returning + unknown customer "
        "revenue), so it lies between 0 and 1; null, with a warning, when that base is zero or negative.",
    ),
    "returning_customer_revenue_share": (
        "ratio",
        None,
        "Returning-customer revenue / revenue from orders before adjustments. Uses the same base as "
        "new_customer_revenue_share.",
    ),
    "revenue_per_customer": (
        "money",
        None,
        "Revenue from orders with a customer id (new + returning customer revenue) / customers, over the range.",
    ),
    "repeat_customers": ("count", None, "Customers with two or more distinct orders inside the range."),
    "repeat_rate": (
        "ratio",
        None,
        "Repeat customers / customers: the share of customers ordering in the range who placed two or more "
        "distinct orders inside it. Withheld below 50% identified purchase revenue. Compare only equal-length ranges.",
    ),
    "units": ("number", "quantity", "Sum of the quantity column over the orders in the range (adjustments left out)."),
    "items_per_order": ("number", "quantity", "Units / orders."),
    "discounts": ("money", "discount", "Sum of the discount column over the orders in the range."),
    "discount_rate": (
        "ratio",
        "discount",
        "Discounts / (revenue from orders + discounts): the share of pre-discount sales given away, from summed "
        "totals.",
    ),
}

DEFAULT_METRICS = ["revenue", "adjustments", "orders", "aov", "customers", "new_customers", "returning_customers"]

# Periods still in progress: compared with the same number of days of an earlier period.
TO_DATE_KINDS = ("month_to_date", "quarter_to_date", "year_to_date")
# Whole calendar periods: compared with whole calendar periods, which can differ in length.
CALENDAR_KINDS = ("month", "quarter", "year")

TIME_DIMS = ("day", "week", "month")
NAMED_DIMS = ("day", "week", "month", "product", "category", "customer_type")
COMPARE_MODES = ("prior", "yoy", "none")
SORT_MODES = ("revenue", "delta")

# Metrics a breakdown row can carry. New/returning counts only make sense per time bucket, and only time
# buckets hold adjustment rows (a group breakdown covers orders and reports adjustments once, beside its rows).
_ROW_METRICS = ("revenue", "orders", "aov", "customers", "revenue_per_customer")
_ROW_METRICS_OPTIONAL = ("units", "items_per_order", "discounts", "discount_rate")
_ROW_METRICS_TIME = ("adjustments", "new_customers", "returning_customers")

PERIOD_FORMS = (
    "last-month, this-month, last-quarter, this-quarter, last-year, this-year, "
    "YYYY-MM, YYYY-Qn, YYYY, <N>d (7d, 30d, 90d, 365d, any N), all"
)

_UNKNOWN_REVENUE_DEFINITION = "Amount column used as supplied; tax, shipping and refund treatment not verified."


class QueryError(ValueError):
    """Bad query input (unknown metric, unparseable period, missing column...)."""

    def __init__(self, message: str, kind: str = "bad_input", **details):
        super().__init__(message)
        self.kind = kind
        self.details = details


# ---------------------------------------------------------------------------
# Date helpers
# ---------------------------------------------------------------------------


def _parse_date(value: str | date, option: str) -> date:
    if isinstance(value, date):
        return value
    try:
        return date.fromisoformat(str(value).strip())
    except ValueError:
        raise QueryError(f"{option} must be a date as YYYY-MM-DD, got {value!r}.") from None


def _month_start(d: date) -> date:
    return d.replace(day=1)


def _month_end(d: date) -> date:
    return d.replace(day=calendar.monthrange(d.year, d.month)[1])


def _add_months(d: date, months: int) -> date:
    """First day of the month *months* away from d's month."""
    idx = d.year * 12 + (d.month - 1) + months
    return date(idx // 12, idx % 12 + 1, 1)


def _quarter_start(d: date) -> date:
    return date(d.year, 3 * ((d.month - 1) // 3) + 1, 1)


def _quarter_end(d: date) -> date:
    return _month_end(_add_months(_quarter_start(d), 2))


def _shift_year(d: date, years: int) -> date:
    try:
        return d.replace(year=d.year + years)
    except ValueError:  # Feb 29 -> Feb 28
        return d.replace(year=d.year + years, day=28)


def _month_label(d: date) -> str:
    return f"{calendar.month_name[d.month]} {d.year}"


def _quarter_label(d: date) -> str:
    return f"Q{(d.month - 1) // 3 + 1} {d.year}"


def _span(start: date, end: date) -> str:
    return f"{start.isoformat()} to {end.isoformat()}"


# ---------------------------------------------------------------------------
# Period resolution
# ---------------------------------------------------------------------------


@dataclass
class ResolvedPeriod:
    """A requested range plus what is needed to derive its comparison ranges."""

    range: PeriodRange
    kind: str  # month | quarter | year | month_to_date | quarter_to_date | year_to_date | trailing | custom | all
    note: str | None = None  # e.g. "month to date"

    @property
    def days(self) -> int:
        return (self.range.end - self.range.start).days + 1


def resolve_period(
    period: str | None,
    start: str | date | None,
    end: str | date | None,
    as_of: date,
    data_start: date,
    data_end: date,
) -> ResolvedPeriod:
    """Turn ``--period`` / ``--start`` / ``--end`` into a concrete date range.

    A period that parses but names no real date (year 0, a trailing window of
    more days than a date can hold) is bad input like any other, not a
    failure to load the file.
    """
    try:
        return _resolve_period(period, start, end, as_of, data_start, data_end)
    except QueryError:
        raise
    except (ValueError, OverflowError) as exc:
        raise QueryError(
            f"Unusable --period {period!r} ({exc}). Use one of: {PERIOD_FORMS}.", valid=PERIOD_FORMS
        ) from exc


def _resolve_period(
    period: str | None,
    start: str | date | None,
    end: str | date | None,
    as_of: date,
    data_start: date,
    data_end: date,
) -> ResolvedPeriod:
    """The resolution itself; see :func:`resolve_period`.

    Relative periods are anchored to *as_of* (the last order date unless given).
    ``last-*`` periods are the most recent *complete* calendar period: if
    *as_of* is the final day of its month/quarter/year, that period counts.
    ``this-*`` periods run from the period start to *as_of* (to date).
    """
    if start is not None or end is not None:
        s = _parse_date(start, "--start") if start is not None else data_start
        e = _parse_date(end, "--end") if end is not None else data_end
        if s > e:
            raise QueryError(f"--start ({s}) is after --end ({e}).")
        return ResolvedPeriod(PeriodRange(_span(s, e), s, e), "custom")

    p = (period or "all").strip().lower()

    if p == "all":
        return ResolvedPeriod(PeriodRange("All data", data_start, data_end), "all")

    m = re.fullmatch(r"(\d+)d", p)
    if m:
        n = int(m.group(1))
        if n < 1:
            raise QueryError("Trailing window must be at least 1 day, e.g. 30d.")
        w = trailing_window(as_of, n)
        return ResolvedPeriod(PeriodRange(f"Past {n} days", w.start, w.end), "trailing")

    if p == "last-month":
        anchor = as_of if as_of == _month_end(as_of) else _month_start(as_of) - timedelta(days=1)
        s = _month_start(anchor)
        return ResolvedPeriod(PeriodRange(_month_label(s), s, _month_end(s)), "month")

    if p == "this-month":
        s = _month_start(as_of)
        if as_of == _month_end(as_of):
            return ResolvedPeriod(PeriodRange(_month_label(s), s, as_of), "month")
        total = calendar.monthrange(s.year, s.month)[1]
        note = f"month to date, {as_of.day} of {total} days"
        return ResolvedPeriod(PeriodRange(f"{_month_label(s)} ({note})", s, as_of), "month_to_date", note)

    if p == "last-quarter":
        anchor = as_of if as_of == _quarter_end(as_of) else _quarter_start(as_of) - timedelta(days=1)
        s = _quarter_start(anchor)
        return ResolvedPeriod(PeriodRange(_quarter_label(s), s, _quarter_end(s)), "quarter")

    if p == "this-quarter":
        s = _quarter_start(as_of)
        if as_of == _quarter_end(as_of):
            return ResolvedPeriod(PeriodRange(_quarter_label(s), s, as_of), "quarter")
        elapsed = (as_of - s).days + 1
        total = (_quarter_end(s) - s).days + 1
        note = f"quarter to date, {elapsed} of {total} days"
        return ResolvedPeriod(PeriodRange(f"{_quarter_label(s)} ({note})", s, as_of), "quarter_to_date", note)

    if p == "last-year":
        year = as_of.year if as_of == date(as_of.year, 12, 31) else as_of.year - 1
        return ResolvedPeriod(PeriodRange(str(year), date(year, 1, 1), date(year, 12, 31)), "year")

    if p == "this-year":
        s = date(as_of.year, 1, 1)
        if as_of == date(as_of.year, 12, 31):
            return ResolvedPeriod(PeriodRange(str(as_of.year), s, as_of), "year")
        elapsed = (as_of - s).days + 1
        note = f"year to date, {elapsed} days"
        return ResolvedPeriod(PeriodRange(f"{as_of.year} ({note})", s, as_of), "year_to_date", note)

    m = re.fullmatch(r"(\d{4})-(\d{1,2})", p)
    if m:
        year, month = int(m.group(1)), int(m.group(2))
        if not 1 <= month <= 12:
            raise QueryError(f"Month must be 01-12 in {period!r}.")
        s = date(year, month, 1)
        return ResolvedPeriod(PeriodRange(_month_label(s), s, _month_end(s)), "month")

    m = re.fullmatch(r"(\d{4})-?q([1-4])", p)
    if m:
        s = date(int(m.group(1)), 3 * (int(m.group(2)) - 1) + 1, 1)
        return ResolvedPeriod(PeriodRange(_quarter_label(s), s, _quarter_end(s)), "quarter")

    m = re.fullmatch(r"(\d{4})", p)
    if m:
        year = int(m.group(1))
        return ResolvedPeriod(PeriodRange(str(year), date(year, 1, 1), date(year, 12, 31)), "year")

    raise QueryError(f"Unrecognised --period {period!r}. Use one of: {PERIOD_FORMS}.", valid=PERIOD_FORMS)


def comparison_range(resolved: ResolvedPeriod, mode: str) -> PeriodRange | None:
    """The window *resolved* is compared against, or None when there is none.

    ``prior``: the preceding period. Calendar months, quarters and years
    compare against the previous calendar month, quarter or year, which can
    be shorter or longer (``run_query`` then warns and reports per-day
    changes). To-date periods compare against the same number of days from
    the start of the previous period; when the previous month or quarter is
    shorter than the days elapsed, the returned range is that whole period,
    and ``run_query`` reports the comparison as unavailable because no
    stretch of equal length exists. Year to date compares against the same
    number of days from 1 January of the previous year.
    ``yoy``: one year earlier. Whole months, quarters and years compare with
    the same calendar period; any other range with the same number of days
    starting on the same date a year earlier (so a range that includes
    29 February is not compared with one a day shorter).
    """
    rng, kind = resolved.range, resolved.kind
    if mode == "none" or kind == "all":
        return None

    if mode == "yoy":
        if kind == "month":
            s = _shift_year(rng.start, -1)
            return PeriodRange(_month_label(s), s, _month_end(s))
        if kind == "quarter":
            s = _shift_year(rng.start, -1)
            return PeriodRange(_quarter_label(s), s, _quarter_end(s))
        if kind == "year":
            y = rng.start.year - 1
            return PeriodRange(str(y), date(y, 1, 1), date(y, 12, 31))
        s = _shift_year(rng.start, -1)
        e = s + timedelta(days=resolved.days - 1)
        return PeriodRange(_span(s, e), s, e)

    # mode == "prior"
    if kind == "month":
        s = _add_months(rng.start, -1)
        return PeriodRange(_month_label(s), s, _month_end(s))
    if kind == "quarter":
        s = _add_months(rng.start, -3)
        return PeriodRange(_quarter_label(s), s, _quarter_end(s))
    if kind == "year":
        y = rng.start.year - 1
        return PeriodRange(str(y), date(y, 1, 1), date(y, 12, 31))
    if kind == "month_to_date":
        s = _add_months(rng.start, -1)
        e = s + timedelta(days=resolved.days - 1)
        if e > _month_end(s):
            return PeriodRange(f"{_month_label(s)} (all {(_month_end(s) - s).days + 1} days)", s, _month_end(s))
        return PeriodRange(f"{_month_label(s)} (first {resolved.days} days)", s, e)
    if kind == "quarter_to_date":
        s = _add_months(rng.start, -3)
        e = s + timedelta(days=resolved.days - 1)
        if e > _quarter_end(s):
            return PeriodRange(f"{_quarter_label(s)} (all {(_quarter_end(s) - s).days + 1} days)", s, _quarter_end(s))
        return PeriodRange(f"{_quarter_label(s)} (first {resolved.days} days)", s, e)
    if kind == "year_to_date":
        s = _shift_year(rng.start, -1)
        e = s + timedelta(days=resolved.days - 1)
        return PeriodRange(f"{s.year} (first {resolved.days} days)", s, e)
    if kind == "trailing":
        w = prior_trailing_window(rng.end, resolved.days)
        return PeriodRange(f"Prior {resolved.days} days", w.start, w.end)
    # custom
    e = rng.start - timedelta(days=1)
    s = e - timedelta(days=resolved.days - 1)
    return PeriodRange(_span(s, e), s, e)


# ---------------------------------------------------------------------------
# Computation
# ---------------------------------------------------------------------------


def _order_days(orders: pd.DataFrame) -> pd.Series:
    """Order dates as tz-naive midnight timestamps (same calendar day as ``.dt.date``)."""
    s = orders["order_date"]
    if not pd.api.types.is_datetime64_any_dtype(s):
        s = pd.to_datetime(s, errors="coerce", format="mixed")
    if getattr(s.dt, "tz", None) is not None:
        s = s.dt.tz_localize(None)
    return s.dt.normalize()


def _slice(frame: pd.DataFrame, rng: PeriodRange) -> pd.DataFrame:
    return frame[(frame["_day"] >= pd.Timestamp(rng.start)) & (frame["_day"] <= pd.Timestamp(rng.end))]


def _ratio(num: float, den: float) -> float | None:
    return num / den if den else None


def _range_metrics(orders: pd.DataFrame, frame: pd.DataFrame, rng: PeriodRange, core: dict | None = None) -> dict:
    """Every metric in :data:`METRICS` for one range (unsupported ones are None).

    *orders* is the loaded data as the engine expects it; *frame* is the same
    data with a ``_day`` column, used for the few figures the engine's period
    summary does not carry. *core* is the engine's period summary for *rng*
    when the caller already has it.
    """
    from .review_engine import compute_period_summary, segment_revenue_shares

    if core is None:
        core = compute_period_summary(orders, rng)
    part = _slice(frame, rng)
    sales = part[~part["_is_adj"]]

    revenue = float(core["revenue"])
    adjustments = float(core["adjustments"])
    n_orders = int(core["orders"])
    customers = int(core["customers"])
    shares, _ = segment_revenue_shares(core)

    out: dict[str, float | int | None] = {
        "revenue": revenue,
        "adjustments": adjustments,
        "orders": n_orders,
        "aov": _ratio(revenue - adjustments, n_orders),
        "customers": customers,
        "new_customers": int(core["new_customers"]),
        "returning_customers": int(core["returning_customers"]),
        "new_customer_revenue": float(core["new_customer_revenue"]),
        "returning_customer_revenue": float(core["returning_customer_revenue"]),
        "unknown_customer_revenue": float(core["unknown_customer_revenue"]),
        "unknown_customer_orders": int(core["unknown_customer_orders"]),
        "new_customer_aov": float(core["new_customer_aov"]) if core["new_customer_orders"] else None,
        "returning_customer_aov": float(core["returning_customer_aov"]) if core["returning_customer_orders"] else None,
        "new_customer_revenue_share": shares["new_customer_revenue"],
        "returning_customer_revenue_share": shares["returning_customer_revenue"],
        "revenue_per_customer": _ratio(
            float(core["new_customer_revenue"]) + float(core["returning_customer_revenue"]), customers
        ),
    }

    if customers:
        per_customer = sales.groupby("customer_id")["order_id"].nunique()
        repeat = int((per_customer >= 2).sum())
    else:
        repeat = 0
    out["repeat_customers"] = repeat
    identified = out["new_customer_revenue"] + out["returning_customer_revenue"]
    share, reason = identified_purchase_revenue(float(sales["amount"].sum()), identified)
    out["identified_revenue_share"] = share
    out["_customer_rate_reason"] = reason or (
        "No identified customers purchased in this range." if not customers else None
    )
    out["repeat_rate"] = _ratio(repeat, customers) if not reason else None
    if "_is_first_order" in sales:
        out["first_order_revenue"] = float(sales.loc[sales["_is_first_order"], "amount"].sum())
        out["later_order_revenue"] = float(
            sales.loc[sales["customer_id"].notna() & ~sales["_is_first_order"], "amount"].sum()
        )

    if "quantity" in frame.columns:
        units = None if ROW_TYPE_COLUMN in part and part["_qty"].isna().any() else float(part["_qty"].sum())
        out["units"] = units
        out["items_per_order"] = _ratio(units, n_orders) if units is not None else None
    else:
        out["units"] = None
        out["items_per_order"] = None

    if "discount" in frame.columns:
        discounts = float(part["_disc"].sum())
        out["discounts"] = discounts
        # Same definition as the engine's avg_discount_rate, from summed totals.
        out["discount_rate"] = float(core["avg_discount_rate"]) if n_orders else None
    else:
        out["discounts"] = None
        out["discount_rate"] = None

    return out


def _round_metric(name: str, value, decimals: int = 2):
    if value is None:
        return None
    kind = METRICS[name][0] if name in METRICS else "money"
    if isinstance(value, float) and not math.isfinite(value):
        return None
    if kind == "count":
        return int(value)
    if kind == "ratio":
        return round(float(value), 4)
    return round(float(value), decimals if kind == "money" else 2)


def _change(current, previous) -> float | None:
    """Proportional change; None when either side is missing or the base is zero.

    Zero to zero is no change (0.0), as in review.json; anything else from a
    zero base is undefined.
    """
    if current is None or previous is None:
        return None
    if previous == 0:
        return 0.0 if current == 0 else None
    return round((current - previous) / abs(previous), 4)


def _coverage_block(rng: PeriodRange, data_start: date, data_end: date) -> dict:
    cov = window_coverage(data_start, data_end, rng)
    return {"label": rng.label, **cov}


def _missing_days_text(rng: PeriodRange, data_start: date, data_end: date) -> str:
    parts = []
    if rng.start < data_start:
        last = min(rng.end, data_start - timedelta(days=1))
        parts.append(f"{(last - rng.start).days + 1} day(s) before the start of the data {data_start.isoformat()}")
    if rng.end > data_end:
        first = max(rng.start, data_end + timedelta(days=1))
        parts.append(f"{(rng.end - first).days + 1} day(s) after the end of the data {data_end.isoformat()}")
    return " and ".join(parts)


_DECLARE_HINT = (
    "If the export does cover those days and simply had no orders on them, declare its real range with "
    "--data-start / --data-end."
)


# ---------------------------------------------------------------------------
# Breakdowns
# ---------------------------------------------------------------------------


def _row_metric_names(requested: list[str], frame: pd.DataFrame, time_dim: bool) -> list[str]:
    allowed = list(_ROW_METRICS)
    allowed += [m for m in _ROW_METRICS_OPTIONAL if METRICS[m][1] in frame.columns]
    if time_dim:
        allowed += list(_ROW_METRICS_TIME)
    return ["revenue", "orders"] + [m for m in requested if m in allowed and m not in ("revenue", "orders")]


def _group_aggregate(part: pd.DataFrame, key: str) -> pd.DataFrame:
    """Per-group revenue and adjustments (all rows); orders, customers, units, discounts (orders only)."""
    sales = part[~part["_is_adj"]]
    grouped = part.groupby(key, dropna=False, sort=False)
    by_sale = sales.groupby(key, dropna=False, sort=False)
    agg = pd.DataFrame(
        {
            "revenue": grouped["amount"].sum(),
            "adjustments": grouped["_adj_amount"].sum(),
        }
    )
    agg["orders"] = by_sale["order_id"].nunique().reindex(agg.index).fillna(0).astype(int)
    agg["customers"] = by_sale["customer_id"].nunique().reindex(agg.index).fillna(0).astype(int)
    agg["attributed_revenue"] = by_sale["_attributed_amount"].sum().reindex(agg.index).fillna(0.0)
    if "quantity" in part.columns:
        agg["units"] = grouped["_qty"].sum()
        if ROW_TYPE_COLUMN in part:
            agg["units"] = agg["units"].where(grouped["_qty"].count().eq(grouped.size()))
    if "discount" in part.columns:
        agg["discounts"] = grouped["_disc"].sum()
    return agg


def _finish_row(row: dict, names: list[str], decimals: int) -> dict:
    """Add the derived metrics to a raw aggregate row and keep only *names*."""
    revenue, n_orders, customers = row.get("revenue", 0.0), row.get("orders", 0), row.get("customers", 0)
    adjustments = row.get("adjustments", 0.0) or 0.0
    order_revenue = revenue - adjustments
    derived = {
        "revenue": revenue,
        "adjustments": adjustments,
        "orders": n_orders,
        "customers": customers,
        "aov": _ratio(order_revenue, n_orders),
        # Revenue without a customer id has no customer to divide by.
        "revenue_per_customer": _ratio(row.get("attributed_revenue", order_revenue), customers),
        "units": row.get("units"),
        "items_per_order": _ratio(row["units"], n_orders) if pd.notna(row.get("units")) else None,
        "discounts": row.get("discounts"),
        "discount_rate": (
            _ratio(row["discounts"], order_revenue + row["discounts"]) if row.get("discounts") is not None else None
        ),
        "new_customers": row.get("new_customers"),
        "returning_customers": row.get("returning_customers"),
    }
    return {name: _round_metric(name, derived[name], decimals) for name in names}


def _bucket_keys(days: pd.Series, by: str) -> pd.Series:
    """Bucket start timestamp for each day (day itself, Monday of the week, first of the month)."""
    if by == "day":
        return days
    if by == "week":
        return days - pd.to_timedelta(days.dt.day_of_week, unit="D")
    return days.dt.to_period("M").dt.to_timestamp()


def _time_breakdown(
    frame: pd.DataFrame,
    first_day: pd.Series,
    rng: PeriodRange,
    by: str,
    names: list[str],
    data_start: date,
    data_end: date,
    decimals: int,
) -> dict:
    lo, hi = max(rng.start, data_start), min(rng.end, data_end)
    if lo > hi:
        return {"by": by, "metrics": names, "rows": []}

    part = _slice(frame, PeriodRange("", lo, hi)).copy()
    part["_bucket"] = _bucket_keys(part["_day"], by)
    agg = _group_aggregate(part, "_bucket")

    # New customers per bucket: customers whose first order in the data lands in it.
    firsts = first_day[(first_day >= pd.Timestamp(lo)) & (first_day <= pd.Timestamp(hi))]
    new_counts = _bucket_keys(firsts, by).value_counts()

    all_days = pd.Series(pd.date_range(lo, hi, freq="D"))
    span = all_days.groupby(_bucket_keys(all_days, by)).agg(["min", "max", "count"])

    rows = []
    for bucket, (first, last, n_days) in span.iterrows():
        raw = (
            agg.loc[bucket].to_dict()
            if bucket in agg.index
            else {"revenue": 0.0, "adjustments": 0.0, "orders": 0, "customers": 0}
        )
        if bucket not in agg.index:
            if "quantity" in frame.columns:
                raw["units"] = 0.0
            if "discount" in frame.columns:
                raw["discounts"] = 0.0
        new = int(new_counts.get(bucket, 0))
        raw["new_customers"] = new
        raw["returning_customers"] = int(raw["customers"]) - new
        row: dict = {"key": bucket.strftime("%Y-%m") if by == "month" else bucket.date().isoformat()}
        if by != "day":
            full = 7 if by == "week" else calendar.monthrange(bucket.year, bucket.month)[1]
            row["start"], row["end"] = first.date().isoformat(), last.date().isoformat()
            row["days"] = int(n_days)
            row["partial"] = bool(n_days < full)
        row.update(_finish_row(raw, names, decimals))
        rows.append(row)
    return {"by": by, "metrics": names, "rows": rows}


def _group_column(frame: pd.DataFrame, by: str) -> str:
    """Resolve a non-time ``--by`` value to a column of *frame* (adding ``_customer_type`` lazily elsewhere)."""
    if by == "product":
        for candidate in ("product_name", "sku", "product", "product_id"):
            if candidate in frame.columns:
                return candidate
        raise QueryError(
            "--by product needs a product column (product name or SKU); none was found in this file.",
            kind="missing_column",
        )
    if by == "category":
        if "category" not in frame.columns:
            raise QueryError("--by category needs a category column; none was found.", kind="missing_column")
        return "category"
    if by in frame.columns and not by.startswith("_"):
        return by
    lowered = {c.lower(): c for c in frame.columns if not c.startswith("_")}
    if by.lower() in lowered:
        return lowered[by.lower()]
    available = sorted(c for c in frame.columns if not c.startswith("_"))
    raise QueryError(
        f"Cannot break down by {by!r}. Use one of {', '.join(NAMED_DIMS)} or a column in the data: "
        f"{', '.join(available)}.",
        valid=list(NAMED_DIMS) + available,
    )


def _with_customer_type(part: pd.DataFrame, first_day: pd.Series, rng: PeriodRange) -> pd.DataFrame:
    """Label each row new / returning / unknown.

    new: the customer's first order in the data is inside *rng*; returning: it
    is earlier; unknown: the row has no customer id.
    """
    part = part.copy()
    fo = part["customer_id"].map(first_day)
    is_new = (fo >= pd.Timestamp(rng.start)) & (fo <= pd.Timestamp(rng.end))
    part["_customer_type"] = np.where(part["customer_id"].isna(), "unknown", np.where(is_new, "new", "returning"))
    if ROW_TYPE_COLUMN in part:
        part.loc[part["_is_adj"], "_customer_type"] = "adjustments"
    return part


def _group_breakdown(
    frame: pd.DataFrame,
    first_day: pd.Series,
    rng: PeriodRange,
    by: str,
    names: list[str],
    top: int,
    sort: str,
    cmp_rng: PeriodRange | None,
    total_revenue: float,
    decimals: int,
    adjustments: float = 0.0,
    comparison_reason: str | None = None,
) -> dict:
    """Group ledger revenue by the row's attributes, or report legacy adjustments alongside the groups."""
    ledger = ROW_TYPE_COLUMN in frame
    sales = frame if ledger else frame[~frame["_is_adj"]]
    part = _slice(sales, rng)
    prior = _slice(sales, cmp_rng) if cmp_rng is not None else None

    if by == "customer_type":
        col = "_customer_type"
        part = _with_customer_type(part, first_day, rng)
        if prior is not None:
            prior = _with_customer_type(prior, first_day, cmp_rng)
    else:
        col = _group_column(frame, by)

    agg = _group_aggregate(part, col)
    if prior is not None:
        prior_rev = prior.groupby(col, dropna=False, sort=False)["amount"].sum().rename("prior_revenue")
        if ledger and "units" in agg:
            unknown_units = agg.index[agg["units"].isna()]
        agg = agg.join(prior_rev, how="outer").fillna(0)
        if ledger and "units" in agg:
            agg.loc[unknown_units, "units"] = np.nan
        agg["revenue_delta"] = agg["revenue"] - agg["prior_revenue"]

    if sort == "delta" and prior is not None:
        order = agg["revenue_delta"].abs().sort_values(ascending=False, kind="stable").index
    else:
        order = agg["revenue"].sort_values(ascending=False, kind="stable").index
    agg = agg.loc[order]

    share_base = total_revenue
    share_reason = None
    if ledger:
        share_groups = (
            agg["revenue"].drop(index="adjustments", errors="ignore") if by == "customer_type" else agg["revenue"]
        )
        share_base = float(share_groups.sum())
        if share_base <= 0 or (share_groups < 0).any():
            share_reason = "Revenue shares require a positive total and nonnegative group revenue."
    total_groups = len(agg)
    shown = agg.head(top) if top and top > 0 else agg

    rows = []
    for key, raw in shown.iterrows():
        raw = raw.to_dict()
        row: dict = {"key": None if pd.isna(key) else (key.item() if hasattr(key, "item") else key)}
        row.update(_finish_row(raw, names, decimals))
        share = None
        if share_base > 0 and not share_reason and not (ledger and by == "customer_type" and key == "adjustments"):
            share = _round_metric("repeat_rate", _ratio(raw["revenue"], share_base))
        row["revenue_share"] = share
        if prior is not None:
            row["prior_revenue"] = round(float(raw["prior_revenue"]), decimals)
            row["revenue_delta"] = round(float(raw["revenue_delta"]), decimals)
            row["revenue_change"] = _change(raw["revenue"], raw["prior_revenue"])
        elif comparison_reason:
            row.update(prior_revenue=None, revenue_delta=None, revenue_change=None)
        rows.append(row)

    out: dict = {"by": by, "metrics": names, "rows": rows}
    if col not in ("_customer_type", by):
        out["column"] = col
    omitted = total_groups - len(shown)
    if omitted > 0:
        rest = agg["revenue"].iloc[len(shown) :]
        omitted_revenue = float(rest.sum())
        share_revenue = (
            rest.drop(index="adjustments", errors="ignore").sum()
            if ledger and by == "customer_type"
            else (omitted_revenue)
        )
        out["truncated"] = {
            "total_groups": int(total_groups),
            "shown": int(len(shown)),
            "omitted_groups": int(omitted),
            "omitted_revenue": round(omitted_revenue, decimals),
            "omitted_revenue_share": (
                _round_metric("repeat_rate", _ratio(share_revenue, share_base)) if not share_reason else None
            ),
        }
    if share_reason:
        out["revenue_share_reason"] = share_reason
    if adjustments and not ledger:
        out["adjustments"] = round(float(adjustments), decimals)
    if comparison_reason:
        out["comparison_reason"] = comparison_reason
    out["sorted_by"] = "revenue_delta" if (sort == "delta" and prior is not None) else "revenue"
    return out


# ---------------------------------------------------------------------------
# Entry point
# ---------------------------------------------------------------------------


def parse_metrics(metrics: str | list[str] | None) -> list[str]:
    """Validate a comma-separated metric list; unknown names raise :class:`QueryError`."""
    if metrics is None or metrics == "" or metrics == []:
        return list(DEFAULT_METRICS)
    names = metrics.split(",") if isinstance(metrics, str) else list(metrics)
    names = [n.strip().lower().replace("-", "_") for n in names if n and n.strip()]
    if names == ["all"]:
        return list(METRICS)
    unknown = [n for n in names if n not in METRICS]
    if unknown:
        raise QueryError(
            f"Unknown metric(s): {', '.join(unknown)}. Valid metrics: {', '.join(METRICS)}.",
            kind="unknown_metric",
            unknown=unknown,
            valid=list(METRICS),
        )
    return list(dict.fromkeys(names))


def run_query(
    orders: pd.DataFrame,
    *,
    period: str | None = None,
    start: str | date | None = None,
    end: str | date | None = None,
    metrics: str | list[str] | None = None,
    by: str | None = None,
    top: int = 10,
    compare: str = "prior",
    as_of: str | date | None = None,
    sort: str = "revenue",
    data_start: str | date | None = None,
    data_end: str | date | None = None,
    reference_date: date | None = None,
) -> dict:
    """Answer one focused question over *orders* and return a JSON-ready dict.

    *orders* is the frame returned by :func:`claude_ecom.loader.load_orders`
    (columns ``order_id``, ``order_date``, ``customer_id``, ``amount``; optional
    ``quantity``, ``discount``, ``is_adjustment``, product columns). See the
    module docstring and ``ecom query --help`` for the meaning of each
    argument. *as_of*: data after this date is ignored everywhere, and
    relative periods are anchored to it. *data_start* / *data_end*: the range
    the export really covers, when wider than the first and last order date.
    *reference_date* anchors relative periods without extending data coverage.
    """
    names = parse_metrics(metrics)
    compare = (compare or "prior").strip().lower()
    if compare not in COMPARE_MODES:
        raise QueryError(f"--compare must be one of {', '.join(COMPARE_MODES)}, got {compare!r}.")
    sort = (sort or "revenue").strip().lower()
    if sort not in SORT_MODES:
        raise QueryError(f"--sort must be one of {', '.join(SORT_MODES)}, got {sort!r}.")
    by = by.strip() if by else None
    by_key = by.lower().replace("-", "_") if by else None
    if by_key in NAMED_DIMS:
        by = by_key
    if top is not None and top < 0:
        raise QueryError("--top must be 0 (no limit) or a positive number.")

    try:
        require_single_currency(orders)
    except MixedCurrencyError as exc:
        raise QueryError(str(exc), kind="mixed_currency", currencies=exc.currencies) from None
    attrs = dict(getattr(orders, "attrs", {}) or {})
    validate_row_types(orders)
    ledger = ROW_TYPE_COLUMN in orders
    decimals = currency_decimals(attrs.get("currency"))
    warnings: list[dict] = []
    for w in attrs.get("load_warnings") or []:
        warnings.append(w if isinstance(w, dict) else {"type": "load", "message": str(w)})

    def historical_status_without_rows() -> list[dict]:
        if not (as_of and attrs.get("shopify_status_history")):
            return []
        cutoff = _parse_date(as_of, "--as-of")
        start_day = _parse_date(data_start, "--data-start") if data_start else date.min
        history = shopify_historical_status_warning(attrs, start_day, cutoff, historical=True)
        return [history] if history else []

    if orders.empty and warnings:
        raise QueryError(
            "No usable order rows remain after loading.",
            kind="no_data",
            warnings=[*warnings, *historical_status_without_rows()],
        )

    frame = orders.copy()
    frame.attrs = {}
    frame["_day"] = _order_days(frame)
    bad_dates = int(frame["_day"].isna().sum())
    if bad_dates:
        warnings.append(
            {"type": "invalid_dates", "message": f"{bad_dates} row(s) have no usable order date and are ignored."}
        )
        frame = frame[frame["_day"].notna()]
        orders = orders.loc[frame.index]
    if frame.empty:
        raise QueryError("The file has no rows with a usable order date.", kind="no_data")

    # --as-of drops every row after it (all periods, comparisons and breakdowns see the same data);
    # --data-start / --data-end widen the range that counts as covered. Same rule as ecom review.
    try:
        orders, drange = apply_data_range(orders, data_start=data_start, data_end=data_end, as_of=as_of)
    except DataRangeError as exc:
        history = historical_status_without_rows()
        if history:
            raise QueryError(str(exc), warnings=[*warnings, *history]) from None
        raise QueryError(str(exc)) from None
    frame = frame.loc[orders.index]
    if frame.empty or drange is None:
        raise QueryError("No rows with a usable order date remain on or before --as-of.", kind="no_data")

    adj = adjustment_mask(frame)
    frame["_is_adj"] = adj
    frame["_adj_amount"] = frame["amount"].where(adj, 0.0)
    frame["_attributed_amount"] = frame["amount"].where(frame["customer_id"].notna() & ~adj, 0.0)
    if "quantity" in frame.columns:
        frame["_qty"] = pd.to_numeric(frame["quantity"], errors="coerce").where(~adj, 0.0)
    if "discount" in frame.columns:
        frame["_disc"] = pd.to_numeric(frame["discount"], errors="coerce").where(~adj, 0.0)

    if {"first_order_revenue", "later_order_revenue"}.intersection(names):
        purchases = frame.loc[~adj, ["customer_id", "order_id", "_day"]]
        first = first_purchase_orders(
            purchases.groupby(["customer_id", "order_id"], sort=False, as_index=False)["_day"].min(),
            day_column="_day",
        ).set_index("customer_id")["order_id"]
        frame["_is_first_order"] = frame["order_id"].eq(frame["customer_id"].map(first)).fillna(False)

    # From here on data_start / data_end are the resolved range (declared, or first/last order, cut at --as-of).
    data_start, data_end = drange.bounds
    anchor = drange.as_of or reference_date or data_end
    if drange.as_of:
        warnings.append(
            {
                "type": "as_of",
                "message": f"Data after {drange.as_of.isoformat()} (--as-of) is ignored everywhere: every range, "
                f"comparison and breakdown uses the data up to that day, which ends {data_end.isoformat()}.",
            }
        )

    resolved = resolve_period(period, start, end, anchor, data_start, data_end)
    rng = resolved.range
    status_warning = shopify_historical_status_warning(
        attrs,
        date.min if resolved.kind == "all" and not drange.declared_start else rng.start,
        drange.as_of if resolved.kind == "all" and drange.as_of else rng.end,
        historical=bool(drange.as_of)
        or (resolved.kind != "all" and rng.end.isoformat() < (attrs.get("shopify_export_last_order") or "")),
    )
    if status_warning:
        warnings.append(status_warning)
    range_block = _coverage_block(rng, data_start, data_end)
    if resolved.note:
        range_block["to_date"] = True
        warnings.append(
            {
                "type": "partial_period",
                "message": f"{rng.label} is a period still in progress ({resolved.note}). It is not comparable "
                "with a complete period, so a comparison covers the same number of days of an earlier period "
                "(see comparison.range), or is unavailable when no such stretch exists.",
            }
        )
    in_data = range_block["days_covered"] > 0
    if not in_data:
        warnings.append(
            {
                "type": "range_outside_data",
                "message": f"The requested range {_span(rng.start, rng.end)} lies entirely outside the data "
                f"({data_start.isoformat()} to {data_end.isoformat()}). Its figures are unknown, not zero, "
                "so every metric is null.",
            }
        )
    elif range_block["days_covered"] < range_block["days"]:
        missing = _missing_days_text(rng, data_start, data_end)
        warnings.append(
            {
                "type": "partial_range",
                "message": f"The requested range {_span(rng.start, rng.end)} is only partly inside the data "
                f"({range_block['days_covered']} of {range_block['days']} days): {missing}. "
                f"Figures cover the days in the data only. {_DECLARE_HINT}",
            }
        )

    # --- metrics -----------------------------------------------------------
    from .review_engine import _compute_drivers, compute_period_summary, customer_split_comparison

    current_core = compute_period_summary(orders, rng)
    current = _range_metrics(orders, frame, rng, core=current_core)
    for name in names:
        required = METRICS[name][1]
        if required and required not in frame.columns:
            warnings.append(
                {
                    "type": "metric_unavailable",
                    "metric": name,
                    "message": f"{name} needs a {required} column, which this file does not have.",
                }
            )

    def warn_customer_rate(values, label):
        reason = values["_customer_rate_reason"]
        if reason and (
            "repeat_rate" in names
            or ("identified_revenue_share" in names and values["identified_revenue_share"] is None)
        ):
            warnings.append({"type": "customer_identification", "message": f"{label}: {reason}"})

    if in_data:
        warn_customer_rate(current, "Requested range")
    if not in_data:
        current = {name: None for name in METRICS}
    metrics_out = {name: _round_metric(name, current[name], decimals) for name in names}
    uses_quantity = ledger and "quantity" in frame and bool({"units", "items_per_order"}.intersection(names))

    def warn_missing_quantity(range_name: str, affected: PeriodRange) -> None:
        warnings.append(
            {
                "type": "missing_quantity",
                "message": f"Units and items per order are null in the {range_name} "
                f"({_span(affected.start, affected.end)}) because a purchase row has no quantity.",
            }
        )

    if uses_quantity and in_data and current["units"] is None:
        warn_missing_quantity("requested range", rng)

    # --- comparison --------------------------------------------------------
    cmp_rng = comparison_range(resolved, compare)
    usable_cmp: PeriodRange | None = None
    split = None
    split_metrics = {
        name
        for name in names
        if name.startswith(("new_", "returning_")) or name in {"first_order_revenue", "later_order_revenue"}
    }
    if compare == "none":
        comparison = {"type": "none", "available": False, "reason": "No comparison requested."}
    elif cmp_rng is None:
        comparison = {
            "type": compare,
            "available": False,
            "range": None,
            "reason": "The range is the whole dataset, so there is no earlier period in the data to compare with.",
            "metrics": None,
            "change": {name: None for name in names},
            "drivers": None,
        }
    else:
        cmp_block = _coverage_block(cmp_rng, data_start, data_end)
        reason = None
        if not in_data:
            reason = "The requested range lies entirely outside the data, so there is nothing to compare."
        elif not range_block["complete"]:
            reason = (
                f"The requested range is only partly inside the data ({range_block['days_covered']} of "
                f"{range_block['days']} days, and {missing_days_rule(range_block['days'])}), "
                "so comparing it with an earlier period would mislead. Use a range that ends on or before the end "
                f"of the data ({data_end.isoformat()}) for a like-for-like comparison."
            )
        elif resolved.kind in TO_DATE_KINDS and cmp_block["days"] != resolved.days:
            reason = (
                f"{rng.label} has run for {resolved.days} days, but {cmp_rng.label.split(' (')[0]} has only "
                f"{cmp_block['days']}, so the earlier period holds no stretch of equal length to compare with, and "
                "comparing unequal day counts would show a change made by the calendar alone. For a like-for-like "
                f"comparison use --compare yoy or a trailing window (--period {resolved.days}d)."
            )
        elif not cmp_block["complete"]:
            reason = (
                f"The comparison window {_span(cmp_rng.start, cmp_rng.end)} is only partly inside the data "
                f"({data_start.isoformat()} to {data_end.isoformat()}): {cmp_block['days_covered']} of its "
                f"{cmp_block['days']} days, and {missing_days_rule(cmp_block['days'])}. Days "
                f"outside the data are unknown, not zero, so no change is reported. {_DECLARE_HINT}"
            )
        if reason is None:
            usable_cmp = cmp_rng
            previous_core = compute_period_summary(orders, cmp_rng)
            previous = _range_metrics(orders, frame, cmp_rng, core=previous_core)
            warn_customer_rate(previous, "Comparison range")
            if uses_quantity and previous["units"] is None:
                warn_missing_quantity("comparison range", cmp_rng)
            split = customer_split_comparison(data_start, cmp_rng.start, resolved.days)
            # Use the same customer history rule for segment changes and the revenue decomposition.
            drivers = _compute_drivers(
                current_core,
                previous_core,
                split_comparable=split["available"],
                decimals=decimals,
            )
            comparison = {
                "type": compare,
                "available": True,
                "range": cmp_block,
                "reason": None,
                "metrics": {name: _round_metric(name, previous[name], decimals) for name in names},
                "change": {
                    name: None
                    if name in split_metrics and not split["available"]
                    else _change(current[name], previous[name])
                    for name in names
                },
                "drivers": drivers,
                "new_vs_returning_comparison": split,
            }
            days, cmp_days = resolved.days, cmp_block["days"]
            if cmp_days != days:
                # Whole calendar periods of different length (31 vs 28 days): the totals differ by length alone.
                per_day = {
                    key: _change(
                        None if current[key] is None else current[key] / days,
                        None if previous[key] is None else previous[key] / cmp_days,
                    )
                    for key in ("revenue", "orders")
                }
                comparison["per_day_change"] = per_day
                rev_text = f"{per_day['revenue']:+.1%}" if per_day["revenue"] is not None else "undefined"
                warnings.append(
                    {
                        "type": "unequal_period_length",
                        "message": f"{rng.label} has {days} days and {cmp_rng.label} has {cmp_days}, so totals "
                        "such as revenue and orders differ by the length of the periods alone. Per day, revenue "
                        f"changed {rev_text} (comparison.per_day_change); compare per-day figures, or use a "
                        "trailing window of equal length.",
                    }
                )
        else:
            comparison = {
                "type": compare,
                "available": False,
                "range": cmp_block,
                "reason": reason,
                "metrics": None,
                "change": {name: None for name in names},
                "drivers": None,
            }

    # --- new-vs-returning caveat ------------------------------------------
    uses_new_split = bool(split_metrics) or by == "customer_type"
    history_days = (max(rng.start, data_start) - data_start).days
    if uses_new_split and history_days < 365 and resolved.kind != "all":
        warnings.append(
            {
                "type": "short_customer_history",
                "message": f"New vs returning is judged from the supplied data, which starts {data_start.isoformat()} "
                f"({history_days} days before this range). Customers who first bought before then count as new.",
            }
        )
    elif uses_new_split and resolved.kind == "all":
        warnings.append(
            {
                "type": "short_customer_history",
                "message": "Over the whole dataset every customer's first order is inside the range, so all "
                "customers count as new. Use a shorter period to split new from returning.",
            }
        )
    split_reason = split["reason"] if split else None
    if uses_new_split and split_reason:
        warnings.append({"type": "comparison_customer_history", "message": split_reason})
    order_revenue = None
    if in_data:
        order_revenue = float(current["revenue"]) - float(current["adjustments"])
    if uses_new_split and in_data and current["unknown_customer_orders"]:
        unknown_revenue = float(current["unknown_customer_revenue"])
        share = _ratio(unknown_revenue, order_revenue) if order_revenue and order_revenue > 0 else None
        share_text = f", {share:.1%} of revenue from orders" if share is not None and math.isfinite(share) else ""
        warnings.append(
            {
                "type": "unattributed_revenue",
                "message": f"{current['unknown_customer_orders']} order(s) in the range have no customer id "
                f"(revenue {unknown_revenue:,.{decimals}f}{share_text}). They count toward revenue and orders but "
                "are neither new nor returning, so new + returning customer revenue falls short of revenue (before "
                "adjustments) by that amount (metric unknown_customer_revenue).",
            }
        )
    if in_data and current_core["adjustment_count"]:
        adj_total = float(current_core["adjustments"])
        adjustment_message = (
            f"{current_core['adjustment_count']} order(s) have post-order sales in the range "
            f"({adj_total:,.{decimals}f}). {POST_ORDER_DEFINITION}"
            if ledger
            else (
                f"{current_core['adjustment_count']} refund or cancellation document(s) with their own "
                f"order id fall in the range, totalling {adj_total:,.{decimals}f} (metric adjustments). "
                "They are included in revenue but are not orders: orders, customers, units, AOV and revenue shares "
                "leave them out, "
                "and new + returning + unknown customer revenue + adjustments = revenue."
            )
        )
        warnings.append({"type": "adjustments", "message": adjustment_message})
    unavailable_shares = [
        name
        for name in ("new_customer_revenue_share", "returning_customer_revenue_share")
        if name in names and current[name] is None
    ]
    if in_data and unavailable_shares:
        from .review_engine import segment_revenue_shares

        for name in unavailable_shares:
            warnings.append(
                {
                    "type": "share_undefined",
                    "metric": name,
                    "message": segment_revenue_shares(current_core)[1] or "The share is undefined for this range.",
                }
            )

    # --- breakdown ---------------------------------------------------------
    breakdown = None
    if by:
        first_day = frame.loc[~frame["_is_adj"]].groupby("customer_id")["_day"].min()
        if by in TIME_DIMS:
            row_names = _row_metric_names(names, frame, time_dim=True)
            breakdown = _time_breakdown(frame, first_day, rng, by, row_names, data_start, data_end, decimals)
            if len(breakdown["rows"]) > 120:
                warnings.append(
                    {
                        "type": "many_rows",
                        "message": f"{len(breakdown['rows'])} {by} rows returned; a coarser --by (week or month) "
                        "is usually easier to read.",
                    }
                )
        else:
            row_names = _row_metric_names(names, frame, time_dim=False)
            group_reason = split_reason if by == "customer_type" else None
            group_cmp = None if group_reason else usable_cmp
            if sort == "delta" and group_cmp is None:
                warnings.append(
                    {
                        "type": "sort_fallback",
                        "message": "--sort delta needs an available comparison; rows are sorted by revenue instead.",
                    }
                )
            breakdown = _group_breakdown(
                frame,
                first_day,
                rng,
                by,
                row_names,
                top,
                sort,
                group_cmp,
                order_revenue or 0.0,
                decimals,
                adjustments=float(current_core["adjustments"]) if in_data else 0.0,
                comparison_reason=group_reason,
            )
        skipped = [n for n in names if n not in breakdown["metrics"]]
        if skipped:
            breakdown["not_broken_down"] = skipped

    # --- definitions -------------------------------------------------------
    defined = list(names)
    if breakdown:
        defined += [m for m in breakdown["metrics"] if m not in defined]
    definitions = {name: METRICS[name][2] for name in defined}
    if ledger:
        if "adjustments" in definitions:
            definitions["adjustments"] = POST_ORDER_DEFINITION
        if "orders" in definitions:
            definitions["orders"] = "Distinct order ids on purchase rows in the range."
        if "unknown_customer_revenue" in definitions:
            definitions["unknown_customer_revenue"] = "Purchase revenue from orders without a customer id."
    if breakdown and by not in TIME_DIMS:
        definitions["breakdown.orders"] = (
            "Distinct orders containing the group; an order spanning several groups is counted in each."
        )
        definitions["breakdown.revenue_share"] = (
            "Group revenue / revenue from orders in the range (before adjustments); null when that is zero."
        )
        if ledger and by != "customer_type":
            definitions["breakdown.revenue_share"] = "Group net revenue divided by total net revenue."
        if "adjustments" in breakdown:
            definitions["breakdown.adjustments"] = (
                "Adjustment rows in the range (refund or cancellation documents with their own order id), left out "
                "of the group rows: rows + truncated.omitted_revenue + adjustments = revenue."
            )
        if by != "customer_type" and "aov" in breakdown["metrics"]:
            definitions["breakdown.aov"] = (
                "Group revenue / orders containing the group: revenue per order from this group, "
                "not the value of the whole order."
            )
    if comparison.get("drivers"):
        definitions["comparison.drivers"] = (
            "revenue_delta (revenue minus comparison revenue) split four ways, adding up to it exactly: "
            "adjustment_effect = change in adjustments (refunds with their own id); the rest splits the change in "
            "revenue from orders: volume_effect = change in orders at the comparison AOV; mix_effect = shift in the "
            "share of orders between new, returning and no-customer-id orders, each valued at its comparison AOV; "
            "aov_effect = change in AOV within those segments. mix_effect is null when less than one range length "
            "of data precedes the comparison range (new vs returning is then not comparable); aov_effect then "
            "holds the whole change in AOV. Same calculation as review.json drivers."
        )
        if ledger:
            definitions["comparison.drivers"] = definitions["comparison.drivers"].replace(
                "refunds with their own id", "post-order sales"
            )
    if ledger and breakdown and "aov" in breakdown["metrics"] and by not in TIME_DIMS:
        definitions["breakdown.aov"] = "Group purchase revenue divided by orders containing the group."
    if comparison.get("per_day_change"):
        definitions["comparison.per_day_change"] = (
            "Change in revenue per day and orders per day, given when the range and the comparison range have "
            "different numbers of days (whole calendar months, quarters or years)."
        )
    if by == "customer_type":
        definitions["customer_type"] = (
            "new = the customer's first order in the supplied data is inside the range; returning = it is earlier; "
            "unknown = orders without a customer id."
        )
        if ledger:
            definitions["customer_type"] += " Post-order sales are reported under adjustments."

    grain = attrs.get("grain")
    if not grain:
        grain = "line_item" if frame["order_id"].duplicated().any() else "order"

    first_purchase, last_purchase = drange.first_order.isoformat(), drange.last_order.isoformat()
    if ledger:
        purchase_days = frame.loc[~frame["_is_adj"], "_day"]
        first_purchase = purchase_days.min().date().isoformat() if len(purchase_days) else None
        last_purchase = purchase_days.max().date().isoformat() if len(purchase_days) else None

    result = {
        "range": range_block,
        "data": {
            # The range treated as covered: --data-start / --data-end when declared, else the first and last
            # order date; never past --as-of.
            "start": data_start.isoformat(),
            "end": data_end.isoformat(),
            "first_order_date": first_purchase,
            "last_order_date": last_purchase,
            "declared_start": drange.declared_start.isoformat() if drange.declared_start else None,
            "declared_end": drange.declared_end.isoformat() if drange.declared_end else None,
            "as_of": anchor.isoformat(),
            "currency": attrs.get("currency"),
            "revenue_definition": attrs.get("revenue_definition") or _UNKNOWN_REVENUE_DEFINITION,
            "revenue_basis": attrs.get("revenue_basis") or "unknown",
            "grain": grain,
            "rows": int(len(frame)),
            **(
                {key: attrs[key] for key in ("source_format", "timezone", "synced_through") if key in attrs}
                if ledger
                else {}
            ),
        },
        "metrics": metrics_out,
        "comparison": comparison,
    }
    if breakdown is not None:
        result["breakdown"] = breakdown
    result["definitions"] = definitions
    result["warnings"] = warnings
    return json_safe(result)


def json_safe(obj):
    """Recursively convert numpy/pandas scalars and replace NaN/Infinity with None."""
    if isinstance(obj, dict):
        return {str(k): json_safe(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple)):
        return [json_safe(v) for v in obj]
    if isinstance(obj, (np.bool_, bool)):
        return bool(obj)
    if isinstance(obj, np.integer):
        return int(obj)
    if isinstance(obj, (np.floating, float)):
        value = float(obj)
        return value if math.isfinite(value) else None
    if isinstance(obj, (pd.Timestamp, date)):
        return obj.isoformat()
    if obj is pd.NaT:
        return None
    return obj


def error_payload(exc: Exception) -> dict:
    """The ``{"error": ...}`` document printed for a failed query."""
    if isinstance(exc, QueryError):
        body = {"type": exc.kind, "message": str(exc)}
        body.update(json_safe(exc.details))
    elif isinstance(exc, FileNotFoundError):
        body = {"type": "file_not_found", "message": f"File not found: {exc.filename or exc}"}
    else:
        body = {"type": "load_failed", "message": str(exc) or exc.__class__.__name__}
    return {"error": body}
