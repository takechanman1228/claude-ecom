"""Tests for claude_ecom.checks."""

from claude_ecom.checks import (
    CheckResult,
    build_action_candidates,
    build_top_issues,
    estimate_revenue_impact,
)


class TestEstimateImpact:
    def test_pass_excluded(self):
        checks = [CheckResult("monthly_revenue_trend", "revenue", "high", "pass")]
        impacts = estimate_revenue_impact(checks, 1_000_000)
        assert len(impacts) == 0

    def test_fail_has_impact(self):
        checks = [CheckResult("monthly_revenue_trend", "revenue", "critical", "fail")]
        impacts = estimate_revenue_impact(checks, 1_000_000)
        assert "monthly_revenue_trend" in impacts
        assert impacts["monthly_revenue_trend"]["annual_revenue_impact"] > 0
        assert impacts["monthly_revenue_trend"]["confidence"] == "high"

    def test_watch_is_half_of_fail(self):
        """Results are pass/watch/fail; the watch discount used to test for "warning" and never applied."""
        checks = [
            CheckResult("repeat_purchase_rate", "customer", "critical", "fail"),
            CheckResult("champions_loyal_share", "customer", "critical", "watch"),
        ]
        impacts = estimate_revenue_impact(checks, 1_000_000)
        assert impacts["repeat_purchase_rate"]["annual_revenue_impact"] == 30_000
        assert impacts["champions_loyal_share"]["annual_revenue_impact"] == 15_000

    def test_watch_ranks_below_fail_of_same_severity_by_impact(self):
        checks = [
            CheckResult("daily_revenue_volatility", "revenue", "medium", "watch", "w"),
            CheckResult("large_order_dependency", "revenue", "medium", "fail", "f"),
        ]
        issues = {i["id"]: i for i in build_top_issues(checks, 1_000_000)}
        assert issues["daily_revenue_volatility"]["estimated_annual_impact"] == 2_500
        assert issues["large_order_dependency"]["estimated_annual_impact"] == 5_000


class TestBuildTopIssues:
    def test_excludes_pass(self):
        checks = [
            CheckResult("monthly_revenue_trend", "revenue", "high", "pass"),
            CheckResult("repeat_customer_revenue_share", "revenue", "critical", "fail", "test", 0.1, 0.3),
        ]
        issues = build_top_issues(checks, 1_000_000)
        assert len(issues) == 1
        assert issues[0]["id"] == "repeat_customer_revenue_share"

    def test_sorted_by_severity(self):
        checks = [
            CheckResult("daily_revenue_volatility", "revenue", "medium", "watch", "low sev"),
            CheckResult("repeat_customer_revenue_share", "revenue", "critical", "fail", "high sev"),
        ]
        issues = build_top_issues(checks, 1_000_000)
        assert issues[0]["id"] == "repeat_customer_revenue_share"

    def test_max_issues(self):
        checks = [CheckResult(f"test_check_{i}", "revenue", "medium", "fail") for i in range(20)]
        issues = build_top_issues(checks, 1_000_000, max_issues=5)
        assert len(issues) <= 5

    def test_has_estimated_impact(self):
        checks = [CheckResult("repeat_customer_revenue_share", "revenue", "critical", "fail", "test", 0.1, 0.3)]
        issues = build_top_issues(checks, 1_000_000)
        assert "estimated_annual_impact" in issues[0]


class TestBuildActionCandidates:
    def test_generates_actions(self):
        issues = [
            {
                "id": "multi_item_order_rate",
                "category": "product",
                "severity": "high",
                "result": "fail",
                "message": "test",
                "estimated_annual_impact": 50000,
            },
        ]
        actions = build_action_candidates(issues)
        assert len(actions) >= 1
        assert actions[0]["source_check"] == "multi_item_order_rate"
        assert actions[0]["timeline"] == "this_month"

    def test_max_actions(self):
        issues = [
            {
                "id": f"test_check_{i}",
                "category": "revenue",
                "severity": "medium",
                "result": "fail",
                "message": "test",
                "estimated_annual_impact": 1000,
            }
            for i in range(20)
        ]
        actions = build_action_candidates(issues, max_actions=5)
        assert len(actions) <= 5

    def test_severity_timeline_mapping(self):
        issues = [
            {
                "id": "repeat_customer_revenue_share",
                "category": "revenue",
                "severity": "critical",
                "result": "fail",
                "message": "test",
                "estimated_annual_impact": 100000,
            },
        ]
        actions = build_action_candidates(issues)
        assert actions[0]["timeline"] == "this_week"
