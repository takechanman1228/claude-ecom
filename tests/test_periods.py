"""Tests for calendar period utilities."""

from datetime import date, timedelta

import pandas as pd
import pytest

from claude_ecom.periods import (
    DataRangeError,
    PeriodRange,
    apply_data_range,
    complete_month_span,
    compute_data_coverage,
    data_date_range,
    max_missing_days,
    month_index,
    prior_trailing_window,
    trailing_window,
    window_coverage,
)


class TestTrailingWindow:
    def test_30_day(self):
        p = trailing_window(date(2026, 3, 15), 30)
        assert p.start == date(2026, 2, 14)
        assert p.end == date(2026, 3, 15)
        assert p.label == "Past 30 Days"

    def test_90_day(self):
        p = trailing_window(date(2026, 3, 15), 90)
        assert p.start == date(2025, 12, 16)
        assert p.end == date(2026, 3, 15)
        assert p.label == "Past 90 Days"


class TestComputeDataCoverage:
    """A trailing period is covered when its window lies inside the data's date range."""

    @staticmethod
    def _df(first, last):
        return pd.DataFrame({"order_date": pd.to_datetime([first, last])})

    def test_short_data_only_30d(self):
        cov = compute_data_coverage(self._df("2025-06-01", "2025-08-01"))  # 62 days
        assert cov == {"30d": True, "90d": False, "365d": False}

    def test_medium_data_30d_90d(self):
        cov = compute_data_coverage(self._df("2025-01-01", "2025-06-01"))  # 152 days
        assert cov == {"30d": True, "90d": True, "365d": False}

    def test_long_data_all_periods(self):
        cov = compute_data_coverage(self._df("2024-01-01", "2025-06-01"))  # 518 days
        assert cov == {"30d": True, "90d": True, "365d": True}

    def test_exactly_30_days_covers_30d(self):
        """30 days of data is enough to *report* 30d (comparison is judged separately)."""
        cov = compute_data_coverage(self._df("2025-06-01", "2025-06-30"))
        assert cov == {"30d": True, "90d": False, "365d": False}

    def test_very_short_data_none(self):
        cov = compute_data_coverage(self._df("2025-06-01", "2025-06-20"))  # 20 days
        assert cov == {"30d": False, "90d": False, "365d": False}

    def test_one_year_of_data_covers_365d(self):
        cov = compute_data_coverage(self._df("2025-01-01", "2025-12-31"))
        assert cov["365d"] is True

    def test_ref_after_data_end_reduces_coverage(self):
        """A reference date past the last order leaves the window's tail unknown."""
        df = self._df("2025-06-01", "2025-06-30")
        assert compute_data_coverage(df, ref=date(2025, 7, 15))["30d"] is False

    def test_no_dated_orders(self):
        df = pd.DataFrame({"order_date": pd.to_datetime([])})
        assert compute_data_coverage(df) == {"30d": False, "90d": False, "365d": False}
        assert data_date_range(df) is None


class TestWindowCoverage:
    def test_fully_inside(self):
        cov = window_coverage(
            date(2025, 1, 1), date(2025, 12, 31), PeriodRange("x", date(2025, 3, 1), date(2025, 3, 31))
        )
        assert cov == {
            "start": "2025-03-01",
            "end": "2025-03-31",
            "days": 31,
            "days_covered": 31,
            "coverage": 1.0,
            "complete": True,
        }

    def test_partly_before_data_start(self):
        """The 401-day case: prior 365d window holds only 36 days of data."""
        prior = prior_trailing_window(date(2026, 2, 5), 365)
        cov = window_coverage(date(2025, 1, 1), date(2026, 2, 5), prior)
        assert cov["days"] == 365
        assert cov["days_covered"] == 36
        assert cov["complete"] is False

    def test_entirely_outside(self):
        cov = window_coverage(
            date(2025, 1, 1), date(2025, 12, 31), PeriodRange("x", date(2024, 1, 1), date(2024, 1, 31))
        )
        assert cov["days_covered"] == 0
        assert cov["coverage"] == 0.0
        assert cov["complete"] is False

    def test_missing_days_allowed_is_one_per_hundred(self):
        assert [max_missing_days(n) for n in (1, 28, 30, 31, 90, 99, 100, 199, 200, 365)] == [
            0,
            0,
            0,
            0,
            0,
            0,
            1,
            1,
            2,
            3,
        ]

    def test_short_windows_need_every_day(self):
        """Regression: 29 of 30 days used to count as complete, so the missing day was a zero-sales day."""
        window = PeriodRange("x", date(2025, 1, 1), date(2025, 1, 30))
        assert window_coverage(date(2025, 1, 1), date(2025, 12, 31), window)["complete"] is True
        cov = window_coverage(date(2025, 1, 2), date(2025, 12, 31), window)
        assert cov["days_covered"] == 29
        assert cov["complete"] is False

    def test_100_day_window_may_miss_one_day(self):
        window = PeriodRange("x", date(2025, 1, 1), date(2025, 4, 10))  # 100 days
        assert window_coverage(date(2025, 1, 2), date(2025, 12, 31), window)["complete"] is True  # 99 of 100
        assert window_coverage(date(2025, 1, 3), date(2025, 12, 31), window)["complete"] is False  # 98 of 100

    def test_365_day_window_may_miss_three_days(self):
        """Regression: 347 of 365 days used to count as complete (uniform712.csv gave +5.2% on flat sales)."""
        prior = prior_trailing_window(date(2025, 12, 12), 365)
        assert window_coverage(date(2024, 1, 1), date(2025, 12, 12), prior)["days_covered"] == 347
        assert window_coverage(date(2024, 1, 1), date(2025, 12, 12), prior)["complete"] is False
        start = prior.start
        assert window_coverage(start + timedelta(days=3), date(2025, 12, 12), prior)["complete"] is True
        assert window_coverage(start + timedelta(days=4), date(2025, 12, 12), prior)["complete"] is False

    def test_keys_unchanged(self):
        cov = window_coverage(
            date(2025, 1, 1), date(2025, 1, 31), PeriodRange("x", date(2025, 1, 1), date(2025, 1, 31))
        )
        assert set(cov) == {"start", "end", "days", "days_covered", "coverage", "complete"}


