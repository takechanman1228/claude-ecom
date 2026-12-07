"""Manage the local Shopify cache and compare it to Shopify's sales report."""

from __future__ import annotations

import calendar
import http.client
import json
import os
import re
import shutil
import tempfile
import time
from contextlib import contextmanager
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation
from pathlib import Path
from subprocess import TimeoutExpired
from urllib.error import HTTPError
from urllib.parse import urlsplit
from urllib.request import Request, urlopen
from zoneinfo import ZoneInfo

from claude_ecom.loader import currency_decimals
from claude_ecom.shopify import API_VERSION, META_KEY, ConvertError, _utc, convert
from claude_ecom.shopify_cli import QUERIES, SCOPES, ShopifyError, authorize, call, check_versions, execute

ACTIVE = {"CREATED", "RUNNING", "CANCELING"}
OPERATION_ID = re.compile(r"gid://shopify/BulkOperation/\d+")


def store_domain(value: str) -> str:
    handle = value.strip().lower().removesuffix(".myshopify.com")
    if not re.fullmatch(r"[a-z0-9](?:[a-z0-9-]*[a-z0-9])?", handle) or len(handle) > 63:
        raise ShopifyError("invalid_store", "Use a store handle or its myshopify.com domain.")
    return handle + ".myshopify.com"


def _root() -> Path:
    home = os.environ.get("CLAUDE_ECOM_HOME") or "~/.local/share/claude-ecom"
    return (Path(home).expanduser() / "shopify").absolute()


def _private_dir(path):
    path.mkdir(mode=0o700, parents=True, exist_ok=True)
    path.chmod(0o700)


@contextmanager
def _locked(store):
    try:
        import fcntl
    except ImportError:
        raise ShopifyError("unsupported_platform", "Run Shopify cache commands in a macOS or Linux shell.") from None

    root = _root()
    locks = root / "locks"
    _private_dir(root)
    _private_dir(locks)
    # Keep the lock outside the cache directory so forget cannot unlink an active lock.
    fd = os.open(locks / store, os.O_CREAT | os.O_RDWR, 0o600)
    with os.fdopen(fd, "w") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise ShopifyError("cache_busy", "Wait for the other Shopify cache command and retry.") from None
        yield root / store


def _manifest(folder):
    try:
        return json.loads((folder / "manifest.json").read_text())
    except FileNotFoundError:
        return {}


def _save_manifest(folder, state):
    _private_dir(folder)
    with tempfile.NamedTemporaryFile(mode="w", dir=folder, prefix="manifest-", delete=False) as handle:
        path = Path(handle.name)
        try:
            json.dump(state, handle)
            handle.flush()
            os.replace(path, folder / "manifest.json")
        finally:
            path.unlink(missing_ok=True)


def _bad_response():
    return ShopifyError("invalid_response", "Shopify returned an unexpected response; upgrade Shopify CLI and retry.")


def _count(value):
    if re.fullmatch(r"[0-9]+", str(value)):
        return int(value)
    return None


def _context(store, timeout=30):
    context = execute(store, query_file=QUERIES / "shop_context.graphql", timeout=timeout)
    try:
        shop = context["shop"]
        ZoneInfo(shop["ianaTimezone"])
        if not re.fullmatch(r"[A-Z]{3}", shop["currencyCode"]):
            raise ValueError
        scopes = sorted({scope["handle"] for scope in context["currentAppInstallation"]["accessScopes"]})
    except (KeyError, TypeError, ValueError):
        raise _bad_response() from None
    missing = sorted(set(SCOPES) - set(scopes) - {"read_all_orders"})
    if missing:
        raise ShopifyError("missing_scope", f"Run connect to grant {', '.join(missing)}.", scopes=missing)
    count = context.get("ordersCount") or {}
    order_count = _count(count.get("count")) if count.get("precision") == "EXACT" else None
    return context, {
        "store": store,
        "name": shop.get("name"),
        "timezone": shop["ianaTimezone"],
        "currency": shop["currencyCode"],
        "scopes": scopes,
        "orders": order_count,
        **({"orders_reason": "Shopify did not report an exact order count."} if order_count is None else {}),
        "history_limited": "read_all_orders" not in scopes,
    }


