"""Input coverage, presentation and orchestration for customer reports."""

from __future__ import annotations

import pandas as pd

from .customer_cohorts import (
    DEFAULT_RETURN_HORIZONS,
    DEFAULT_VALUE_HORIZONS,
    cohort_analysis,
    ltv_comparison,
    matured_ltv,
)
from .customer_tiers import LAPSED_COLUMNS, lapsed_former, lapsed_overdue, tier_lines, tier_summary
from .customers import CustomerHistory, purchase_coverage, retention, unavailable
from .loader import currency_decimals, require_single_currency, shopify_historical_status_warning
from .metrics import validate_row_types
from .periods import apply_data_range, parse_date_option, window_coverage
from .query import (
    _UNKNOWN_REVENUE_DEFINITION,
    QueryError,
    comparison_range,
    json_safe,
    resolve_period,
)

DEFINITIONS = {
    "identified_revenue_share": "Purchase revenue linked to a customer ID divided by all purchase revenue. "
    "Customer rates are withheld below 50% identification.",
    "first_day": "First observed purchase day. Ties between orders on that day use the textual order ID.",
    "first_seen_only": "The source may omit purchases before coverage began. "
    "These cohorts are excluded from comparisons.",
    "amount": "Purchases and adjustments affect amounts on their own dates. Purchase events alone count for behavior.",
}
COHORT_DEFINITIONS = {
    "cohort": "Identified buyers grouped by the calendar period of their first observed purchase.",
    "returned_rate": "Share with a purchase on a later day, at age 1 through horizon minus one.",
    "active_rate": "Share with a purchase in the calendar period at that offset. "
    "Offset zero is the acquisition period.",
    "value_per_customer": "Cumulative observed revenue at ages zero through horizon minus one, per acquired buyer.",
    "median_value": "Median cumulative observed revenue per buyer for the same horizon.",
    "matures_on": "Last day of the acquisition period plus horizon minus one for fixed-day measures, or the end of "
    "the activity calendar period. Horizon values are withheld until that day.",
}
WINDOW_DEFINITIONS = {
    "period_repeat": "Share of identified buyers with at least two distinct purchases within the window, "
    "including separate orders on the same day. Same definition as ecom query repeat_rate.",
    "concentration": "Top tenth of identified purchase revenue, rounding the number of customers up.",
    "tiers": "Top and Core begin at the current window's 95th and 75th percentiles of nonnegative buyer balances. "
    "Balances include dated adjustments. Boundary ties go to the higher tier. Prior buyers use the same lines.",
    "transitions": "Customers map from prior to current tier. Negative balance and no purchase are distinct states.",
    "retention": "Kept bought in both windows. Lost bought only in the prior window. Current-only buyers are new "
    "if first seen in the current window and returned if seen before it.",
    "former": "Prior Top or Core at current tier lines with zero purchases in the current window.",
    "overdue": "Current Top or Core with at least four occasions spanning 90 days and an interquartile gap range "
    "no greater than the median gap. Purchases at most two days apart form one occasion. "
    "The latest occasion is over twice the median gap ago.",
}
TIMING_DEFINITION = (
    "First later-day purchase after the first observed purchase. All buyers have the full horizon of follow-up. "
    "Returned-within-day marks include the named day."
)
_MONEY_FIELDS = {
    "amount",
    "revenue",
    "identified_purchase_revenue",
    "revenue_without_customer_id",
    "median_customer_revenue",
    "top_min",
    "core_min",
    "revenue_per_customer",
    "first_order_value",
    "later_value_per_customer",
    "value_per_customer",
    "median_value",
}


def _round_output(value, decimals, precision=None):
    if isinstance(value, dict):
        return {
            key: _round_output(item, decimals, decimals if key in _MONEY_FIELDS else precision)
            for key, item in value.items()
        }
    if isinstance(value, list):
        return [_round_output(item, decimals, precision) for item in value]
    return round(value, 4 if precision is None else precision) if isinstance(value, float) else value


