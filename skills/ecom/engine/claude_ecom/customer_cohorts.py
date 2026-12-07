"""Calendar cohorts and observed value at fixed customer ages."""

from __future__ import annotations

from datetime import timedelta

import pandas as pd

from .customers import purchase_coverage, unavailable
from .metrics import identified_purchase_revenue

FREQUENCY = {"month": "M", "quarter": "Q", "year": "Y"}
DEFAULT_VALUE_HORIZONS = (30, 90, 180, 365, 730)
DEFAULT_RETURN_HORIZONS = (30, 60, 90, 180, 365)


def cohort_analysis(history, *, by, by_first, measure, horizons, limit, since, offsets):
    buyers = history.buyers
    frequency = FREQUENCY[by]
    acquired = buyers["first_day"].dt.to_period(frequency)
    eligible = buyers["first_day"].ge(pd.Timestamp(since)) if since else buyers["first_day"].notna()
    periods = pd.PeriodIndex(acquired.loc[eligible].unique()).sort_values(ascending=False)
    if not len(periods):
        return unavailable("No identified buyers match the acquisition dates.")
    selected = periods[:limit]
    cohort = acquired.loc[eligible & acquired.isin(selected)]
    segment = buyers["segment"].reindex(cohort.index) if by_first else pd.Series("", index=cohort.index)
    keys = pd.MultiIndex.from_arrays([cohort, segment])
    group_ids, groups = pd.factorize(keys)
    group = pd.Series(group_ids, index=cohort.index)
    counts = group.value_counts()
    first = buyers.reindex(group.index)
    first_values = first["first_amount"].groupby(group).mean()

    purchase_group = history.purchases["customer_id"].map(group)
    sales = history.purchases.loc[purchase_group.notna()]
    if measure == "active":
        offset = sales["day"].dt.to_period(frequency).astype("int64") - sales["customer_id"].map(cohort.astype("int64"))
        active = pd.DataFrame({"group": purchase_group, "offset": offset, "buyer": sales["customer_id"]})
        active = active.dropna(subset=["group"]).drop_duplicates().groupby(["group", "offset"]).size()
    else:
        time_to_return = first["second_gap"]
        returned = {h: time_to_return.lt(h).groupby(group).sum() for h in horizons}
    if measure == "value":
        transactions = pd.concat([sales, history.adjustments], ignore_index=True)
        age = (transactions["day"] - transactions["customer_id"].map(first["first_day"])).dt.days
        values = {}
        for horizon in horizons:
            amounts = transactions.loc[age.ge(0) & age.lt(horizon)].groupby("customer_id", sort=False)["amount"].sum()
            values[horizon] = amounts.reindex(group.index, fill_value=0).groupby(group).agg(["mean", "median"])

    purchase_periods = history.purchases["day"].dt.to_period(frequency)
    store_amounts = history.purchases.groupby(purchase_periods)["amount"].sum()
    identified = history.purchases["customer_id"].notna()
    known_amounts = history.purchases.loc[identified, "amount"].groupby(purchase_periods[identified]).sum()

    coverage = {
        period: identified_purchase_revenue(total, known_amounts.get(period, 0))
        for period, total in store_amounts.items()
    }

    rows = []
    for code, (period, label) in enumerate(groups):
        lo, hi = period.start_time.date(), period.end_time.date()
        n = int(counts[code])
        share, reason = coverage[period]
        partial = lo < history.start or hi > history.end or bool(since and lo < since)
        row = {
            "cohort": str(period),
            "start": lo,
            "end": hi,
            "customers": n,
            "small": n < history.min_customers,
            "partial_acquisition": partial,
            "first_seen_only": not history.complete,
            "identified_revenue_share": share,
            "reason": reason,
            "comparable": reason is None and not partial and history.complete and n >= history.min_customers,
        }
        if by_first:
            row["segment"] = None if pd.isna(label) else label
            if row["segment"] is None or (by_first == "discount_used" and label == "unknown"):
                row["comparable"] = False
                row["comparison_reason"] = "First-order segment is unknown."
        if measure == "active":
            row.update(active_rate=[], active_customers=[], matures_on={}, cell_reasons={})
            for offset in range(offsets + 1):
                target = period + offset
                end = target.end_time.date()
                covered = target.start_time.date() >= history.start and end <= history.end
                size = int(active.get((code, offset), 0)) if covered else None
                row["active_customers"].append(size)
                _, activity_reason = coverage.get(target, (None, None))
                cell_reason = reason or activity_reason
                row["active_rate"].append(size / n if covered and cell_reason is None else None)
                if covered and cell_reason:
                    row["cell_reasons"][str(offset)] = cell_reason
                if end > history.end:
                    row["matures_on"][str(offset)] = end
            if lo < history.start:
                row["partial_reason"] = "The acquisition period starts before the supplied coverage."
        else:
            row.update(returned_rate={}, matures_on={})
            if measure == "value":
                row.update(
                    first_order_value=first_values[code] if reason is None else None,
                    value_per_customer={},
                    median_value={},
                )
            for horizon in horizons:
                key = str(horizon)
                maturity = hi + timedelta(days=horizon - 1)
                mature = maturity <= history.end
                if not mature:
                    row["matures_on"][key] = maturity
                observable = mature and reason is None
                row["returned_rate"][key] = returned[horizon][code] / n if observable else None
                if measure == "value":
                    value = values[horizon].loc[code]
                    row["value_per_customer"][key] = value["mean"] if observable else None
                    row["median_value"][key] = value["median"] if observable else None
        rows.append(row)
    rows.sort(key=lambda row: (row["cohort"], (row.get("segment") or "")), reverse=True)
    return {
        "available": True,
        "by": by,
        "by_first": by_first,
        "measure": measure,
        "rows": rows,
        "omitted_periods": len(periods) - len(selected),
        **({"offsets": list(range(offsets + 1))} if measure == "active" else {"horizons_days": list(horizons)}),
    }


