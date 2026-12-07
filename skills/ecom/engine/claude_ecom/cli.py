"""CLI entry point for claude-ecom."""

from __future__ import annotations

import json
import re
import sys
from datetime import date, datetime, timedelta
from pathlib import Path
from subprocess import TimeoutExpired
from zoneinfo import ZoneInfo

import click
import pandas as pd

from claude_ecom import __version__, shopify_sync
from claude_ecom.loader import (
    GENERIC_ORDER_REQUIRED,
    SHOPIFY_ORDER_COLUMNS,
    MixedCurrencyError,
    _auto_map_columns,
    _format_from_columns,
    _fuzzy_map_columns,
    _read_table,
    load_orders,
    require_single_currency,
    shopify_historical_status_warning,
)
from claude_ecom.metrics import adjustment_mask
from claude_ecom.periods import DataRangeError, parse_date_option
from claude_ecom.query import COMPARE_MODES, DEFAULT_METRICS, METRICS, NAMED_DIMS, PERIOD_FORMS, QueryError
from claude_ecom.report import generate_review_json, review_json_filename
from claude_ecom.shopify import API_VERSION as SHOPIFY_API_VERSION
from claude_ecom.shopify_cli import ShopifyError


@click.group()
@click.version_option(version=__version__)
def cli():
    """claude-ecom: Ecommerce data analytics toolkit."""
    pass


@cli.group()
def shopify():
    """Connect, sync and check Shopify sales data."""


@shopify.command("convert")
@click.argument("jsonl", type=click.Path(exists=True, dir_okay=False, path_type=Path))
@click.option(
    "--shop",
    required=True,
    type=click.Path(exists=True, dir_okay=False, path_type=Path),
    help="Shop context JSON from the Admin API.",
)
@click.option(
    "--status",
    type=click.Path(exists=True, dir_okay=False, path_type=Path),
    help="Bulk operation status JSON with objectCount and createdAt.",
)
@click.option("--expected-objects", type=click.IntRange(min=0), help="Override the status objectCount.")
@click.option(
    "--out", required=True, type=click.Path(file_okay=False, path_type=Path), help="Directory for orders.parquet."
)
@click.option("--api-version", default=SHOPIFY_API_VERSION, show_default=True, help="API version used for the export.")
@click.option("--store", help="Shop identifier when the context omits it.")
@click.option("--merge", is_flag=True, help="Replace orders present in the export in an existing orders.parquet.")
@click.option("--allow-incomplete", is_flag=True, help="Write a standalone partial file with completeness warnings.")
def shopify_convert(jsonl, shop, status, expected_objects, out, api_version, store, merge, allow_incomplete):
    """Convert a local Shopify bulk-operation JSONL export to Parquet."""
    from claude_ecom.shopify import IncompleteExport, convert

    try:
        result = convert(
            jsonl,
            json.loads(shop.read_text()),
            out / "orders.parquet",
            status=json.loads(status.read_text()) if status else None,
            expected_objects=expected_objects,
            api_version=api_version,
            store=store,
            merge=merge,
            allow_incomplete=allow_incomplete,
        )
    except IncompleteExport as exc:
        click.echo(f"Error: {exc}", err=True)
        raise click.exceptions.Exit(2) from exc
    except (OSError, ValueError, KeyError, TypeError, AttributeError) as exc:
        raise click.ClickException(str(exc)) from exc
    click.echo(json.dumps(result, ensure_ascii=False, indent=2, allow_nan=False))


def _shopify_command(action, *, compact=False, **kwargs):
    code = 0
    try:
        result = action(**kwargs)
    except ShopifyError as exc:
        result, code = exc.payload(), 2
    except TimeoutExpired:
        result = ShopifyError("offline", "Shopify did not respond; check your connection and retry.").payload()
        code = 2
    except OSError:
        result = ShopifyError("cache_error", "Check access to the local Shopify cache and try again.").payload()
        code = 2
    except (KeyError, TypeError, ValueError, AttributeError):
        result = ShopifyError("invalid_response", "Shopify returned invalid data; check the CLI and retry.").payload()
        code = 2
    click.echo(json.dumps(result, ensure_ascii=False, indent=None if compact else 2, allow_nan=False))
    if code:
        raise click.exceptions.Exit(code)


def _duration(ctx, param, value):
    match = re.fullmatch(r"([0-9]{1,9})([smhd]?)", value)
    if not match:
        raise click.BadParameter("Use seconds or a duration such as 100s, 5m, 6h or 1d.")
    number, unit = match.groups()
    return int(number) * {"": 1, "s": 1, "m": 60, "h": 3600, "d": 86400}[unit]


