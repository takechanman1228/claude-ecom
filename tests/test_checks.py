"""Tests for claude_ecom.checks."""

from claude_ecom.checks import (
    CheckResult,
    build_action_candidates,
    build_top_issues,
)


class TestBuildTopIssues:
    def test_excludes_pass(self):
        checks = [
            CheckResult("monthly_performance_trend", "revenue", "high", "pass"),
            CheckResult("repeat_customer_revenue_share", "revenue", "critical", "fail", "test", 0.1, 0.3),
        ]
        issues = build_top_issues(checks)
        assert len(issues) == 1
        assert issues[0]["id"] == "repeat_customer_revenue_share"

    def test_fail_before_watch_then_severity_then_measured_amount_then_id(self):
        checks = [
            CheckResult("watch", "revenue", "critical", "watch", measured_amount=1000),
            CheckResult("c", "revenue", "high", "fail"),
            CheckResult("b", "revenue", "high", "fail", measured_amount=100),
            CheckResult("a", "revenue", "medium", "fail", measured_amount=100),
            CheckResult("d", "revenue", "medium", "fail", measured_amount=200),
            CheckResult("e", "revenue", "critical", "fail"),
            CheckResult("unavailable", "revenue", "critical", "na"),
        ]
        issues = build_top_issues(checks)
        assert [issue["id"] for issue in issues] == ["e", "b", "c", "d", "a", "watch"]

    def test_action_follows_the_worst_component(self):
        def monthly(aov, orders):
            parts = {
                "revenue_per_day": {"result": "pass"},
                "aov": {"result": aov},
                "orders_per_day": {"result": orders},
            }
            return CheckResult("monthly_performance_trend", "revenue", "high", "fail", components=parts)

        aov_issue = build_top_issues([monthly("fail", "pass")])
        assert aov_issue[0]["component"] == "aov"
        assert "mix" in build_action_candidates(aov_issue)[0]["action"]
        orders_issue = build_top_issues([monthly("pass", "fail")])
        assert orders_issue[0]["component"] == "orders_per_day"
        assert "acquisition" in build_action_candidates(orders_issue)[0]["action"]

    def test_max_issues(self):
        checks = [CheckResult(f"test_check_{i}", "revenue", "medium", "fail") for i in range(20)]
        issues = build_top_issues(checks, max_issues=5)
        assert len(issues) <= 5

    def test_no_amount_without_observed_evidence(self):
        checks = [CheckResult("repeat_customer_revenue_share", "revenue", "critical", "fail", "test", 0.1, 0.3)]
        issues = build_top_issues(checks)
        assert "measured_amount" not in issues[0]


class TestBuildActionCandidates:
    def test_generates_actions(self):
        issues = [
            {
                "id": "multi_item_order_rate",
                "category": "product",
                "severity": "high",
                "result": "fail",
                "message": "test",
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
            },
        ]
        actions = build_action_candidates(issues)
        assert actions[0]["timeline"] == "this_week"
