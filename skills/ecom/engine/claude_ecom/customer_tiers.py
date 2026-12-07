"""Spend tier, transition and lapse calculations."""

from __future__ import annotations

import numpy as np
import pandas as pd

from .customers import unavailable

TIER_NAMES = ("top", "core", "light")
STATES = (*TIER_NAMES, "negative_balance", "no_purchase")
MIN_TIER_CUSTOMERS = 100
LAPSED_COLUMNS = ["kind", "customer_id", "tier", "revenue", "last_purchase", "days_since", "usual_gap_days"]


def tier_lines(balances):
    rankable = balances[balances.ge(0)]
    if len(rankable) < MIN_TIER_CUSTOMERS:
        return unavailable(f"Tier lines require {MIN_TIER_CUSTOMERS} buyers with nonnegative balances.")
    core, top = rankable.quantile([0.75, 0.95], interpolation="higher")
    if core == top:
        return unavailable("The 75th and 95th percentiles coincide.")
    return {"available": True, "core_min": core, "top_min": top}


def label_tiers(balances, lines):
    return pd.Series(
        np.select(
            [balances.lt(0), balances.ge(lines["top_min"]), balances.ge(lines["core_min"])],
            ["negative_balance", "top", "core"],
            default="light",
        ),
        index=balances.index,
    )


def tier_summary(current, lines, prior, comparison_reason):
    balances = current.balances()
    labels = label_tiers(balances, lines)
    counts = current.counts()
    rankable = labels.ne("negative_balance")
    total = balances[rankable].sum()
    rows = []
    for tier in TIER_NAMES:
        members = labels.index[labels.eq(tier)]
        revenue = balances.loc[members].sum()
        rows.append(
            {
                "tier": tier,
                "customers": len(members),
                "customer_share": len(members) / rankable.sum(),
                "revenue": revenue,
                "revenue_share": revenue / total if total else None,
                "revenue_per_customer": revenue / len(members) if len(members) else None,
                "orders_per_customer": counts.loc[members].mean() if len(members) else None,
                "reason": "This tier has no customers."
                if not len(members)
                else ("Rankable customers have zero revenue." if not total else None),
            }
        )
    transitions = (
        unavailable(comparison_reason)
        if prior is None
        else tier_transitions(label_tiers(prior.balances(), lines), labels)
    )
    return {
        "available": True,
        "lines": lines,
        "rows": rows,
        "transitions": transitions,
        "excluded_negative_balance": int((~rankable).sum()),
    }


def tier_transitions(previous, current):
    ids = previous.index.union(current.index)
    before = previous.reindex(ids, fill_value="no_purchase")
    after = current.reindex(ids, fill_value="no_purchase")
    counts = pd.crosstab(before, after).reindex(index=list(STATES), columns=list(STATES), fill_value=0)
    return {
        "available": True,
        "reconciles": bool(
            counts.drop(index="no_purchase").to_numpy().sum() == len(previous)
            and counts.drop(columns="no_purchase").to_numpy().sum() == len(current)
        ),
        "from_to": counts.to_dict(orient="index"),
    }


def lapsed_former(history, current, prior, lines, end):
    balances = prior.balances()
    tiers = label_tiers(balances, lines)
    members = tiers.index[tiers.isin(("top", "core")) & ~tiers.index.isin(current.counts().index)]
    # Last purchase as of the current window's end, even if it fell between the windows.
    last = (
        history.purchases.loc[history.purchases["day"].le(pd.Timestamp(end))]
        .groupby("customer_id", sort=False)["day"]
        .max()
        .reindex(members)
    )
    return pd.DataFrame(
        {
            "kind": "former",
            "customer_id": members,
            "tier": tiers.loc[members],
            "revenue": balances.loc[members],
            "last_purchase": last,
            "days_since": (pd.Timestamp(end) - last).dt.days,
            "usual_gap_days": None,
        }
    ).sort_values("revenue", ascending=False, kind="stable")


def lapsed_overdue(history, current, lines, end):
    balances = current.balances()
    eligible = balances[balances.ge(lines["core_min"])]
    purchases = history.purchases
    days = (
        purchases.loc[
            purchases["customer_id"].isin(eligible.index) & purchases["day"].le(pd.Timestamp(end)),
            ["customer_id", "day"],
        ]
        .drop_duplicates()
        .sort_values(["customer_id", "day"])
    )
    same = days["customer_id"].eq(days["customer_id"].shift())
    occasion_id = (~same | days["day"].diff().dt.days.gt(2)).cumsum()
    occasions = days.groupby(occasion_id, sort=False).agg(customer_id=("customer_id", "first"), day=("day", "max"))
    by_customer = occasions.groupby("customer_id", sort=False)
    gaps = by_customer["day"].diff().dt.days.groupby(occasions["customer_id"], sort=False)
    usual = gaps.median()
    spread = gaps.quantile(0.75) - gaps.quantile(0.25)
    first, last = by_customer["day"].min(), by_customer["day"].max()
    elapsed = (pd.Timestamp(end) - last).dt.days
    assessable = by_customer.size().ge(4) & (last - first).dt.days.ge(90) & spread.le(usual)
    members = assessable.index[assessable & elapsed.gt(2 * usual)]
    tab = pd.DataFrame(
        {
            "kind": "overdue",
            "customer_id": members,
            "tier": label_tiers(eligible.loc[members], lines),
            "revenue": eligible.loc[members],
            "last_purchase": last.loc[members],
            "days_since": elapsed.loc[members],
            "usual_gap_days": usual.loc[members],
        }
    ).sort_values("revenue", ascending=False, kind="stable")
    return tab, {"eligible_top_core": len(eligible), "assessable": int(assessable.sum())}