@shopify.command("connect")
@click.option("--store", required=True, help="Store handle or myshopify.com domain.")
def shopify_connect(store):
    """Approve read access in your browser and show the shop context."""
    _shopify_command(shopify_sync.connect, store=store, notify=lambda text: click.echo(text, err=True))


@shopify.command("sync")
@click.option("--store", required=True, help="Store handle or myshopify.com domain.")
@click.option("--full", is_flag=True, help="Start a full refresh when there is no pending export.")
@click.option("--max-age", default="6h", callback=_duration, show_default=True, help="Skip a cache newer than this.")
@click.option(
    "--wait",
    default="100s",
    callback=_duration,
    show_default=True,
    help="Time budget to submit and fetch an export. Zero submits only.",
)
@click.option("--json", "compact", is_flag=True, help="Print compact JSON.")
def shopify_sync_command(store, full, max_age, wait, compact):
    """Refresh the local cache or resume an earlier export."""
    _shopify_command(
        shopify_sync.sync, compact=compact, store=store, full=full, max_age=timedelta(seconds=max_age), wait=wait
    )


@shopify.command("status")
@click.option("--json", "compact", is_flag=True, help="Print compact JSON.")
def shopify_status(compact):
    """List Shopify CLI sessions, caches and pending exports."""
    _shopify_command(shopify_sync.status, compact=compact)


@shopify.command("check")
@click.option("--store", required=True, help="Store handle or myshopify.com domain.")
@click.option("--month", help="Closed month in YYYY-MM form. Defaults to the last closed month.")
def shopify_check(store, month):
    """Compare monthly net sales and orders with Shopify's sales report."""
    _shopify_command(shopify_sync.check, store=store, month=month)


@shopify.command("forget")
@click.option("--store", required=True, help="Store handle or myshopify.com domain.")
def shopify_forget(store):
    """Delete the store's local cache."""
    _shopify_command(shopify_sync.forget, store=store)


def _orders_input(orders_path, store):
    if bool(orders_path) == bool(store):
        raise ShopifyError("invalid_input", "Supply either an order file or --store.")
    return str(shopify_sync.cached_path(store)) if store else orders_path


def _cache_analysis(orders, data_end, as_of, nrows):
    tz = ZoneInfo(orders.attrs["timezone"])
    sync_day = datetime.fromisoformat(orders.attrs["synced_through"]).astimezone(tz).date()
    last_complete_day = sync_day - timedelta(days=1)
    orders = orders.loc[orders["order_date"] < pd.Timestamp(sync_day)].copy()
    if orders.attrs.get("currency") == "mixed" and orders["currency"].nunique() == 1:
        orders.attrs["currency"] = orders["currency"].dropna().iloc[0]
    orders.attrs["load_warnings"] = [
        *(orders.attrs.get("load_warnings") or []),
        {
            "type": "shopify_complete_days",
            "message": (
                f"Shopify data runs through {last_complete_day} in {tz.key}. Sync-day and later rows are excluded."
            ),
        },
    ]
    if data_end is not None:
        data_end = min(data_end, last_complete_day)
    elif not nrows:
        data_end = last_complete_day
    if as_of is not None:
        as_of = min(as_of, last_complete_day)
    return orders, data_end, as_of, last_complete_day


# ---------------------------------------------------------------------------
# Options shared by review and query: facts the caller declares about the file
# ---------------------------------------------------------------------------

_CURRENCY_HELP = (
    "ISO 4217 code of the amounts (e.g. USD, JPY). Applies only when the file does not state its currency; "
    "if it does, the file's value is used and a conflict is reported."
)
_ONLY_CURRENCY_HELP = (
    "Keep only rows stated in this currency (e.g. USD). Required for files with multiple currencies. "
    "The output reports which source rows and currencies were excluded."
)
_REVENUE_DEFINITION_HELP = (
    "What the amount column means, e.g. 'Net sales after discounts, before tax and shipping'. Applies only when "
    "the file does not establish it (generic files); ignored when the loader derives it itself (Shopify exports)."
)


def _check_currency(value: str | None, option: str = "--currency") -> str | None:
    """Upper-cased 3-letter currency code, or None. Raises :class:`QueryError` for anything else."""
    if value is None or not value.strip():
        return None
    code = value.strip().upper()
    if len(code) != 3 or not code.isascii() or not code.isalpha():
        raise QueryError(f"{option} must be a 3-letter ISO 4217 code such as USD or JPY, got {value!r}.")
    return code


def _currency_callback(ctx, param, value):
    try:
        return _check_currency(value, "--" + param.name.replace("_", "-"))
    except QueryError as exc:
        raise click.BadParameter(str(exc)) from None