def connect(store, notify):
    store = store_domain(store)
    check_versions()

    notify(
        "Shopify is opening your browser. Approve access in a profile signed in to this store. "
        "If the page opens in another profile, copy its address into the right one within about five minutes."
    )
    with _locked(store) as folder:
        try:
            authorize(store, SCOPES, notify)
        except ShopifyError as exc:
            if not exc.error.get("history_only"):
                raise
            notify("Shopify refused access to older orders. Opening your browser to approve the remaining access.")
            authorize(store, (scope for scope in SCOPES if scope != "read_all_orders"), notify)
        _, info = _context(store)
        state = _manifest(folder)
        state["connection"] = info
        _save_manifest(folder, state)
    return {"status": "connected", **info}


def _metadata(path):
    try:
        import pyarrow.parquet as pq

        schema = pq.read_schema(path)
        return json.loads(schema.metadata[META_KEY])
    except FileNotFoundError:
        return {}
    except ImportError:
        raise ShopifyError("missing_parquet", "Install claude-ecom[parquet] to read the Shopify cache.") from None
    except (OSError, KeyError, TypeError, ValueError):
        raise ShopifyError("cache_unreadable", "Forget this store's unreadable cache and sync it again.") from None


def cached_path(store):
    path = _root() / store_domain(store) / "orders.parquet"
    if not path.is_file():
        raise ShopifyError("no_cache", "Run ecom shopify sync for this store to build its cache.")
    return path


def _cache_summary(path, metadata):
    if not metadata:
        return {"orders_path": None, "synced_at": None, "reason": "No completed sync is cached."}
    return {
        "orders_path": str(path),
        "synced_at": metadata["synced_through"],
        "history_floor": metadata["history_floor"],
        **(
            {"history_floor_reason": "Shopify granted access to all order history."}
            if metadata["read_all_orders"]
            else {}
        ),
        "history_limited": not metadata["read_all_orders"],
        "warnings": metadata["load_warnings"],
    }


def status():
    sessions = {}
    auth_error = None
    try:
        result = call("auth", "list")
        for session in result["sessions"]:
            store = store_domain(session.get("store") or session["subdomain"])
            sessions[store] = {
                key: session[key]
                for key in ("connected", "scopes", "acquiredAt", "expiresAt", "refreshTokenExpiresAt")
                if key in session
            }
    except ShopifyError as exc:
        auth_error = exc.error
    except TimeoutExpired:
        auth_error = ShopifyError("offline", "Check your connection and retry Shopify status.").error
    except (KeyError, TypeError, AttributeError):
        auth_error = _bad_response().error
    folders = {p.name: p for p in _root().glob("*.myshopify.com") if p.is_dir()}
    stores = []
    for store in sorted(folders.keys() | sessions.keys()):
        folder = folders.get(store, _root() / store)
        path = folder / "orders.parquet"
        try:
            metadata = _metadata(path) if path.is_file() else {}
            state = _manifest(folder)
            summary = _cache_summary(path, metadata)
        except ShopifyError as exc:
            metadata, state, summary = {}, {}, {"cache_error": exc.error}
        except (OSError, ValueError):
            metadata, state, summary = {}, {}, {"cache_error": _cache_error().error}
        connection = state.get("connection", {})
        pending = state.get("pending") or {}
        stores.append(
            {
                "store": store,
                **summary,
                **({"history_limited": connection["history_limited"]} if connection and not metadata else {}),
                "sync_pending": bool(pending and pending["id"] != metadata.get("bulk_operation_id")),
                "auth": sessions.get(store),
                **(
                    {
                        "auth_reason": "Shopify CLI authorization could not be checked."
                        if auth_error
                        else "Shopify CLI did not list a session for this store."
                    }
                    if store not in sessions
                    else {}
                ),
            }
        )
    return {"status": "ok", "stores": stores, **({"auth_error": auth_error} if auth_error else {})}


def _cache_error():
    return ShopifyError("cache_error", "Check that the Shopify cache directory is writable and try again.")


def _full_sync(old, info, force):
    if force or old.get("refresh_for_deleted_orders") or "last_full_sync" not in old:
        return True
    if (
        old["api_version"] != API_VERSION
        or old["timezone"] != info["timezone"]
        or old["read_all_orders"] == info["history_limited"]
    ):
        return True
    # With limited access a full refresh would discard older rows accumulated by incremental syncs.
    if info["history_limited"]:
        return False
    return datetime.now(timezone.utc) - _utc(old["last_full_sync"]) >= timedelta(days=30) or (
        info["orders"] is not None and info["orders"] < old["last_full_order_count"]
    )