def _safe_load_warnings(orders):
    # Some loader messages contain literal examples from input cells. Keep
    # their categories without echoing arbitrary source text.
    result = []
    for warning in orders.attrs.get("load_warnings", []):
        kind = warning["type"]
        if kind in {
            "shopify_complete_days",
            "shopify_order_status",
            "history_limited",
            "history_dropped",
            "currency_filtered",
            "missing_customer_id",
            "missing_adjustment_flags",
            "negative_amounts",
            "duplicate_rows",
        }:
            result.append({"type": kind, "message": warning["message"]})
        else:
            result.append({"type": kind, "message": f"Order loading reported {kind.replace('_', ' ')}."})
    return result


def _windows(history, period, start, end, compare, anchor):
    resolved = resolve_period(period or "365d", start, end, anchor, history.start, history.end)
    current = resolved.range
    previous = comparison_range(resolved, compare)
    coverage = window_coverage(history.start, history.end, current)
    prior_coverage = window_coverage(history.start, history.end, previous) if previous else None
    reason = None
    if not coverage["complete"]:
        reason = "The current window falls outside the covered date range."
    elif not previous:
        reason = "No comparison window was selected or could be resolved."
    elif previous.end >= current.start:
        reason = "Customer movement requires a prior window that ends before the current window starts."
    elif not prior_coverage["complete"]:
        reason = "The comparison window falls outside the covered date range."
    current_data = history.window(current)
    previous_data = history.window(previous) if previous else None
    share, current_reason = purchase_coverage(current_data.purchases)
    previous_share, previous_reason = purchase_coverage(previous_data.purchases) if previous else (None, None)
    if reason is None:
        if current_reason and len(current_data.purchases):
            reason = f"Current window: {current_reason}"
        elif previous_reason and len(previous_data.purchases):
            reason = f"Comparison window: {previous_reason}"
    comparison = {
        "type": compare,
        "available": reason is None,
        "reason": reason,
        "range": prior_coverage,
        "identified_revenue_share": previous_share,
    }
    return current, current_data, previous_data, coverage | {"identified_revenue_share": share}, comparison


def _window_report(analysis, history, report, *, period, start, end, compare, anchor, kind):
    current, now, prior, window, comparison = _windows(history, period, start, end, compare, anchor)
    report.update(window=window, comparison=comparison)
    report["definitions"].update(WINDOW_DEFINITIONS)
    prior = prior if comparison["available"] else None
    share, previous_share = window["identified_revenue_share"], comparison["identified_revenue_share"]
    if share is not None and previous_share is not None and abs(share - previous_share) > 0.10:
        report["warnings"].append(
            {
                "type": "identification_changed",
                "message": "The share of purchase revenue linked to a customer changed by over 10 percentage points.",
            }
        )

    if analysis in ("retention", "overview"):
        report["retention"] = (
            retention(history, now.counts().index, prior.counts().index, current.start)
            if prior is not None
            else unavailable(comparison["reason"])
        )
        if prior is not None and not history.complete:
            report["warnings"].append(
                {
                    "type": "first_seen_only",
                    "message": "New counts first observed buyers. Earlier customers can be misclassified as new.",
                }
            )
    if analysis == "retention":
        return []

    concentration = (
        now.concentration()
        if window["complete"]
        else unavailable("The current window falls outside the covered date range.")
    )
    lines = tier_lines(now.balances()) if concentration["available"] else concentration
    if analysis in ("tiers", "overview"):
        report["concentration"] = concentration
        report["tiers"] = tier_summary(now, lines, prior, comparison["reason"]) if lines["available"] else lines
    if analysis == "overview":
        report["period_repeat"] = now.period_repeat() if window["complete"] else concentration
        report["second_order"] = history.second_order()
        report["definitions"]["second_order"] = TIMING_DEFINITION
        report["available"] = {
            "cohorts": report["customers"]["usable"],
            "retention": report["retention"]["available"],
            "second_order": report["second_order"]["available"],
            "tiers": lines["available"],
            "transitions": lines["available"] and prior is not None,
            "overdue": lines["available"],
            "former": lines["available"] and prior is not None,
        }
        return []
    if analysis != "lapsed":
        return []

    tables = []
    for name in ("former", "overdue") if kind == "both" else (kind,):
        stats = {}
        if not lines["available"]:
            report[name] = unavailable(lines["reason"])
            continue
        if name == "former":
            if prior is None:
                report[name] = unavailable(comparison["reason"])
                continue
            tab = lapsed_former(history, now, prior, lines, current.end)
        else:
            tab, stats = lapsed_overdue(history, now, lines, current.end)
        tables.append(tab)
        report[name] = {
            "available": True,
            "count": len(tab),
            "by_tier": tab["tier"].value_counts().to_dict(),
            "revenue": tab["revenue"].sum(),
            **stats,
        }
    return tables