_DATA_START_HELP = (
    "First day the export covers, YYYY-MM-DD, when it is earlier than the first order (a store with no orders in "
    "its first days). Days from here to the first order count as days of zero sales. May not be after the first "
    "order. [default: first order date]"
)
_DATA_END_HELP = (
    "Last day the export covers, YYYY-MM-DD, when it is later than the last order. Days from the last order to "
    "here count as days of zero sales. May not be before the last order. [default: last order date]"
)
_AS_OF_HELP = (
    "Treat the data as ending on this date, YYYY-MM-DD: orders after it are ignored everywhere (every period, "
    "comparison, breakdown and check), and relative periods and trailing windows end on it. "
    "Shopify exports show order status at export time: later cancellations still exclude orders, and refunds "
    "usually have no date. Historical order status is not reconstructed. [default: end of the data]"
)


_DATE_FORMAT_HELP = (
    "How numeric day/month dates in the file are written: dayfirst (31/01/2025), monthfirst (01/31/2025), auto, "
    "or a strptime pattern such as '%d.%m.%Y %H:%M'. Year-first ISO dates are read as written. [default: auto, "
    "decided from the column; month-first with a warning when no date settles it]"
)
_TIMEZONE_HELP = (
    "The store's IANA time zone (e.g. America/New_York). Timestamps that carry a UTC offset or zone are converted "
    "to it before the order date is taken. [default: keep the wall-clock time as written]"
)


def _date_callback(ctx, param, value):
    if value is None or not str(value).strip():
        return None
    try:
        return parse_date_option(value, "--" + param.name.replace("_", "-"))
    except DataRangeError as exc:
        raise click.BadParameter(str(exc)) from None


def _error_text(exc: Exception, path: str) -> str:
    if isinstance(exc, FileNotFoundError):
        return f"file not found: {path}"
    if isinstance(exc, pd.errors.EmptyDataError):
        return f"{path} is empty"
    return str(exc) or exc.__class__.__name__


def _load_fail(path: str, exc: Exception) -> None:
    """Report a file that cannot be loaded (missing, empty, header-only, unreadable) in one line, exit 1."""
    text = _error_text(exc, path)
    click.echo(f"Error: {text}" if text.startswith(str(path)) else f"Error: could not load {path}: {text}", err=True)
    sys.exit(1)


# ---------------------------------------------------------------------------
# review command (single unified command)
# ---------------------------------------------------------------------------