class TestCompleteMonths:
    def test_partial_first_and_last_months_are_left_out(self):
        span = complete_month_span(date(2025, 1, 2), date(2025, 3, 10))
        assert span == (month_index(2025, 2), month_index(2025, 2))

    def test_whole_months(self):
        assert complete_month_span(date(2025, 1, 1), date(2025, 3, 31)) == (month_index(2025, 1), month_index(2025, 3))

    def test_none_when_no_month_is_whole(self):
        assert complete_month_span(date(2025, 1, 5), date(2025, 2, 20)) is None


class TestApplyDataRange:
    @staticmethod
    def _df(*days):
        return pd.DataFrame({"order_date": pd.to_datetime(list(days)), "amount": 1.0})

    def test_default_is_first_and_last_order(self):
        _, rng = apply_data_range(self._df("2025-01-05", "2025-02-10"))
        assert rng.bounds == (date(2025, 1, 5), date(2025, 2, 10))
        assert rng.declared_start is None and rng.declared_end is None

    def test_declared_range_widens(self):
        _, rng = apply_data_range(self._df("2025-01-05", "2025-02-10"), data_start="2025-01-01", data_end="2025-02-28")
        assert rng.bounds == (date(2025, 1, 1), date(2025, 2, 28))
        assert (rng.first_order, rng.last_order) == (date(2025, 1, 5), date(2025, 2, 10))
        assert rng.source_text() == "--data-start to --data-end"

    @pytest.mark.parametrize(
        "kw, text",
        [
            ({"data_start": "2025-01-06"}, "after the first order date"),
            ({"data_end": "2025-02-09"}, "before the last order date"),
            ({"data_start": "2025-03-01", "data_end": "2025-02-01"}, "is after --data-end"),
            ({"data_start": "01/01/2025"}, "YYYY-MM-DD"),
            ({"as_of": "2025-01-01"}, "before the start of the data"),
        ],
    )
    def test_invalid_declarations_are_rejected(self, kw, text):
        with pytest.raises(DataRangeError, match=text):
            apply_data_range(self._df("2025-01-05", "2025-02-10"), **kw)

    def test_as_of_drops_later_rows_and_ends_the_range(self):
        df = self._df("2025-01-05", "2025-01-20", "2025-02-10")
        df.attrs = {"currency": "USD"}
        out, rng = apply_data_range(df, as_of="2025-01-25")
        assert len(out) == 2
        assert out.attrs == {"currency": "USD"}
        # The file has orders after the as-of date, so it covers every day up to it.
        assert rng.bounds == (date(2025, 1, 5), date(2025, 1, 25))
        assert rng.last_order == date(2025, 1, 20)

    def test_as_of_after_the_data_does_not_extend_it(self):
        _, rng = apply_data_range(self._df("2025-01-05", "2025-02-10"), as_of="2025-03-01")
        assert rng.end == date(2025, 2, 10)


class TestPriorTrailingWindow:
    def test_30_day_prior(self):
        p = prior_trailing_window(date(2026, 3, 15), 30)
        # Current window: [2026-02-14, 2026-03-15]
        # Prior window: [2026-01-15, 2026-02-13]
        assert p.end == date(2026, 2, 13)
        assert p.start == date(2026, 1, 15)
        assert p.label == "Prior 30 Days"

    def test_90_day_prior(self):
        p = prior_trailing_window(date(2026, 3, 15), 90)
        # Current window: [2025-12-16, 2026-03-15]
        # Prior window: [2025-09-17, 2025-12-15]
        assert p.end == date(2025, 12, 15)
        assert p.start == date(2025, 9, 17)
        assert p.label == "Prior 90 Days"

    def test_windows_dont_overlap(self):
        ref = date(2026, 3, 15)
        current = trailing_window(ref, 30)
        prior = prior_trailing_window(ref, 30)
        assert prior.end < current.start