def _remaining(deadline):
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        raise TimeoutExpired("Shopify sync", 0)
    return remaining


def _start(store, folder, state, old, full, deadline):
    context, info = _context(store, timeout=min(30, _remaining(deadline)))
    history_gap = (
        info["history_limited"]
        and bool(old)
        and datetime.now(timezone.utc) - _utc(old["synced_through"]) >= timedelta(days=59)
    )
    full = _full_sync(old, info, full or history_gap)
    path = QUERIES / "orders_bulk_full.graphql"
    with tempfile.TemporaryDirectory(dir=folder, prefix="query-") as work:
        if not full:
            since = _utc(old["synced_through"]) - timedelta(minutes=5)
            query = (QUERIES / "orders_bulk.graphql").read_text()
            path = Path(work) / "orders.graphql"
            path.touch(mode=0o600)
            path.write_text(query.replace("UPDATED_SINCE", since.strftime("%Y-%m-%dT%H:%M:%SZ")))
        result = call(
            "bulk",
            "execute",
            "--store",
            store,
            "--query-file",
            str(path),
            "--version",
            API_VERSION,
            default="bulk_failed",
            timeout=min(30, _remaining(deadline)),
        )
    operation = result.get("operation") or {}
    gid = operation.get("gid", "")
    if not isinstance(gid, str) or not OPERATION_ID.fullmatch(gid):
        raise _bad_response()
    pending = {
        "id": gid,
        "full": full,
        "context": context,
        "objects": _count(operation.get("objectCount")),
        "history_gap": history_gap,
    }
    state.update(connection=info, pending=pending)
    _save_manifest(folder, state)
    return pending


def _poll(store, pending, deadline):
    while True:
        result = call(
            "bulk",
            "status",
            "--store",
            store,
            "--id",
            pending["id"],
            default="bulk_failed",
            timeout=min(30, _remaining(deadline)),
        )
        operation = result.get("operation")
        if operation is None or operation.get("gid") != pending["id"]:
            return None
        pending["objects"] = _count(operation.get("objectCount"))
        if operation.get("status") not in ACTIVE:
            return operation
        time.sleep(min(2, _remaining(deadline)))


class _UnusableExport(ShopifyError):
    def __init__(self, message):
        super().__init__("download_incomplete", message)


def _download(operation, raw, deadline):
    count = _count(operation.get("objectCount"))
    url = operation.get("url")
    # Shopify provides no URL for a completed operation with no objects.
    if count == 0 and url is None:
        raw.unlink(missing_ok=True)
        raw.touch(mode=0o600)
        return
    if count is None or not isinstance(url, str):
        raise _UnusableExport("Shopify omitted the export URL or object count; run sync again.")
    try:
        source = urlsplit(url)
        if source.scheme != "https" and not (source.scheme == "http" and source.hostname in {"127.0.0.1", "::1"}):
            raise ValueError
        raw.touch(mode=0o600, exist_ok=True)
        offset = raw.stat().st_size
        while True:
            request = Request(url, headers={"Range": f"bytes={offset}-"} if offset else {})
            try:
                response = urlopen(request, timeout=min(15, _remaining(deadline)))
            except HTTPError as exc:
                exc.close()
                if offset and exc.code == 416:
                    if exc.headers.get("Content-Range") == f"bytes */{offset}":
                        return  # The complete file still has to pass the converter's object count check.
                    offset = 0
                    continue
                raise
            with response:
                length = response.headers.get("Content-Length")
                expected = int(length) if length is not None else None
                if offset and response.status == 206:
                    match = re.fullmatch(r"bytes (\d+)-(\d+)/(\d+)", response.headers.get("Content-Range", ""))
                    if not match:
                        offset = 0
                        continue
                    start, end, total = map(int, match.groups())
                    if not (start == offset <= end == total - 1 and expected in (None, total - offset)):
                        offset = 0
                        continue
                    expected = total
                elif response.status == 200:
                    offset = 0  # Server ignored Range. Replace the old bytes with this full response.
                else:
                    raise ValueError
                with raw.open("ab" if offset else "wb") as output:
                    downloaded = offset
                    while length is None or downloaded < expected:
                        _remaining(deadline)
                        chunk = response.read1(1024 * 1024)
                        if not chunk:
                            break
                        output.write(chunk)
                        downloaded += len(chunk)
                    if expected is not None and downloaded != expected:
                        raise ValueError
                return
    except HTTPError as exc:
        if exc.code in {403, 404, 410}:
            raise _UnusableExport("The export URL has expired or is inaccessible; run sync again.") from None
        raise ShopifyError("download_incomplete", "Shopify could not serve the export; retry sync.") from None
    except TimeoutError:
        raise TimeoutExpired("Shopify sync", 0) from None
    except (OSError, ValueError, http.client.HTTPException):
        # The exception can include the signed URL. Report only a fixed message.
        _remaining(deadline)
        raise ShopifyError("download_incomplete", "Shopify's export download did not finish; retry sync.") from None