@cli.command()
@click.argument("orders_path", required=False)
@click.option("--store", help="Read the local Shopify cache for this store instead of a file.")
@click.option(
    "--period",
    type=click.Choice(["30d", "90d", "365d"]),
    default=None,
    help="Focus on a specific period (default: auto-select all)",
)
@click.option("--output", default="./", help="Output directory for reports")
@click.option("--format", "fmt", default="auto", help="CSV format (shopify|generic|auto)")
@click.option("--nrows", default=None, type=int, help="Limit rows to read (for large files)")
@click.option("--currency", default=None, callback=_currency_callback, help=_CURRENCY_HELP)
@click.option("--only-currency", default=None, callback=_currency_callback, help=_ONLY_CURRENCY_HELP)
@click.option("--revenue-definition", "revenue_definition", default=None, help=_REVENUE_DEFINITION_HELP)
@click.option("--data-start", "data_start", default=None, callback=_date_callback, help=_DATA_START_HELP)
@click.option("--data-end", "data_end", default=None, callback=_date_callback, help=_DATA_END_HELP)
@click.option("--as-of", "as_of", default=None, callback=_date_callback, help=_AS_OF_HELP)
@click.option("--date-format", "date_format", default=None, help=_DATE_FORMAT_HELP)
@click.option("--timezone", default=None, help=_TIMEZONE_HELP)
def review(
    orders_path,
    store,
    period,
    output,
    fmt,
    nrows,
    currency,
    only_currency,
    revenue_definition,
    data_start,
    data_end,
    as_of,
    date_format,
    timezone,
):
    """Run a business review and generate review.json."""
    from claude_ecom.review_engine import build_review_data

    # Progress goes to stderr so stdout stays clean for callers that capture it.
    try:
        orders_path = _orders_input(orders_path, store)
    except ShopifyError as exc:
        click.echo(json.dumps(exc.payload()))
        raise click.exceptions.Exit(2) from None
    click.echo("Loading data...", err=True)
    try:
        orders = load_orders(
            orders_path,
            fmt=fmt,
            nrows=nrows,
            currency=currency,
            only_currency=only_currency,
            revenue_definition=revenue_definition,
            date_format=date_format,
            timezone=timezone,
        )
        reference_date = None
        if store:
            orders, data_end, as_of, reference_date = _cache_analysis(orders, data_end, as_of, nrows)
        require_single_currency(orders)
    except MixedCurrencyError as exc:
        click.echo(f"Error: {exc}", err=True)
        sys.exit(1)
    except Exception as exc:  # unreadable, empty or header-only file: one line, no traceback
        _load_fail(orders_path, exc)
    if nrows:
        click.echo(f"  (limited to {nrows:,} rows)", err=True)
    if orders.empty:
        # Every row was excluded (all orders cancelled, no usable dates...): say why and write nothing,
        # so no review is built from an empty table.
        for warning in orders.attrs.get("load_warnings") or []:
            click.echo(f"  - [{warning.get('type')}] {warning.get('message')}", err=True)
        if as_of:
            history = shopify_historical_status_warning(orders.attrs, data_start or date.min, as_of, historical=True)
            if history:
                click.echo(f"  - [{history['type']}] {history['message']}", err=True)
        click.echo(f"Error: no usable order rows in {orders_path}; no review was written.", err=True)
        sys.exit(1)

    for warning in orders.attrs.get("load_warnings") or []:
        if warning.get("type") in {"currency_filtered", "shopify_complete_days"}:
            click.echo(warning["message"], err=True)

    click.echo("Building review...", err=True)
    try:
        review_data = build_review_data(
            orders,
            period=period,
            ref_date=as_of,
            data_start=data_start,
            data_end=data_end,
            reference_date=reference_date,
        )
    except DataRangeError as exc:  # a declared range or --as-of that contradicts the file
        if as_of:
            history = shopify_historical_status_warning(orders.attrs, data_start or date.min, as_of, historical=True)
            if history:
                click.echo(f"  - [{history['type']}] {history['message']}", err=True)
        click.echo(f"Error: {exc}", err=True)
        sys.exit(1)

    # Display coverage
    cov = review_data["data_coverage"]
    covered = [p for p, v in cov.items() if v]
    click.echo(f"  Data coverage: {', '.join(covered) if covered else 'insufficient data'}", err=True)

    click.echo(f"\nGenerating {review_json_filename(period)} to {output} ...", err=True)
    path = generate_review_json(review_data, output_dir=output, period=period)
    click.echo(f"Done. Output: {path}", err=True)


# ---------------------------------------------------------------------------
# query command (focused question: one range, a few metrics, one breakdown)
# ---------------------------------------------------------------------------


def _query_help() -> str:
    metric_lines = "\n".join(f"  {name:<28}{definition}" for name, (_, _, definition) in METRICS.items())
    return f"""Answer one focused question from order data. Prints one JSON document to stdout.

\b
Examples:
  ecom query orders.csv --period last-month
  ecom query orders.csv --period 90d --by product --top 10
  ecom query orders.csv --period 2026-Q3 --by customer_type
  ecom query orders.csv --start 2026-01-01 --end 2026-03-31 --compare yoy --by month
  ecom query orders.csv --period 30d --by product --sort delta   (what moved most vs the prior 30 days)

\b
Periods (--period):
  last-month, last-quarter, last-year   most recent COMPLETE calendar month / quarter / year in the data
  this-month, this-quarter, this-year   period to date
  YYYY-MM, YYYY-Qn, YYYY                a calendar month, quarter or year (2026-03, 2026-Q1, 2026)
  <N>d                                  trailing N days (7d, 30d, 90d, 365d, ...)
  all                                   the whole file (default)
Relative periods use the end of a file or the last complete day before the Shopify sync in the store's time zone.
--as-of overrides that date. With --store it is capped at the last complete day.
--as-of ignores every order after that date, for every period, comparison and breakdown.
The data is taken to cover its first to its last order date; --data-start / --data-end declare a wider
range when the export covers days without orders (those days then count as zero sales).
The output's "range" block states the dates that were resolved and how many of them are in the data.

\b
Comparison (--compare):
  prior   the preceding period: the previous calendar month/quarter/year for calendar periods (which
          may be shorter or longer: see comparison.per_day_change); the same number of days from the
          start of the previous period for to-date periods (unavailable when that period is shorter)
  yoy     one year earlier (the same calendar period, or the same number of days)
  none    no comparison
A change is reported only when the comparison window is inside the data: windows under 100 days need
every day, longer ones may miss one day per hundred ("comparison.available": true). Otherwise the
change values are null and "reason" says why. New and returning customer changes also need at least one
window of history before the comparison starts.

\b
Refunds and cancellations with their own order id (adjustments) are part of revenue, but are not
orders, customers or units; the "adjustments" metric shows their total.

\b
Breakdowns (--by):
  day, week, month          one row per bucket (empty buckets included, partial ones flagged)
  product, category         top rows by revenue (--top), with the cut-off remainder reported
  customer_type             new vs returning customers
  <column>                  any other column in the file (channel, city, ...)

\b
Metrics (--metrics, comma-separated; "all" for everything).
Default: {",".join(DEFAULT_METRICS)}
{metric_lines}

Rates are computed from summed numerators and denominators over the whole range.
Every metric returned is defined in the output's "definitions" block.
"""


