"""Calendar period utilities for business reviews."""

from __future__ import annotations

import calendar
from dataclasses import dataclass
from datetime import date, datetime, timedelta

import pandas as pd


@dataclass
class PeriodRange:
    """A labelled date range representing a business period."""

    label: str  # e.g. "February 2026", "Q1 2026", "2025"
    start: date
    end: date


def trailing_window(ref: date, days: int) -> PeriodRange:
    """Trailing N-day window ending at ref (inclusive)."""
    start = ref - timedelta(days=days - 1)
    return PeriodRange(
        label=f"Past {days} Days",
        start=start,
        end=ref,
    )


# ---------------------------------------------------------------------------
# Data coverage & prior trailing window
# ---------------------------------------------------------------------------

# Trailing windows the review reports on, in days.
PERIOD_DAYS = {"30d": 30, "90d": 90, "365d": 365}


def data_date_range(orders: pd.DataFrame) -> tuple[date, date] | None:
    """First and last order date in *orders*, or ``None`` when there are none."""
    od = orders["order_date"]
    lo, hi = od.min(), od.max()
    if pd.isna(lo) or pd.isna(hi):
        return None
    return lo.date(), hi.date()


def compute_data_coverage(
    orders: pd.DataFrame, ref: date | None = None, *, data_range: tuple[date, date] | None = None
) -> dict[str, bool]:
    """Check which trailing periods the data actually covers.

    Returns ``{"30d": bool, "90d": bool, "365d": bool}``. A period is covered
    when its trailing window ending at *ref* (default: the end of the data)
    is complete inside the data's date range (see :func:`window_coverage`).
    *data_range* is that range; by default the first and last order date.
    Whether the *prior* window is also covered -- i.e. whether a
    period-over-period comparison is possible -- is a separate question
    answered per period block.
    """
    rng = data_range or data_date_range(orders)
    if rng is None:
        return {k: False for k in PERIOD_DAYS}
    data_start, data_end = rng
    ref = ref or data_end
    return {
        k: window_coverage(data_start, data_end, trailing_window(ref, days))["complete"]
        for k, days in PERIOD_DAYS.items()
    }


def prior_trailing_window(ref: date, days: int) -> PeriodRange:
    """Prior N-day window ending the day before the current window starts.

    If the current trailing window is ``[ref - days + 1, ref]``, the prior
    window is ``[ref - 2*days + 1, ref - days]``.
    """
    current_start = ref - timedelta(days=days - 1)
    prior_end = current_start - timedelta(days=1)
    prior_start = prior_end - timedelta(days=days - 1)
    return PeriodRange(
        label=f"Prior {days} Days",
        start=prior_start,
        end=prior_end,
    )


# ---------------------------------------------------------------------------
# Window coverage — is a date window actually inside the data we were given?
# ---------------------------------------------------------------------------


def max_missing_days(window_days: int) -> int:
    """Days of a window that may fall outside the data range while the window still counts as complete.

    One day per full hundred days of the window: none for windows of up to
    99 days (every calendar month, the 30d and 90d windows), three for a
    365-day window. A day outside the data range has unknown sales; inside a
    window that is compared or reported as a whole it would count as a day
    of zero sales, so only a sliver of a long window may be missing.
    """
    return max(0, int(window_days)) // 100


def missing_days_rule(window_days: int) -> str:
    """The completeness rule for a window of *window_days*, as a clause for a reason text."""
    allowed = max_missing_days(window_days)
    if allowed == 0:
        return "a window under 100 days must lie wholly inside the data"
    return f"at most {allowed} may be missing (one per hundred days)"


def window_coverage(data_start: date, data_end: date, window: PeriodRange) -> dict:
    """Describe how much of *window* falls inside ``[data_start, data_end]``.

    Days outside the data range are *unknown*, not zero: a metric computed
    over a partially covered window must not be compared as if it were whole.

    Returns ``{"start", "end", "days", "days_covered", "coverage", "complete"}``
    with ISO date strings; ``complete`` is true when the days outside the data
    range are at most :func:`max_missing_days` of the window's length.
    """
    days = (window.end - window.start).days + 1
    lo = max(window.start, data_start)
    hi = min(window.end, data_end)
    days_covered = max(0, (hi - lo).days + 1)
    coverage = days_covered / days if days > 0 else 0.0
    return {
        "start": window.start.isoformat(),
        "end": window.end.isoformat(),
        "days": days,
        "days_covered": days_covered,
        "coverage": round(coverage, 4),
        "complete": days > 0 and days - days_covered <= max_missing_days(days),
    }


# ---------------------------------------------------------------------------
# Calendar months fully inside the data
# ---------------------------------------------------------------------------


def month_index(year, month):
    """Months since year 0 (``year * 12 + month - 1``): sortable, and adjacent months differ by one."""
    return year * 12 + month - 1


def month_label(idx: int) -> str:
    """``YYYY-MM`` for a :func:`month_index` value."""
    return f"{idx // 12}-{idx % 12 + 1:02d}"


