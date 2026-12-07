"""Check results, issue ranking, and action candidates."""

from __future__ import annotations

from dataclasses import dataclass


@dataclass
class CheckResult:
    """A single check evaluation."""

    check_id: str
    category: str
    severity: str  # critical, high, medium, low
    result: str  # pass, watch, fail, na
    message: str = ""
    current_value: float | str | None = None
    threshold: float | str | None = None
    measured_amount: float | None = None
    amount_definition: str = ""

    def measured_figure(self, decimals: int) -> dict:
        if self.measured_amount is None:
            return {}
        return {
            "measured_amount": round(self.measured_amount, decimals),
            "amount_definition": self.amount_definition,
        }


def build_top_issues(checks: list[CheckResult], max_issues: int = 10, *, decimals: int = 2) -> list[dict]:
    """Rank failures before watches, then by measured amount and check ID."""
    flagged = (check for check in checks if check.result in ("fail", "watch"))
    ranked = sorted(
        flagged,
        key=lambda check: (
            check.result != "fail",
            check.measured_amount is None,
            -(check.measured_amount or 0),
            check.check_id,
        ),
    )
    return [
        {
            "id": check.check_id,
            "category": check.category,
            "severity": check.severity,
            "result": check.result,
            "message": check.message,
            **check.measured_figure(decimals),
        }
        for check in ranked[:max_issues]
    ]


_SEVERITY_TIMELINE = {
    "critical": "this_week",
    "high": "this_month",
    "medium": "this_quarter",
    "low": "this_quarter",
}

# Action suggestion templates keyed by check_id
_ACTION_TEMPLATES: dict[str, str] = {
    "monthly_revenue_trend": "Audit acquisition channels for spend or efficiency changes",
    "aov_trend": "Analyze category mix shift and review promotional calendar",
    "order_count_trend": "Review traffic sources and conversion funnel for volume drops",
    "repeat_customer_revenue_share": "Launch tiered loyalty program and post-purchase email automation",
    "revenue_concentration_top10": "Diversify customer acquisition channels to reduce concentration",
    "avg_discount_rate_trend": "Cap discount depth and shift to value-added incentives",
    "daily_revenue_volatility": "Shift promotional budget from flash sales to always-on acquisition",
    "large_order_dependency": "Analyze large-order dependency and diversify revenue sources",
    "discounted_order_ratio": "Restrict promo code distribution to targeted segments",
    "discount_depth_trend": "Freeze discount escalation and introduce non-discount incentives",
    "category_margin_variance": "Review pricing for negative-margin categories",
    "free_shipping_threshold_effectiveness": "Adjust free-shipping threshold to 1.2x median AOV",
    "repeat_purchase_rate": "Deploy post-purchase engagement sequence to improve repeat purchase conversion",
    "champions_loyal_share": "Build VIP program for top customers to grow Champions segment",
    "at_risk_segment_share": "Launch win-back campaigns for At-Risk customer segment",
    "lost_segment_share": "Implement automated reactivation flows for Lost customers",
    "days_to_second_purchase": "Shorten second-purchase window with replenishment reminders",
    "top20_revenue_concentration": "Create discovery merchandising for mid-tier products",
    "converting_sku_rate": "Conduct SKU rationalization for non-converting products",
    "multi_item_order_rate": "Introduce product bundles to increase multi-item orders",
    "cross_sell_pair_lift": "Build cross-sell recommendations from high-lift product pairs",
    "lifecycle_stage_distribution": "Accelerate new product launches to replace declining SKUs",
    "price_tier_distribution": "Expand price tier coverage with entry-level or premium options",
}


def build_action_candidates(top_issues: list[dict], max_actions: int = 10) -> list[dict]:
    """Build action candidates from top issues with severity-based timelines.

    Each entry contains action, source_check, severity, and timeline.
    """
    actions = []
    seen_checks: set[str] = set()
    for issue in top_issues:
        if len(actions) >= max_actions:
            break
        cid = issue["id"]
        if cid in seen_checks:
            continue
        seen_checks.add(cid)
        action_text = _ACTION_TEMPLATES.get(cid, f"Address {issue['message']}")
        actions.append(
            {
                "action": action_text,
                "source_check": cid,
                "severity": issue["severity"],
                "timeline": _SEVERITY_TIMELINE.get(issue["severity"].lower(), "this_quarter"),
            }
        )
    return actions