@cli.command(help=_query_help())
@click.argument("orders_path", required=False)
@click.option("--store", help="Read the local Shopify cache for this store instead of a file.")
@click.option("--period", default=None, help=f"Period to analyse: {PERIOD_FORMS}. [default: all]")
@click.option("--start", default=None, help="Range start, YYYY-MM-DD inclusive (overrides --period).")
@click.option("--end", default=None, help="Range end, YYYY-MM-DD inclusive (overrides --period).")
@click.option("--metrics", default=None, help="Comma-separated metrics (see list above), or 'all'.")
@click.option("--by", "by", default=None, help=f"Breakdown: {' | '.join(NAMED_DIMS)} | <column>.")
@click.option("--top", default=10, type=int, show_default=True, help="Rows kept for non-time breakdowns (0 = all).")
@click.option(
    "--sort",
    default="revenue",
    show_default=True,
    help="Order of non-time breakdown rows: revenue | delta (largest revenue change vs the comparison period).",
)
@click.option("--compare", default="prior", show_default=True, help=f"Comparison: {' | '.join(COMPARE_MODES)}.")
@click.option("--as-of", "as_of", default=None, help=_AS_OF_HELP)
@click.option("--data-start", "data_start", default=None, help=_DATA_START_HELP)
@click.option("--data-end", "data_end", default=None, help=_DATA_END_HELP)
@click.option("--date-format", "date_format", default=None, help=_DATE_FORMAT_HELP)
@click.option("--timezone", default=None, help=_TIMEZONE_HELP)
@click.option("--format", "fmt", default="auto", help="CSV format (shopify|generic|auto)")
@click.option("--nrows", default=None, type=int, help="Limit rows to read (for large files)")
@click.option("--currency", default=None, help=_CURRENCY_HELP)
@click.option("--only-currency", default=None, help=_ONLY_CURRENCY_HELP)
@click.option("--revenue-definition", "revenue_definition", default=None, help=_REVENUE_DEFINITION_HELP)
@click.option("--pretty", is_flag=True, help="Indent the JSON output.")
def query(
    orders_path,
    store,
    period,
    start,
    end,
    metrics,
    by,
    top,
    sort,
    compare,
    as_of,
    data_start,
    data_end,
    date_format,
    timezone,
    fmt,
    nrows,
    currency,
    only_currency,
    revenue_definition,
    pretty,
):
    from claude_ecom.query import error_payload, parse_metrics, run_query

    def emit(payload: dict) -> None:
        if pretty:
            click.echo(json.dumps(payload, ensure_ascii=False, indent=2, allow_nan=False))
        else:
            click.echo(json.dumps(payload, ensure_ascii=False, separators=(",", ":"), allow_nan=False))

    try:
        orders_path = _orders_input(orders_path, store)
        parse_metrics(metrics)  # fail on a bad metric name before reading the file
        currency = _check_currency(currency)  # a bad code is a JSON error like any other input
        only_currency = _check_currency(only_currency, "--only-currency")
        orders = load_orders(
            orders_path,
            fmt=fmt,
            nrows=nrows,
            currency=currency,
            only_currency=only_currency,
            revenue_definition=revenue_definition,
            date_format=date_format,
            timezone=timezone,
        )
        reference_date = None
        if store:
            orders, data_end, as_of, reference_date = _cache_analysis(orders, data_end, as_of, nrows)
        result = run_query(
            orders,
            period=period,
            start=start,
            end=end,
            metrics=metrics,
            by=by,
            top=top,
            compare=compare,
            as_of=as_of,
            sort=sort,
            data_start=data_start,
            data_end=data_end,
            reference_date=reference_date,
        )
    except Exception as exc:  # every failure becomes one JSON error document on stdout
        payload = exc.payload() if isinstance(exc, ShopifyError) else error_payload(exc)
        emit(payload)
        click.echo(f"ecom query: {payload['error']['message']}", err=True)
        sys.exit(2)

    emit(result)