def days_in_month(idx: int) -> int:
    """Calendar days of the month with :func:`month_index` *idx*."""
    return calendar.monthrange(idx // 12, idx % 12 + 1)[1]


def complete_month_span(data_start: date, data_end: date) -> tuple[int, int] | None:
    """First and last calendar month lying wholly inside ``[data_start, data_end]``, as month indexes.

    A month is complete under the same rule as any other window
    (:func:`max_missing_days` allows none for a month): the data has to
    cover it from its first to its last day. ``None`` when no month is.
    """
    first = month_index(data_start.year, data_start.month) + (0 if data_start.day == 1 else 1)
    last = month_index(data_end.year, data_end.month)
    if data_end.day != calendar.monthrange(data_end.year, data_end.month)[1]:
        last -= 1
    return (first, last) if first <= last else None


# ---------------------------------------------------------------------------
# The data range: declared by the caller, or the first and last order date
# ---------------------------------------------------------------------------


class DataRangeError(ValueError):
    """A declared data range or ``--as-of`` date that contradicts the order file."""


@dataclass
class DataRange:
    """The dates the analysis treats as covered by the data, and where they come from.

    ``start`` and ``end`` bound the range: days inside it without orders are
    days of zero sales, days outside it are unknown. ``start`` is the
    declared start (``--data-start``) or else the first order date; ``end``
    is the declared end (``--data-end``) or else the last order date, and
    never later than ``as_of``. ``first_order`` and ``last_order`` are the
    order dates actually present after ``as_of`` is applied.
    """

    start: date
    end: date
    first_order: date
    last_order: date
    declared_start: date | None = None
    declared_end: date | None = None
    as_of: date | None = None

    @property
    def bounds(self) -> tuple[date, date]:
        return self.start, self.end

    def source_text(self) -> str:
        """How the range was set, for messages: e.g. 'first order date to --data-end'."""
        start = "--data-start" if self.declared_start else "first order date"
        if self.as_of and self.end == self.as_of:
            end = "--as-of"
        elif self.declared_end:
            end = "--data-end"
        else:
            end = "last order date"
        return f"{start} to {end}"


def parse_date_option(value, option: str) -> date | None:
    """A ``YYYY-MM-DD`` option value as a date (``None`` stays ``None``); raises :class:`DataRangeError`."""
    if value is None or (isinstance(value, str) and not value.strip()):
        return None
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    try:
        return date.fromisoformat(str(value).strip())
    except ValueError:
        raise DataRangeError(f"{option} must be a date as YYYY-MM-DD, got {value!r}.") from None


def _rows_up_to(orders: pd.DataFrame, last_day: date) -> pd.DataFrame:
    """Rows dated on or before *last_day* (rows without a date are kept); ``attrs`` are preserved."""
    od = orders["order_date"]
    tz = getattr(od.dt, "tz", None)
    after = od >= pd.Timestamp(last_day + timedelta(days=1), tz=tz)
    if not after.any():
        return orders
    out = orders.loc[~after].copy()
    out.attrs = dict(getattr(orders, "attrs", None) or {})
    return out


def apply_data_range(
    orders: pd.DataFrame,
    *,
    data_start=None,
    data_end=None,
    as_of=None,
) -> tuple[pd.DataFrame, DataRange | None]:
    """Apply ``--as-of`` and the declared data range to *orders*.

    * ``as_of``: data after this date is ignored everywhere -- the rows are
      dropped here, so every figure, check and comparison sees the store as
      it stood at the end of that day. When the file has orders after it, it
      covers that day completely, so the range ends on it.
    * ``data_start`` / ``data_end``: the range the export really covers,
      when it is wider than the first and last order date (a store with no
      orders in the export's first or last days). Days inside it without
      orders are real zeros. A declared range may not exclude an order in
      the file.

    Returns the rows to analyse and the resolved :class:`DataRange`
    (``None`` when no dated order remains). Raises :class:`DataRangeError`
    for an invalid declaration.
    """
    ds = parse_date_option(data_start, "--data-start")
    de = parse_date_option(data_end, "--data-end")
    ao = parse_date_option(as_of, "--as-of")
    if ds and de and ds > de:
        raise DataRangeError(f"--data-start ({ds}) is after --data-end ({de}).")

    full = data_date_range(orders)
    if full is not None:
        first, last = full
        if ds and ds > first:
            raise DataRangeError(
                f"--data-start ({ds}) is after the first order date in the file ({first}). The declared range "
                "must contain every order in the file; leave --data-start out or set it on or before that date."
            )
        if de and de < last:
            raise DataRangeError(
                f"--data-end ({de}) is before the last order date in the file ({last}). The declared range "
                "must contain every order in the file; use --as-of to analyse the data up to an earlier date."
            )
        start_bound = ds or first
        if ao and ao < start_bound:
            raise DataRangeError(f"--as-of ({ao}) is before the start of the data ({start_bound}).")
    elif ds and ao and ao < ds:
        raise DataRangeError(f"--as-of ({ao}) is before --data-start ({ds}).")

    if ao:
        orders = _rows_up_to(orders, ao)
    rng = data_date_range(orders)
    if rng is None:
        return orders, None
    first, last = rng
    end = de or (full[1] if full else last)
    if ao:
        end = min(end, ao)
    return orders, DataRange(
        start=ds or first,
        end=end,
        first_order=first,
        last_order=last,
        declared_start=ds,
        declared_end=de,
        as_of=ao,
    )