def sync(store, *, full, max_age, wait):
    store = store_domain(store)
    try:
        import pyarrow  # noqa: F401
    except ImportError:
        raise ShopifyError("missing_parquet", "Install claude-ecom[parquet] to build the Shopify cache.") from None
    deadline = time.monotonic() + wait
    with _locked(store) as folder:
        _private_dir(folder)
        path = folder / "orders.parquet"
        old = _metadata(path) if path.is_file() else {}
        state = _manifest(folder)
        pending = state.get("pending")
        if pending and pending["id"] == old.get("bulk_operation_id"):
            # Replacement succeeded before the previous process could update the manifest.
            pending = None
            state.pop("pending")
            _save_manifest(folder, state)
        work = folder / "download"
        marker = work / "operation-id"
        if work.exists() and (not pending or not marker.is_file() or marker.read_text() != pending["id"]):
            shutil.rmtree(work)
        if not pending:
            if (
                not full
                and old
                and not old.get("refresh_for_deleted_orders")
                and max_age
                and datetime.now(timezone.utc) - _utc(old["synced_through"]) < max_age
            ):
                return {"status": "fresh", "store": store, **_cache_summary(path, old)}
            # Zero wait is submit-only and still gives the CLI time to return the operation ID.
            try:
                pending = _start(store, folder, state, old, full, deadline if wait else deadline + 60)
            except TimeoutExpired:
                raise ShopifyError(
                    "offline", "Shopify did not respond while starting the export; retry sync."
                ) from None
        keep_download = False
        try:
            operation = _poll(store, pending, deadline)
            if not operation or operation.get("status") != "COMPLETED":
                state.pop("pending")
                _save_manifest(folder, state)
                raise ShopifyError("bulk_failed", "Shopify's export did not complete; run sync to start a new export.")
            if not isinstance(operation.get("createdAt"), str):
                raise _bad_response()
            _utc(operation["createdAt"])
            _private_dir(work)
            if not marker.is_file():
                marker.touch(mode=0o600)
                marker.write_text(pending["id"])
            raw = work / "orders.jsonl"
            _download(operation, raw, deadline)
            try:
                result = convert(
                    raw,
                    pending["context"],
                    path,
                    status=operation,
                    store=store,
                    merge=not pending["full"],
                    track_sync=True,
                    history_gap=pending.get("history_gap", False),
                )
            except (ConvertError, KeyError, TypeError, ValueError):
                raise _UnusableExport(
                    "The export could not be verified or converted; run sync --full to retry."
                ) from None
        except _UnusableExport:
            state.pop("pending")
            _save_manifest(folder, state)
            raise
        except TimeoutExpired:
            keep_download = True
            return {
                "status": "running",
                "store": store,
                "operation_id": pending["id"],
                "objects": pending["objects"],
                **({"objects_reason": "Shopify has not reported progress yet."} if pending["objects"] is None else {}),
                **_cache_summary(path, old),
            }
        finally:
            if not keep_download and work.exists():
                shutil.rmtree(work)
        state.pop("pending")
        _save_manifest(folder, state)
        return {
            "status": "synced",
            "store": store,
            "mode": "full" if pending["full"] else "incremental",
            "objects": pending["objects"],
            "rows": result["rows"],
            "currency": result["currency"],
            **_cache_summary(path, _metadata(path)),
        }


def forget(store):
    store = store_domain(store)
    with _locked(store) as folder:
        removed = folder.exists()
        if removed:
            shutil.rmtree(folder)
    return {"status": "forgotten", "store": store, "removed": removed}