class _CustomerCommand(click.Command):
    def parse_args(self, ctx, args):
        try:
            return super().parse_args(ctx, args)
        except click.UsageError as exc:
            self.fail(exc)

    @staticmethod
    def fail(exc):
        from claude_ecom.query import error_payload

        payload = exc.payload() if isinstance(exc, ShopifyError) else error_payload(exc)
        click.echo(json.dumps(payload, ensure_ascii=False, allow_nan=False))
        raise click.exceptions.Exit(2) from None


class _CustomerGroup(click.Group):
    def resolve_command(self, ctx, args):
        try:
            return super().resolve_command(ctx, args)
        except click.UsageError as exc:
            _CustomerCommand.fail(exc)


@cli.group(cls=_CustomerGroup)
def customers():
    """Analyze customer cohorts, observed value, retention, tiers and lapse."""


def _customer_command(analysis, help_text, options=()):
    def command(
        orders_path,
        store,
        output=None,
        pretty=False,
        complete_history=False,
        fmt="auto",
        nrows=None,
        currency=None,
        only_currency=None,
        revenue_definition=None,
        date_format=None,
        timezone=None,
        **analysis_options,
    ):
        from claude_ecom.customer_report import customer_report, write_lapsed
        from claude_ecom.loader import MixedCurrencyError

        try:
            path = _orders_input(orders_path, store)
            if output and Path(path).resolve() == output.resolve():
                raise QueryError("--output must differ from the order input file.")
            if nrows and complete_history:
                raise QueryError("--complete-history requires the full input. Omit --nrows.")
            orders = load_orders(
                path,
                fmt=fmt,
                nrows=nrows,
                currency=_check_currency(currency),
                only_currency=_check_currency(only_currency, "--only-currency"),
                revenue_definition=revenue_definition,
                date_format=date_format,
                timezone=timezone,
            )
            history_source = "declared" if complete_history else None
            if store:
                orders, data_end, as_of, reference = _cache_analysis(
                    orders, analysis_options["data_end"], analysis_options["as_of"], nrows
                )
                analysis_options.update(data_end=data_end, as_of=as_of, reference_date=reference)
                if orders.attrs.get("read_all_orders") is True and not nrows:
                    complete_history, history_source = True, "shopify_cache"
                elif complete_history:
                    raise QueryError("The Shopify cache metadata does not confirm full order history.")
            if only_currency and any(
                warning.get("excluded_rows")
                for warning in orders.attrs.get("load_warnings", [])
                if warning["type"] == "currency_filtered"
            ):
                complete_history, history_source = False, None
            result, tables = customer_report(
                orders, analysis, complete_history=complete_history, history_source=history_source, **analysis_options
            )
            if output:
                result["output"] = write_lapsed(tables, output, result["data"]["currency"])
        except MixedCurrencyError as exc:
            _CustomerCommand.fail(
                QueryError(
                    str(exc),
                    kind="mixed_currency",
                    currencies=[
                        {key: value for key, value in row.items() if key in {"currency", "rows", "orders", "amount"}}
                        for row in exc.currencies
                    ],
                )
            )
        except (ShopifyError, QueryError, DataRangeError, FileNotFoundError) as exc:
            _CustomerCommand.fail(exc)
        except (ValueError, ImportError, OSError, OverflowError) as exc:
            # Loader and CSV writer exceptions can include raw source values.
            reason = (
                str(exc)
                if isinstance(exc, ImportError)
                else (
                    "Could not read the order data or write the requested CSV. "
                    "Check the file, column mapping and paths."
                )
            )
            _CustomerCommand.fail(QueryError(reason, kind="load_failed"))

        click.echo(
            json.dumps(
                result,
                ensure_ascii=False,
                indent=2 if pretty else None,
                separators=None if pretty else (",", ":"),
                allow_nan=False,
            )
        )

    shared = (
        click.argument("orders_path", required=False),
        click.option("--store", help="Read the local Shopify cache."),
        click.option(
            "--complete-history", is_flag=True, help="Declare that the file holds all purchases since launch."
        ),
        click.option("--min-customers", type=click.IntRange(min=1), default=30, show_default=True),
        click.option("--as-of", callback=_date_callback, help=_AS_OF_HELP),
        click.option("--data-start", callback=_date_callback, help=_DATA_START_HELP),
        click.option("--data-end", callback=_date_callback, help=_DATA_END_HELP),
        click.option("--date-format", help=_DATE_FORMAT_HELP),
        click.option("--timezone", help=_TIMEZONE_HELP),
        click.option("--format", "fmt", default="auto", type=click.Choice(["auto", "shopify", "generic"])),
        click.option("--nrows", type=click.IntRange(min=1), help="Read a sample. Cohorts will be flagged."),
        click.option("--currency", help=_CURRENCY_HELP),
        click.option("--only-currency", help=_ONLY_CURRENCY_HELP),
        click.option("--revenue-definition", help=_REVENUE_DEFINITION_HELP),
        click.option("--pretty", is_flag=True, help="Indent the JSON output."),
    )
    for decorator in reversed(shared + options):
        command = decorator(command)
    customers.command(name=analysis, cls=_CustomerCommand, help=help_text)(command)


