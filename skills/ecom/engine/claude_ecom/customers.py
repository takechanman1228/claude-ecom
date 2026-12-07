"""Customer calculations over normalized order lines and local calendar dates."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date

import numpy as np
import pandas as pd

from .metrics import adjustment_mask, first_purchase_orders, identified_purchase_revenue, top_decile
from .periods import PeriodRange


def unavailable(reason: str) -> dict:
    return {"available": False, "reason": reason}


@dataclass
class CustomerHistory:
    purchases: pd.DataFrame
    adjustments: pd.DataFrame
    buyers: pd.DataFrame
    start: date
    end: date
    complete: bool
    min_customers: int

    @classmethod
    def build(cls, lines, start, end, complete, min_customers, by_first=None):
        if lines["order_date"].dt.tz is not None:
            lines = lines.assign(order_date=lines["order_date"].dt.tz_localize(None))
        adj = adjustment_mask(lines)
        sales = lines.loc[~adj]
        events = lines.loc[adj, ["order_id", "order_date", "customer_id", "amount"]].rename(
            columns={"order_date": "day"}
        )
        events["day"] = events["day"].dt.normalize()
        purchases = sales.groupby("order_id", sort=False).agg(
            day=("order_date", "min"), customer_id=("customer_id", "first"), amount=("amount", "sum")
        )
        purchases["day"] = purchases["day"].dt.normalize()
        known = purchases[purchases["customer_id"].notna()]
        first = first_purchase_orders(known.reset_index(), day_column="day").set_index("customer_id")
        first = first.rename(columns={"day": "first_day", "amount": "first_amount"})
        if by_first:
            first["segment"] = first_order_segment(first["order_id"], sales, by_first, lines["customer_id"].unique())
        first_days = first["first_day"].reindex(known["customer_id"]).set_axis(known.index)
        age = (known["day"] - first_days).dt.days
        second = known.loc[age > 0].groupby("customer_id", sort=False)["day"].min()
        first["second_gap"] = (second.reindex(first.index) - first["first_day"]).dt.days
        return cls(purchases, events, first, start, end, complete, min_customers)

    def customer_quality(self):
        share, reason = purchase_coverage(self.purchases)
        guest = self.purchases["customer_id"].isna()
        return {
            "customers": len(self.buyers),
            "customers_without_purchase": self.adjustments.loc[
                ~self.adjustments["customer_id"].isin(self.buyers.index), "customer_id"
            ].nunique(),
            "adjustment_orders": self.adjustments["order_id"].nunique(),
            "orders_without_customer_id": int(guest.sum()),
            "revenue_without_customer_id": self.purchases.loc[guest, "amount"].sum(),
            "identified_revenue_share": share,
            "usable": reason is None,
            "reason": reason,
        }

    def second_order(self, horizon=365, acquired=365):
        result = mature_second_order(
            self.buyers, self.start, self.end, horizon, acquired, self.min_customers, self.complete
        )
        if result["available"]:
            period = PeriodRange("", result["acquired_from"], result["acquired_to"])
            _, reason = purchase_coverage(self.window(period).purchases)
            if reason:
                return {
                    key: result[key]
                    for key in ("acquired_from", "acquired_to", "horizon_days", "customers", "first_seen_only", "small")
                } | unavailable(reason)
        return result

    def window(self, period: PeriodRange):
        return CustomerWindow(slice_days(self.purchases, period), slice_days(self.adjustments, period))


def first_order_segment(order_ids, sales, by, customer_ids):
    first_lines = sales[sales["order_id"].isin(order_ids)]
    if by == "discount_used":
        discounts = first_lines.groupby("order_id", sort=False)["discount"]
        totals = order_ids.map(discounts.sum(min_count=1))
        complete = order_ids.map(discounts.count()).eq(order_ids.map(discounts.size()))
        return pd.Series(
            np.select(
                [complete & totals.gt(0), complete & totals.le(0)], ["discount_used", "no_discount"], default="unknown"
            ),
            index=order_ids.index,
        )

    # One segment per buyer. Aggregate repeated SKUs before selecting the lead SKU.
    skus = first_lines.groupby(["order_id", "sku"], as_index=False, sort=False)["amount"].sum()
    skus = skus.sort_values(["amount", "sku"], ascending=[False, True]).drop_duplicates("order_id")
    labels = order_ids.map(skus.set_index("order_id")["sku"]).astype("string")
    private = labels.isin(customer_ids) | labels.str.contains(r"\S+@\S+", na=False)
    return labels.mask(private)


def purchase_coverage(purchases):
    known = purchases["customer_id"].notna()
    return identified_purchase_revenue(purchases["amount"].sum(), purchases.loc[known, "amount"].sum())


def slice_days(events, period):
    return events.loc[events["day"].between(pd.Timestamp(period.start), pd.Timestamp(period.end))]


@dataclass
class CustomerWindow:
    purchases: pd.DataFrame
    adjustments: pd.DataFrame

    def counts(self):
        return self.purchases.groupby("customer_id", sort=False).size()

    def balances(self):
        sales = self.purchases.groupby("customer_id", sort=False)["amount"].sum()
        changes = self.adjustments.groupby("customer_id", sort=False)["amount"].sum()
        return sales.add(changes.reindex(sales.index, fill_value=0), fill_value=0)

    def period_repeat(self):
        counts = self.counts()
        n = int(counts.ge(2).sum())
        share, reason = purchase_coverage(self.purchases)
        return {
            "customers": len(counts),
            "repeat_customers": n,
            "repeat_rate": n / len(counts) if len(counts) and reason is None else None,
            "identified_revenue_share": share,
            "reason": reason,
        }

    def concentration(self):
        share, reason = purchase_coverage(self.purchases)
        if reason:
            return unavailable(reason) | {"identified_revenue_share": share}
        g = self.purchases.groupby("customer_id", sort=False)["amount"]
        revenue = g.sum()
        k, top_share = top_decile(revenue)
        return {
            "available": True,
            "customers": len(revenue),
            "identified_purchase_revenue": revenue.sum(),
            "identified_revenue_share": share,
            "top10pct_customers": k,
            "top10pct_revenue_share": top_share,
            "median_customer_revenue": revenue.median(),
            "one_order_share": g.size().eq(1).mean(),
            "reason": None if top_share is not None else "Purchase balances must be nonnegative with a positive total.",
        }


def retention(history, current, prior, first_day):
    kept = prior.intersection(current)
    arrived = current.difference(prior)
    new = int(history.buyers.loc[arrived, "first_day"].ge(pd.Timestamp(first_day)).sum())
    previous = len(prior)
    return {
        "available": True,
        "prior_customers": previous,
        "current_customers": len(current),
        "kept": len(kept),
        "new": new,
        "returned": len(arrived) - new,
        "lost": previous - len(kept),
        "retention_rate": len(kept) / previous if previous else None,
        "reason": None if previous else "No identified purchasing customers in the prior window.",
        "first_seen_only": not history.complete,
    }


def mature_second_order(buyers, start, end, horizon=365, acquired=365, min_customers=1, complete=False):
    """First purchase in a fully observed acquisition window, followed for horizon days."""
    end_of_acquisition = pd.Timestamp(end) - pd.Timedelta(days=horizon)
    start_of_acquisition = end_of_acquisition - pd.Timedelta(days=acquired - 1)
    if start_of_acquisition.date() < start:
        return unavailable(f"Requires {horizon + acquired} days of coverage for acquisition and follow-up.")
    gaps = buyers.loc[buyers["first_day"].between(start_of_acquisition, end_of_acquisition), "second_gap"]
    n = len(gaps)
    base = {
        "acquired_from": start_of_acquisition.date(),
        "acquired_to": end_of_acquisition.date(),
        "horizon_days": horizon,
        "customers": n,
        "first_seen_only": not complete,
        "small": n < min_customers,
    }
    if not n:
        return base | unavailable("No identified customers first purchased in the acquisition window.")

    returners = gaps[gaps.le(horizon)]
    marks = sorted({day for day in (7, 14, 30, 60, 90, 180, horizon) if day <= horizon})
    observed_median = returners.median() if len(returners) else None
    # An even-sized cohort needs both middle ranks observed for the usual median.
    full_median = gaps.where(gaps.le(horizon), np.inf).median()
    return base | {
        "available": True,
        "returned_within_days": {str(day): gaps.le(day).mean() for day in marks},
        "returned_within_horizon": len(returners),
        "median_days_among_returners": observed_median,
        "p75_days_among_returners": returners.quantile(0.75) if len(returners) else None,
        "median_days_all": full_median if np.isfinite(full_median) else None,
        "returner_timing_reason": None if len(returners) else "No later-day purchases inside the horizon.",
        "median_days_all_reason": None if np.isfinite(full_median) else "The middle return time is beyond the horizon.",
    }