def ltv_comparison(rows, by):
    frequency = FREQUENCY[by]
    comparable = {(row.get("segment"), row["cohort"]): row for row in rows if row["comparable"]}
    for recent in comparable.values():
        earlier_period = str(pd.Period(recent["cohort"], freq=frequency) - 1)
        earlier = comparable.get((recent.get("segment"), earlier_period))
        if earlier is None:
            continue
        horizons = [
            key
            for key, value in recent["value_per_customer"].items()
            if value is not None and earlier["value_per_customer"][key] is not None
        ]
        if not horizons:
            continue
        horizon = "180" if "180" in horizons else max(horizons, key=int)
        now, before = recent["value_per_customer"][horizon], earlier["value_per_customer"][horizon]
        year_ago_period = str(pd.Period(recent["cohort"], freq=frequency) - {"month": 12, "quarter": 4, "year": 1}[by])
        year_ago = comparable.get((recent.get("segment"), year_ago_period))
        year_ago = (
            {"cohort": year_ago_period, "value_per_customer": year_ago["value_per_customer"][horizon]}
            if year_ago and year_ago["value_per_customer"][horizon] is not None
            else unavailable("No comparable year-ago cohort has reached the same horizon.")
        )
        return {
            "available": True,
            "recent": recent["cohort"],
            "earlier": earlier["cohort"],
            "segment": recent.get("segment"),
            "horizon_days": int(horizon),
            "year_ago": year_ago,
            "value_per_customer": {"recent": now, "earlier": before},
            "first_order_value": {"recent": recent["first_order_value"], "earlier": earlier["first_order_value"]},
            "later_value_per_customer": {
                "recent": now - recent["first_order_value"],
                "earlier": before - earlier["first_order_value"],
            },
        }
    return unavailable("No adjacent, comparable cohorts share a measured horizon.")


def matured_ltv(history, horizons, since):
    """Pool eligible buyers at each horizon independently and report the denominator."""
    if not history.complete:
        return unavailable("Matured first-purchase value requires complete acquisition history.")
    buyers = history.buyers
    if since:
        buyers = buyers.loc[buyers["first_day"].ge(pd.Timestamp(since))]
    transactions = pd.concat([history.purchases, history.adjustments], ignore_index=True)
    first = buyers["first_day"].reindex(transactions["customer_id"]).set_axis(transactions.index)
    age = (transactions["day"] - first).dt.days
    rows = []
    for h in horizons:
        eligible = buyers.loc[buyers["first_day"].le(pd.Timestamp(history.end) - pd.Timedelta(days=h - 1))]
        # Recheck identity for the acquisition span rather than using future sales to qualify it.
        last = history.end - timedelta(days=h - 1)
        start = max(history.start, since) if since else history.start
        _, reason = purchase_coverage(
            history.purchases.loc[history.purchases["day"].between(pd.Timestamp(start), pd.Timestamp(last))]
        )
        row = {"horizon_days": h, "customers": len(eligible)}
        if len(eligible) < history.min_customers or reason:
            rows.append(row | unavailable(reason or "Too few buyers have reached this horizon."))
            continue
        amount = transactions.loc[age.ge(0) & age.lt(h) & first.le(pd.Timestamp(last)), "amount"].sum()
        rows.append(
            row
            | {
                "available": True,
                "first_seen_from": eligible["first_day"].min().date(),
                "first_seen_to": eligible["first_day"].max().date(),
                "value_per_customer": amount / len(eligible),
                "returned_rate": eligible["second_gap"].lt(h).mean(),
            }
        )
    if any(row["available"] for row in rows):
        return {"available": True, "rows": rows}
    return unavailable("No pooled horizon has enough eligible buyers and identification coverage.") | {"rows": rows}