def _month_dates(month, tz):
    today = datetime.now(tz).date()
    first_this_month = today.replace(day=1)
    if month is None:
        month = (first_this_month - timedelta(days=1)).isoformat()[:7]
    try:
        if not re.fullmatch(r"[0-9]{4}-[0-9]{2}", month):
            raise ValueError
        start = date.fromisoformat(month + "-01")
        end = start.replace(day=calendar.monthrange(start.year, start.month)[1])
    except ValueError:
        raise ShopifyError("invalid_month", "Choose a closed calendar month in YYYY-MM form.") from None
    if end >= first_this_month:
        raise ShopifyError("invalid_month", "Choose a calendar month that has ended in the store's time zone.")
    return month, start, end


def _report(store, start, end):
    ql = f"FROM sales SHOW net_sales, orders GROUP BY month SINCE {start} UNTIL {end} ORDER BY month"
    query = (
        'query { shop { currencyCode } shopifyqlQuery(query: """'
        + ql
        + '""") { tableData { columns { name dataType } rows } parseErrors } }'
    )
    payload = execute(store, query=query)
    currency = payload["shop"]["currencyCode"]
    if not re.fullmatch(r"[A-Z]{3}", currency):
        raise _bad_response()
    report = payload.get("shopifyqlQuery") or {}
    if report.get("parseErrors"):
        raise ShopifyError("report_failed", "Check the store's Shopify report access and retry check.")
    table = report.get("tableData") or {}
    rows = table.get("rows")
    if not rows or len(rows) != 1 or not isinstance(rows[0], dict):
        return None, None, currency
    row = rows[0]
    try:
        net = Decimal(str(row.get("net_sales")))
        if not net.is_finite():
            net = None
    except InvalidOperation:
        net = None
    return net, _count(row.get("orders")), currency


def check(store, month):
    store = store_domain(store)
    with _locked(store):
        path = cached_path(store)
        metadata = _metadata(path)
        tz = ZoneInfo(metadata["timezone"])
        month, start, end = _month_dates(month, tz)
        shop_net, shop_orders, shop_currency = _report(store, start, end)
        summary = _cache_summary(path, metadata)
        cached_net, cached_orders, reason = _month_cache(path, metadata, tz, start, end)
    if cached_net is not None and metadata["currency"] != shop_currency:
        cached_net, reason = None, "The cached currency differs from the report currency."
    difference_orders = cached_orders - shop_orders if cached_orders is not None and shop_orders is not None else None
    difference_net = cached_net - shop_net if cached_net is not None and shop_net is not None else None
    matched = difference_net == 0 and difference_orders == 0
    comparable = difference_net is not None and difference_orders is not None
    return {
        "status": ("match" if matched else "mismatch") if comparable else "unavailable",
        "store": store,
        "month": month,
        "currency": shop_currency,
        "synced_at": summary["synced_at"],
        "warnings": summary["warnings"],
        "shopify": {
            "net_sales": float(shop_net) if shop_net is not None else None,
            "orders": shop_orders,
            **(
                {"reason": "Shopify did not report one or both figures for this month."}
                if shop_net is None or shop_orders is None
                else {}
            ),
        },
        "cache": {
            "net_sales": float(cached_net) if cached_net is not None else None,
            "orders": cached_orders,
            **({"reason": reason} if reason else {}),
        },
        "difference": {
            "net_sales": float(difference_net) if difference_net is not None else None,
            "orders": difference_orders,
            **({"reason": "A source figure is unavailable for one or both differences."} if not comparable else {}),
        },
    }


def _month_cache(path, metadata, tz, start, end):
    import pyarrow.parquet as pq

    if _utc(metadata["synced_through"]).astimezone(tz).date() <= end:
        return None, None, "Sync after the requested month ends in the store's time zone."
    if not metadata["read_all_orders"]:
        return None, None, "Limited history can omit purchases or later changes to older orders."
    frame = pq.read_table(
        path,
        columns=["order_id", "row_type", "amount"],
        filters=[
            ("order_date", ">=", datetime.combine(start, datetime.min.time())),
            ("order_date", "<", datetime.combine(end + timedelta(days=1), datetime.min.time())),
        ],
    ).to_pandas()
    orders = int(frame.loc[frame["row_type"].eq("purchase"), "order_id"].nunique())
    if metadata["currency"] == "mixed":
        return None, orders, "The cache contains multiple shop currencies."
    cents = Decimal(1).scaleb(-currency_decimals(metadata["currency"]))
    net = sum((Decimal(str(amount)) for amount in frame["amount"]), Decimal(0)).quantize(cents)
    return net, orders, None
