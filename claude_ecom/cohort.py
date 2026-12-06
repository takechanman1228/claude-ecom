"""Cohort analysis and RFM segmentation."""

from __future__ import annotations

from datetime import date

import numpy as np
import pandas as pd

from .metrics import drop_adjustments

# Recency is scored in typical purchase intervals (see typical_purchase_interval): a customer whose last order
# was less than 0.5 intervals ago scores 5, less than 1 interval 4, less than 1.5 intervals 3, less than 3
# intervals 2, and 3 intervals or more 1. The scale is absolute, so a store whose customers have all gone
# quiet gets low scores for all of them instead of a fixed share in each score.
RECENCY_BANDS = (0.5, 1.0, 1.5, 3.0)

# The typical interval is measured only when at least this many customers ordered on two or more different
# days; with fewer the median is noise. The review then reports the segment checks as "na".
MIN_INTERVAL_CUSTOMERS = 10
# Floor for the measured interval, so that a few customers who reorder within days do not make every other
# customer look lapsed.
MIN_INTERVAL_DAYS = 7.0
# Used for the scores (not the review's checks) when the interval cannot be measured.
DEFAULT_INTERVAL_DAYS = 60.0

SEGMENT_RULES = (
    # (segment, rule on recency score R and frequency score F); the first matching rule applies.
    ("Champions", "R 4-5 and F 4-5"),
    ("Loyal", "R 3-5 and F 3-5"),
    ("New Customers", "R 4-5 and F 1-2"),
    ("At Risk", "R 1-2 and F 3-5"),
    ("Lost", "R 1-2 and F 1-2"),
    ("Potential", "everyone else (R 3 and F 1-2)"),
)


def typical_purchase_interval(orders: pd.DataFrame) -> tuple[float, int]:
    """The store's typical gap between a customer's orders, in days, and how many customers it rests on.

    For every customer with orders on two or more different calendar days,
    the mean gap between consecutive order days (first to last order day
    divided by the number of gaps); the typical interval is the median of
    those means, so each customer counts once however often they buy.
    Returns ``(nan, 0)`` when no customer ordered on two different days.
    Adjustment rows and rows without a customer id are ignored.
    """
    orders = drop_adjustments(orders)
    known = orders["customer_id"].notna()
    days = pd.DataFrame(
        {"c": orders.loc[known, "customer_id"].to_numpy(), "d": orders.loc[known, "order_date"].dt.normalize()}
    ).drop_duplicates()
    if days.empty:
        return float("nan"), 0
    by_customer = days.groupby("c")["d"]
    n_days = by_customer.size()
    span = (by_customer.max() - by_customer.min()).dt.days
    mean_gap = (span / (n_days - 1))[n_days > 1]
    if mean_gap.empty:
        return float("nan"), 0
    return float(mean_gap.median()), int(len(mean_gap))


def _end_timestamp(day: pd.Series, as_of: date | None) -> pd.Timestamp:
    """Midnight of *as_of* (default: the last order day) in the timezone of *day*."""
    if as_of is None:
        return day.max()
    tz = getattr(day.dt, "tz", None)
    return pd.Timestamp(as_of, tz=tz)


def rfm_segmentation(orders: pd.DataFrame, *, as_of: date | None = None) -> pd.DataFrame:
    """Compute RFM scores and assign customer segments.

    Returns a DataFrame with columns: customer_id, recency_days, frequency,
    monetary, r_score, f_score, m_score, rfm_sum, segment. Scores run from 1
    (worst) to 5 (best), and customers with equal inputs always get equal
    scores:

    * ``recency_days``: calendar days from the customer's last order to
      *as_of* (default: the last order date). ``r_score`` places it in bands
      of the store's typical purchase interval *T*
      (:func:`typical_purchase_interval`, at least 7 days): 5 under 0.5 T,
      4 under T, 3 under 1.5 T, 2 under 3 T, 1 from 3 T on. When fewer than
      10 customers have two order days, *T* is 60 days.
    * ``frequency``: distinct orders. ``f_score`` is the order count itself,
      capped at 5: a one-time buyer always scores 1.
    * ``monetary``: summed amount. ``m_score`` is its percentile among
      customers, in fifths, with ties sharing the average rank; it does not
      enter the segments.

    Segments follow :data:`SEGMENT_RULES`, so a one-time buyer is never
    Champions or Loyal. Adjustment rows (refunds with their own id) and rows
    without a customer id are ignored. The interval used is in ``attrs``:
    ``typical_interval_days``, ``interval_basis`` ("data" or "default"),
    ``interval_customers`` and ``recency_band_days``.
    """
    orders = drop_adjustments(orders)
    orders = orders[orders["customer_id"].notna()]
    day = orders["order_date"].dt.normalize()
    cust = orders["customer_id"]

    rfm = pd.DataFrame(
        {
            "last_day": day.groupby(cust).max(),
            "frequency": orders["order_id"].groupby(cust).nunique(),
            "monetary": orders["amount"].groupby(cust).sum(),
        }
    )
    rfm.index.name = "customer_id"
    end = _end_timestamp(day, as_of) if len(rfm) else None
    rfm.insert(0, "recency_days", (end - rfm.pop("last_day")).dt.days if len(rfm) else pd.Series(dtype=int))

    interval, n_interval = typical_purchase_interval(orders)
    if n_interval >= MIN_INTERVAL_CUSTOMERS and np.isfinite(interval):
        basis, interval = "data", max(interval, MIN_INTERVAL_DAYS)
    else:
        basis, interval = "default", DEFAULT_INTERVAL_DAYS

    x = rfm["recency_days"].to_numpy(dtype=float) / interval
    rfm["r_score"] = np.select([x < b for b in RECENCY_BANDS], [5, 4, 3, 2], default=1).astype(int)
    rfm["f_score"] = rfm["frequency"].clip(lower=1, upper=5).astype(int)
    pct = rfm["monetary"].rank(method="average", pct=True)
    rfm["m_score"] = np.ceil(pct * 5).clip(1, 5).fillna(1).astype(int)
    rfm["rfm_sum"] = rfm["r_score"] + rfm["f_score"] + rfm["m_score"]

    # First matching rule wins (SEGMENT_RULES); anything else is "Potential".
    r, f = rfm["r_score"], rfm["f_score"]
    rfm["segment"] = np.select(
        [(r >= 4) & (f >= 4), (r >= 3) & (f >= 3), (r >= 4) & (f <= 2), (r <= 2) & (f >= 3), (r <= 2) & (f <= 2)],
        ["Champions", "Loyal", "New Customers", "At Risk", "Lost"],
        default="Potential",
    )
    out = rfm.reset_index()
    out.attrs = {
        "typical_interval_days": float(interval),
        "interval_basis": basis,
        "interval_customers": n_interval,
        "recency_band_days": [float(b * interval) for b in RECENCY_BANDS],
        "as_of": end.date().isoformat() if end is not None else None,
    }
    return out