def _horizons(value, measure):
    if value is None:
        return DEFAULT_VALUE_HORIZONS if measure == "value" else DEFAULT_RETURN_HORIZONS
    try:
        horizons = sorted(set(map(int, value.split(","))))
    except ValueError:
        horizons = []
    if not horizons or len(horizons) > 20 or horizons[0] < 1 or horizons[-1] > 3650:
        raise QueryError("--horizons requires up to 20 comma-separated lengths between 1 and 3650 days.")
    return horizons


def customer_report(
    orders,
    analysis,
    *,
    complete_history=False,
    history_source=None,
    min_customers=30,
    data_start=None,
    data_end=None,
    as_of=None,
    reference_date=None,
    by="quarter",
    sampled=False,
    by_first=None,
    measure=None,
    horizons=None,
    cohorts=None,
    since=None,
    offsets=8,
    period="365d",
    start=None,
    end=None,
    compare="prior",
    horizon=365,
    acquired=365,
    kind="both",
):
    since = parse_date_option(since, "--since")
    require_single_currency(orders)
    validate_row_types(orders)
    attrs = orders.attrs
    warnings = _safe_load_warnings(orders)
    orders, bounds = apply_data_range(orders, data_start=data_start, data_end=data_end, as_of=as_of)
    if bounds is None:
        raise QueryError("No usable order rows remain for customer analysis.", kind="no_data", warnings=warnings)
    if by_first:
        column = "discount" if by_first == "discount_used" else "sku"
        if column not in orders or orders[column].isna().all():
            raise QueryError(f"--by-first {by_first} requires usable values in the {column} column.")
    # An email anywhere in the supplied IDs warrants a privacy note, including adjustment-only IDs.
    if (
        pd.Series(orders["customer_id"].unique(), dtype="string")
        .str.contains(r"[^\s@]+@[^\s@]+\.[^\s@]+", na=False)
        .any()
    ):
        warnings.append(
            {
                "type": "email_customer_id",
                "message": "Customer identifiers appear to contain email "
                "addresses. Any lapsed export contains those identifiers.",
            }
        )
    if sampled:
        warnings.append(
            {
                "type": "sampled_rows",
                "message": "Results describe the loaded rows. "
                "A row limit can omit purchases, adjustments and portions of orders.",
            }
        )
    if history_source == "shopify_cache":
        warnings.append({"type": "shopify_full_history", "message": "Shopify cache metadata confirms full history."})
    if not complete_history:
        warnings.append(
            {
                "type": "first_seen_only",
                "message": "First observed purchases may follow purchases "
                "before the data began. Cohort comparisons require complete history.",
            }
        )
    status = shopify_historical_status_warning(attrs, bounds.start, bounds.end, historical=bool(as_of))
    if status:
        warnings.append({"type": status["type"], "message": "This Shopify export may reflect later status changes."})

    anchor = bounds.as_of or reference_date or bounds.end
    history = CustomerHistory.build(orders, bounds.start, bounds.end, complete_history, min_customers, by_first)
    quality = history.customer_quality()
    if quality["reason"]:
        warnings.append({"type": "customer_identification", "message": quality["reason"]})
    purchase_days = history.purchases["day"]
    report = {
        "analysis": analysis,
        "data": {
            "start": bounds.start,
            "end": bounds.end,
            "as_of": anchor,
            "first_order_date": purchase_days.min().date() if len(purchase_days) else None,
            "last_order_date": purchase_days.max().date() if len(purchase_days) else None,
            "declared_start": bounds.declared_start,
            "declared_end": bounds.declared_end,
            "currency": attrs.get("currency"),
            "revenue_definition": attrs.get("revenue_definition") or _UNKNOWN_REVENUE_DEFINITION,
            "revenue_basis": attrs.get("revenue_basis") or "unknown",
            "grain": attrs.get("grain") or ("line_item" if orders["order_id"].duplicated().any() else "order"),
            "rows": len(orders),
            **{key: attrs[key] for key in ("source_format", "timezone", "synced_through") if key in attrs},
        },
        "customers": quality
        | {
            "purchase_rule": "row_type" if "row_type" in orders else "is_adjustment",
            "history": {
                "complete_history": complete_history,
                "source": history_source,
                "first_seen_only": not complete_history,
            },
        },
        "definitions": dict(DEFINITIONS),
        "warnings": warnings,
    }
    tables = []
    if analysis in ("cohorts", "ltv"):
        measure = "value" if analysis == "ltv" else (measure or "active")
        horizons = _horizons(horizons, measure)
        cohorts = cohorts or {"month": 12, "quarter": 8, "year": 5}[by]
        report["definitions"].update(COHORT_DEFINITIONS)
        if by_first:
            report["definitions"]["segment"] = (
                "First-order discount is the sum across its lines. Missing discounts are unknown."
                if by_first == "discount_used"
                else (
                    "Lead SKU of the first order by summed line revenue, ties by SKU. "
                    "Missing or private labels are null."
                )
            )
        report["cohorts"] = (
            cohort_analysis(
                history,
                by=by,
                by_first=by_first,
                measure=measure,
                horizons=horizons,
                limit=cohorts,
                since=since,
                offsets=offsets,
            )
            if quality["usable"]
            else unavailable(quality["reason"])
        )
        if analysis == "ltv":
            report["comparison"] = ltv_comparison(report["cohorts"].get("rows", []), by)
            report["matured"] = (
                matured_ltv(history, horizons, since) if quality["usable"] else unavailable(quality["reason"])
            )
    elif analysis == "second-order":
        report["definitions"]["second_order"] = TIMING_DEFINITION
        report["second_order"] = history.second_order(horizon, acquired)
    else:
        tables = _window_report(
            analysis, history, report, period=period, start=start, end=end, compare=compare, anchor=anchor, kind=kind
        )
    rounded = _round_output(json_safe(report), currency_decimals(attrs.get("currency")))
    return rounded, tables


def write_lapsed(tables, output, currency):
    """Write the list atomically with owner-only permissions on creation."""
    combined = pd.concat(tables, ignore_index=True) if tables else pd.DataFrame(columns=LAPSED_COLUMNS)
    combined["revenue"] = (
        combined["revenue"].round(currency_decimals(currency)) if len(combined) else combined["revenue"]
    )
    import os
    from tempfile import NamedTemporaryFile

    temporary = None
    try:
        with NamedTemporaryFile(mode="w", encoding="utf-8", newline="", dir=output.parent, delete=False) as handle:
            temporary = handle.name
            combined.to_csv(handle, columns=LAPSED_COLUMNS, index=False, date_format="%Y-%m-%d")
        os.replace(temporary, output)
    finally:
        if temporary is not None and os.path.exists(temporary):
            os.unlink(temporary)
    return {"path": str(output), "rows": len(combined)}
