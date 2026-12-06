"""Price and discount analysis.

Adjustment rows (refund or cancellation documents with their own order id,
see :data:`claude_ecom.metrics.ADJUSTMENT_COLUMN`) are not orders and are
left out of every analysis here.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from datetime import date

import numpy as np
import pandas as pd

from .metrics import drop_adjustments
from .periods import complete_month_span, data_date_range, month_index, month_label


@dataclass
class DiscountResult:
    """Discount dependency analysis output.

    ``discount_rate_trend`` is ``None`` when it cannot be measured, with the
    reason in ``trend_reason``; ``trend_months`` lists the complete months
    the trend line was fitted on.
    """

    avg_discount_rate: float
    discounted_order_ratio: float
    discount_rate_trend: str | None  # "increasing", "stable", "decreasing", or None
    monthly_discount_rates: dict
    trend_months: list[str] = field(default_factory=list)
    trend_reason: str | None = None
    currency_unit: float = 0.01


@dataclass
class MarginResult:
    """Margin analysis output."""

    overall_margin: float
    margin_by_category: dict
    negative_margin_categories: list[str]


@dataclass
class ThresholdResult:
    """Free-shipping threshold analysis output.

    ``orders_in_band`` is the number of orders valued from 80% of the
    suggested threshold up to (not including) the threshold, and
    ``orders_in_band_share`` their share of all orders. ``potential_aov_lift``
    is the average gap of those orders to the threshold, divided by AOV.
    """

    current_aov: float
    suggested_threshold: float
    orders_below_threshold_pct: float
    potential_aov_lift: float
    orders_in_band: int = 0
    orders_in_band_share: float = 0.0


# Orders up to this fraction below the suggested threshold form the band the check measures.
FREE_SHIPPING_BAND = 0.2
# Below either minimum the band says nothing about the store, and the check is "na": the average gap of a
# handful of orders is noise, and a level that only a sliver of orders sits under barely moves AOV whatever
# the gap.
MIN_BAND_ORDERS = 10
MIN_BAND_SHARE = 0.05


# The discount trend line needs at least this many complete calendar months with sales.
MIN_TREND_MONTHS = 3
# Slope of the monthly discount rate, per month, beyond which the trend is "increasing" or "decreasing".
TREND_SLOPE = 0.005


def currency_unit(*columns: pd.Series) -> float:
    """The smallest currency step the money columns are written in, inferred from the data.

    1 for amounts in whole units (a yen store has no minor unit), 0.01 for
    cents, 0.001 for three-decimal currencies: the fewest decimal places
    (0 to 4) that every non-zero value needs. Values below a millionth are
    float residue and are ignored, as is the residue in the last digits of
    any value. Nothing is assumed about the currency itself.
    """
    parts = [pd.to_numeric(c, errors="coerce").to_numpy(dtype=float) for c in columns]
    values = np.abs(np.concatenate(parts)) if parts else np.array([])
    values = values[np.isfinite(values) & (values > 1e-6)]
    if values.size == 0:
        return 1.0
    for decimals in range(5):
        scaled = values * 10.0**decimals
        if np.all(np.abs(scaled - np.round(scaled)) <= 1e-6 + 8 * np.spacing(scaled)):
            return 10.0**-decimals
    return 1e-4


def discount_dependency(orders: pd.DataFrame, *, data_range: tuple[date, date] | None = None) -> DiscountResult:
    """Analyse discount dependency across orders.

    * ``discounted_order_ratio``: share of orders whose discount, summed over
      their lines, exceeds half the smallest currency unit of the data
      (:func:`currency_unit` of the order totals of amount and discount), so
      float residue never makes an order count as discounted.
    * ``discount_rate_trend``: slope of a line through the monthly discount
      rates (discount / (amount + discount)) of the calendar months lying
      wholly inside *data_range* (default: first to last order date), each
      placed at its true position on the calendar, so a month without orders
      leaves a gap instead of pulling its neighbours together. ``None`` when
      fewer than three such months have sales.
    """
    orders = drop_adjustments(orders)
    if "discount" not in orders.columns:
        return DiscountResult(
            avg_discount_rate=0.0,
            discounted_order_ratio=0.0,
            discount_rate_trend=None,
            monthly_discount_rates={},
            trend_reason="the file has no discount column",
        )

    gross = orders["amount"] + orders["discount"]
    overall_rate = orders["discount"].sum() / gross.sum() if gross.sum() else 0

    # Share of *orders* (not rows) carrying a discount: on line-item files an order
    # counts once, by its summed discount, against half the data's currency unit.
    # The unit is read from order totals, because an order discount spread over
    # its lines (100 as 33.33 + 33.33 + 33.34) has more decimals per line than
    # the currency has.
    by_order = orders[["amount", "discount"]].groupby(orders["order_id"]).sum()
    unit = currency_unit(by_order["amount"], by_order["discount"])
    order_discount = by_order["discount"]
    ratio = (order_discount > unit / 2).mean() if len(order_discount) else 0.0

    # Monthly discount rate: discount / gross per month, from monthly sums
    od = orders["order_date"]
    month = month_index(od.dt.year, od.dt.month).rename("month")
    by_month = orders[["amount", "discount"]].groupby(month).sum()
    month_gross = by_month["amount"] + by_month["discount"]
    monthly = by_month["discount"] / month_gross.where(month_gross != 0)

    if data_range is None:
        data_range = data_date_range(orders)
    span = complete_month_span(*data_range) if data_range else None
    usable = monthly.dropna()
    if span is not None:
        usable = usable[(usable.index >= span[0]) & (usable.index <= span[1])]
    else:
        usable = usable.iloc[0:0]

    trend, reason = None, None
    if len(usable) >= MIN_TREND_MONTHS:
        x = usable.index.to_numpy(dtype=float)
        slope = np.polyfit(x - x[0], usable.to_numpy(dtype=float), 1)[0]
        trend = "increasing" if slope > TREND_SLOPE else ("decreasing" if slope < -TREND_SLOPE else "stable")
    else:
        n = len(usable)
        reason = (
            f"only {n} complete calendar month{'s' if n != 1 else ''} with sales in the data "
            f"(at least {MIN_TREND_MONTHS} are needed)"
        )

    return DiscountResult(
        avg_discount_rate=float(overall_rate),
        discounted_order_ratio=float(ratio),
        discount_rate_trend=trend,
        monthly_discount_rates={month_label(int(k)): float(v) for k, v in monthly.fillna(0.0).items()},
        trend_months=[month_label(int(k)) for k in usable.index],
        trend_reason=reason,
        currency_unit=float(unit),
    )


def margin_analysis(orders: pd.DataFrame, cost_col: str = "cost") -> MarginResult:
    """Compute gross margin overall and by category."""
    orders = drop_adjustments(orders)
    if cost_col not in orders.columns:
        return MarginResult(overall_margin=float("nan"), margin_by_category={}, negative_margin_categories=[])

    # Costs may arrive as text (a column the loader left alone): read them as numbers.
    orders = orders.assign(**{cost_col: pd.to_numeric(orders[cost_col], errors="coerce")})
    revenue = orders["amount"].sum()
    cost = orders[cost_col].sum()
    overall = (revenue - cost) / revenue if revenue else 0

    margin_by_cat: dict[str, float] = {}
    negative_cats: list[str] = []
    if "category" in orders.columns:
        by_cat = orders.groupby("category")[["amount", cost_col]].sum()
        margins = ((by_cat["amount"] - by_cat[cost_col]) / by_cat["amount"].where(by_cat["amount"] != 0)).fillna(0.0)
        margin_by_cat = {str(cat): float(m) for cat, m in margins.items()}
        negative_cats = [cat for cat, m in margin_by_cat.items() if m < 0]

    return MarginResult(
        overall_margin=float(overall),
        margin_by_category=margin_by_cat,
        negative_margin_categories=negative_cats,
    )


def _round_threshold(value: float) -> float:
    """Round a money amount to three significant figures, in steps of at least one currency unit.

    The step scales with the amount: 30,949.8 -> 30,900 (step 100) for a
    yen-scale store, 59.8 -> 60 (step 1) for a dollar-scale one. A fixed step
    of 100 turned every dollar-scale threshold under 50 into 0.
    """
    if not math.isfinite(value) or value <= 0:
        return 0.0
    step = max(1.0, 10.0 ** (math.floor(math.log10(value)) - 2))
    return float(round(value / step) * step)


def free_shipping_threshold(orders: pd.DataFrame) -> ThresholdResult:
    """Suggest an optimal free-shipping threshold based on AOV distribution."""
    orders = drop_adjustments(orders)
    aov_per_order = orders.groupby("order_id")["amount"].sum()
    if aov_per_order.empty:
        return ThresholdResult(
            current_aov=0.0, suggested_threshold=0.0, orders_below_threshold_pct=0.0, potential_aov_lift=0.0
        )
    current_aov = float(aov_per_order.mean())

    # Suggest threshold at ~120% of median to encourage upsell, rounded to a
    # step that fits the store's order values.
    median_val = float(aov_per_order.median())
    suggested = _round_threshold(median_val * 1.2)

    below = (aov_per_order < suggested).mean()

    # Potential AOV lift: orders just below threshold would increase
    near_threshold = aov_per_order[
        (aov_per_order >= suggested * (1 - FREE_SHIPPING_BAND)) & (aov_per_order < suggested)
    ]
    if len(near_threshold) and current_aov > 0:
        lift = (suggested - near_threshold.mean()) / current_aov
    else:
        lift = 0.0

    return ThresholdResult(
        current_aov=current_aov,
        suggested_threshold=float(suggested),
        orders_below_threshold_pct=float(below),
        potential_aov_lift=float(lift),
        orders_in_band=int(len(near_threshold)),
        orders_in_band_share=float(len(near_threshold) / len(aov_per_order)),
    )