_customer_window_options = (
    click.option("--period", help=f"Period to analyse: {PERIOD_FORMS}. [default: 365d]"),
    click.option("--start", callback=_date_callback, help="Inclusive range start."),
    click.option("--end", callback=_date_callback, help="Inclusive range end."),
    click.option("--compare", type=click.Choice(COMPARE_MODES), default="prior", show_default=True),
)
_customer_cohort_options = (
    click.option("--by", type=click.Choice(["month", "quarter", "year"]), default="quarter", show_default=True),
    click.option("--by-first", type=click.Choice(["discount_used", "sku"]), help="Segment by the first purchase."),
    click.option("--cohorts", type=click.IntRange(1, 120), help="Maximum number of recent acquisition periods."),
    click.option("--since", callback=_date_callback, help="Only include buyers acquired on or after this day."),
    click.option("--horizons", help="Comma-separated follow-up lengths in days."),
)
_customer_command(
    "overview", "Summarize customer activity, concentration and repeat behavior.", _customer_window_options
)
_customer_command(
    "cohorts",
    "Measure purchasing activity or later-day return rates by acquisition cohort.",
    _customer_cohort_options
    + (
        click.option("--measure", type=click.Choice(["active", "returned"]), default="active", show_default=True),
        click.option("--offsets", type=click.IntRange(0, 120), default=8, show_default=True),
    ),
)
_customer_command("ltv", "Measure observed revenue per acquired customer at fixed ages.", _customer_cohort_options)
_customer_command("tiers", "Measure spend tiers, concentration and movement between tiers.", _customer_window_options)
_customer_command(
    "retention", "Count kept, new, returned and lost buyers across two windows.", _customer_window_options
)
_customer_command(
    "second-order",
    "Measure the time to a later-day purchase with equal follow-up.",
    (
        click.option("--horizon", type=click.IntRange(1, 3650), default=365, show_default=True),
        click.option("--acquired", type=click.IntRange(1, 3650), default=365, show_default=True),
    ),
)
_customer_command(
    "lapsed",
    "Export former or overdue high-spend buyers to a local CSV.",
    _customer_window_options
    + (
        click.option("--kind", type=click.Choice(["former", "overdue", "both"]), default="both", show_default=True),
        click.option("--output", required=True, type=click.Path(dir_okay=False, path_type=Path)),
    ),
)


# ---------------------------------------------------------------------------
# validate command
# ---------------------------------------------------------------------------


def _echo_generic_mapping(df: pd.DataFrame) -> None:
    """Column mapping for a generic file, as the loader resolves it (exact aliases, then fuzzy)."""
    df1, tier1_map = _auto_map_columns(df.copy())
    if tier1_map:
        click.echo("Tier 1 (exact alias match):")
        for orig, canonical in tier1_map.items():
            click.echo(f"  {orig} -> {canonical}")
    else:
        click.echo("Tier 1: no exact alias matches")

    missing_after_t1 = GENERIC_ORDER_REQUIRED - set(df1.columns)
    if missing_after_t1:
        df2, tier2_map = _fuzzy_map_columns(df1.copy(), already_mapped=tier1_map)
        if tier2_map:
            click.echo("\nTier 2 (fuzzy token + type inference):")
            for orig, canonical in tier2_map.items():
                click.echo(f"  {orig} -> {canonical}")
        else:
            click.echo("\nTier 2: no fuzzy matches found")
        still_missing = GENERIC_ORDER_REQUIRED - set(df2.columns)
    else:
        still_missing = set()

    click.echo(f"\nRequired columns: {', '.join(sorted(GENERIC_ORDER_REQUIRED))}")
    if still_missing:
        click.echo(f"Still missing: {', '.join(sorted(still_missing))}")
    else:
        click.echo("All required columns resolved.")


def _echo_shopify_mapping(columns) -> None:
    """Column mapping for a Shopify order export (fixed header names, matched case-insensitively)."""
    lower_to_actual = {str(c).strip().lower(): c for c in columns}
    click.echo("Shopify order export (columns mapped by header name):")
    mapped: set[str] = set()
    for source, canonical in SHOPIFY_ORDER_COLUMNS.items():
        actual = lower_to_actual.get(source.lower())
        if actual is not None and canonical not in mapped:
            mapped.add(canonical)
            click.echo(f"  {actual} -> {canonical}")
    click.echo("  amount: derived by the loader from Subtotal and the line items (see Revenue definition below)")
    missing = [c for c in ("order_id", "order_date", "customer_id") if c not in mapped]
    if missing:
        click.echo(f"Still missing: {', '.join(missing)}")


def _echo_load_summary(orders: pd.DataFrame) -> None:
    """What ``load_orders`` made of the file: the facts review and query will report."""
    attrs = dict(orders.attrs or {})
    n_rows = len(orders)
    adjustment = adjustment_mask(orders)
    n_orders = int(orders.loc[~adjustment, "order_id"].nunique())
    n_adjustments = int(orders.loc[adjustment, "order_id"].nunique())
    orders_text = f"{n_orders:,} orders"
    if n_adjustments:
        label = "orders with post-order sales" if "row_type" in orders else "refund or cancellation documents"
        orders_text += f", {n_adjustments:,} {label}"

    dates = orders["order_date"].dropna()
    if len(dates):
        first, last = dates.min().date(), dates.max().date()
        date_range = f"{first.isoformat()} to {last.isoformat()} ({(last - first).days + 1} days)"
    else:
        date_range = "no dated orders"

    grain = attrs.get("grain") or ("line_item" if orders["order_id"].duplicated().any() else "order")
    grain_text = {
        "line_item": "line_item (several rows per order; orders are counted by distinct order id)",
        "order": "order (one row per order)",
    }.get(grain, grain)

    currency = attrs.get("currency")
    if currency == "mixed":
        currency_text = "mixed (the file holds several currencies; see warnings)"
    elif currency:
        currency_text = currency
    else:
        currency_text = "not stated in the file (declare it with --currency on review and query)"

    definition = attrs.get("revenue_definition") or "Amount column used as supplied; not verified"

    click.echo("\nLoaded (as ecom review and ecom query will read it):")
    rows = [
        ("Source format", attrs.get("source_format") or "unknown"),
        ("Grain", grain_text),
        ("Rows", f"{n_rows:,} ({orders_text})"),
        ("Date range", date_range),
        ("Currency", currency_text),
        ("Revenue definition", definition),
    ]
    if attrs.get("timezone"):
        rows.append(("Time zone", attrs["timezone"]))
    if attrs.get("amount_source"):
        rows.append(("Amount source", attrs["amount_source"]))
    for label, value in rows:
        click.echo(f"  {label + ':':<21}{value}")

    warnings = attrs.get("load_warnings") or []
    if warnings:
        click.echo(f"\nLoad warnings ({len(warnings)}):")
        for w in warnings:
            if isinstance(w, dict):
                click.echo(f"  - [{w.get('type', 'warning')}] {w.get('message', '')}")
            else:
                click.echo(f"  - {w}")
    else:
        click.echo("\nLoad warnings: none")


@cli.command()
@click.argument("orders_path")
@click.option("--format", "fmt", default="auto", help="CSV format (shopify|generic|auto)")
@click.option("--date-format", "date_format", default=None, help=_DATE_FORMAT_HELP)
@click.option("--timezone", default=None, help=_TIMEZONE_HELP)
def validate(orders_path, fmt, date_format, timezone):
    """Check how an order file will be read: column mapping, then what the loader made of it.

    Prints the column mapping, then loads the file exactly as `ecom review` and
    `ecom query` do and reports its format, grain, rows, date range, currency,
    revenue definition and every load warning. Lists rows, orders and amounts
    by currency for mixed files. Exits with status 1 when the
    file cannot be loaded or no usable rows remain.
    """
    try:
        sample = _read_table(orders_path, nrows=100)
    except Exception as exc:
        _load_fail(orders_path, exc)

    click.echo(f"Columns found: {list(sample.columns)}\n")
    detected = _format_from_columns(sample.columns) if fmt == "auto" else fmt
    if sample.attrs.get("source_format") == "shopify_api":
        click.echo("The file supplies normalized sale columns and schema metadata.")
    elif detected == "shopify":
        _echo_shopify_mapping(sample.columns)
    else:
        _echo_generic_mapping(sample)

    try:
        orders = load_orders(orders_path, fmt=fmt, date_format=date_format, timezone=timezone)
    except Exception as exc:
        _load_fail(orders_path, exc)

    _echo_load_summary(orders)
    if orders.empty:
        click.echo(f"Error: no usable order rows in {orders_path} (see load warnings above).", err=True)
        sys.exit(1)


if __name__ == "__main__":
    cli()
