"""Convert an exported Shopify sales ledger to the engine's Parquet format."""

from __future__ import annotations

import json
import math
import os
import re
import tempfile
from collections import Counter
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation
from pathlib import Path
from zoneinfo import ZoneInfo

SCHEMA_VERSION = 1
API_VERSION = "2026-10"
META_KEY = b"claude_ecom"
NET_SALES_LINES = {"PRODUCT", "ADJUSTMENT"}
EXCLUDED_LINES = {"GIFT_CARD", "TIP", "SHIPPING", "DUTY", "FEE", "ADDITIONAL_FEE"}
ROW_GROUP_SIZE = 32_768
CANCELLATION_TREATMENT = (
    "The ledger counts cancelled orders on their order dates and reversals on the dates Shopify records them "
    "(the cancellation date when recorded then). The Shopify order CSV route leaves cancelled orders out."
)


class ConvertError(ValueError):
    """The export or its context is invalid."""


class IncompleteExport(ConvertError):
    """The export is missing objects or Sale parents."""


@dataclass(slots=True)
class Order:
    name: str
    processed: datetime
    cancelled: bool
    test: bool
    source: str | None
    customer: str | None
    financial_status: str | None
    created_at: str | None
    has_purchase: bool = False
    cancelled_net: Counter | None = None


def _utc(value: str) -> datetime:
    ts = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if ts.tzinfo is None:
        raise ConvertError("Shopify timestamps must include an offset.")
    return ts.astimezone(timezone.utc)


def _local(value: str, tz: ZoneInfo) -> datetime:
    return _utc(value).astimezone(tz).replace(tzinfo=None)


def _money(node: dict, key: str) -> tuple[Decimal, str]:
    money = node[key]["shopMoney"]
    amount = Decimal(money["amount"])
    currency = money["currencyCode"]
    if not amount.is_finite() or not isinstance(currency, str) or not currency:
        raise ConvertError(f"{key} must have a finite amount and a currency code.")
    return amount, currency


def _objects(handle):
    for number, line in enumerate(handle, 1):
        if line.strip():
            try:
                obj = json.loads(line)
                if not isinstance(obj, dict) or not isinstance(obj.get("id"), str) or not obj["id"]:
                    raise ValueError("Expected an object with an id.")
            except ValueError as exc:
                raise ConvertError(f"Invalid Shopify JSONL on line {number}. {exc}") from exc
            yield number, obj


def _index(handle, tz):
    orders = {}
    agreements = {}
    lines = unknown = 0
    for number, obj in _objects(handle):
        lines += 1
        key = obj["id"]
        parent = obj.get("__parentId")
        try:
            if parent is None and key.startswith("gid://shopify/Order/"):
                if key in orders:
                    raise ConvertError(f"Duplicate order on line {number}.")
                if not isinstance(obj["test"], bool):
                    raise ConvertError(f"Invalid test flag on line {number}.")
                orders[key] = Order(
                    obj["name"],
                    _local(obj["processedAt"], tz),
                    obj.get("cancelledAt") is not None,
                    obj["test"],
                    obj.get("sourceName"),
                    (obj.get("customer") or {}).get("id"),
                    obj.get("displayFinancialStatus"),
                    obj.get("createdAt"),
                )
            elif parent is not None and "reason" in obj:
                if key in agreements:
                    raise ConvertError(f"Duplicate agreement on line {number}.")
                agreements[key] = (parent, obj["reason"], _local(obj["happenedAt"], tz))
            elif "lineType" not in obj:
                unknown += 1
        except (KeyError, TypeError, AttributeError, ValueError) as exc:
            raise ConvertError(f"Invalid order or agreement on line {number}. {exc}") from exc

    for parent, reason, _ in agreements.values():
        if reason == "ORDER" and parent in orders:
            orders[parent].has_purchase = True
    return orders, agreements, lines, unknown


def _legacy_id(gid: str) -> str:
    return gid.rsplit("/", 1)[-1]


def _schema(pa):
    return pa.schema(
        [
            ("order_id", pa.string()),
            ("order_name", pa.string()),
            ("order_date", pa.timestamp("ms")),
            ("customer_id", pa.string()),
            ("amount", pa.float64()),
            ("quantity", pa.float64()),
            ("discount", pa.float64()),
            ("sku", pa.string()),
            ("product_name", pa.string()),
            ("vendor", pa.string()),
            ("currency", pa.string()),
            ("row_type", pa.string()),
            ("agreement_reason", pa.string()),
            ("action_type", pa.string()),
            ("line_type", pa.string()),
            ("source_name", pa.string()),
            ("cancelled", pa.bool_()),
            ("sale_id", pa.string()),
            ("financial_status", pa.string()),
        ]
    )


def _sale_rows(handle, orders, agreements, diagnostics, excluded):
    for number, obj in _objects(handle):
        if "lineType" not in obj:
            continue
        agreement = agreements.get(obj.get("__parentId"))
        order = orders.get(agreement[0]) if agreement else None
        if order is None:
            diagnostics["orphan_sales"] += 1
            continue
        order_gid, reason, happened = agreement
        if order.test:
            excluded["test_order_lines"] += 1
            continue
        line_type = obj["lineType"]
        if line_type not in NET_SALES_LINES:
            excluded[f"{line_type.lower()}_lines"] += 1
            if line_type not in EXCLUDED_LINES:
                diagnostics["unclassified_sales"] += 1
            continue
        try:
            total, currency = _money(obj, "totalAmount")
            tax, tax_currency = _money(obj, "totalTaxAmount")
            discount, discount_currency = _money(obj, "totalDiscountAmountBeforeTaxes")
            if tax_currency != currency or discount_currency != currency:
                raise ConvertError("The currencies of amount, tax and discount differ within one sale.")
            amount = total - tax
            net = float(amount)
            disc = float(discount)
            quantity = obj["quantity"]
            if quantity is not None and type(quantity) is not int:
                raise ConvertError("Expected an integer or null Sale quantity.")
            if not math.isfinite(net) or not math.isfinite(disc):
                raise ConvertError("The sale amount or discount is outside the supported range.")
            item = obj.get("lineItem") or {}
        except (KeyError, TypeError, ValueError, InvalidOperation, OverflowError) as exc:
            raise ConvertError(f"Invalid sale on line {number}. {exc}") from exc

        purchase = reason == "ORDER"
        if order.cancelled:
            if order.cancelled_net is None:
                order.cancelled_net = Counter()
            order.cancelled_net[currency] += amount
        yield {
            "order_id": _legacy_id(order_gid),
            "order_name": order.name,
            "order_date": order.processed if purchase else happened,
            "customer_id": order.customer,
            "amount": net,
            "quantity": quantity,
            "discount": disc,
            "sku": item.get("sku") or None,
            "product_name": item.get("name"),
            "vendor": item.get("vendor"),
            "currency": currency,
            "row_type": "purchase" if purchase else "post_order",
            "agreement_reason": reason,
            "action_type": obj["actionType"],
            "line_type": line_type,
            "source_name": order.source,
            "cancelled": order.cancelled,
            "sale_id": _legacy_id(obj["id"]),
            "financial_status": order.financial_status,
        }


def _operation(obj):
    """Find the first bulk operation in either bare or wrapped status output."""
    if isinstance(obj, dict):
        if "objectCount" in obj or str(obj.get("id", "")).startswith("gid://shopify/BulkOperation/"):
            return obj
        values = obj.values()
    elif isinstance(obj, list):
        values = obj
    else:
        return {}
    for child in values:
        found = _operation(child)
        if found:
            return found
    return {}


def _check_merge(pq, target, schema, metadata):
    previous = pq.ParquetFile(target)
    try:
        old = json.loads((previous.schema_arrow.metadata or {})[META_KEY])
        keys = ("schema_version", "source_format", "store", "api_version", "timezone", "read_all_orders")
        if not metadata["store"] or any(old[key] != metadata[key] for key in keys):
            raise ConvertError("Merge requires matching shop, time zone, API version, history access and schema.")
        prior_schema = schema.remove(schema.get_field_index("financial_status"))
        if not any(
            previous.schema_arrow.equals(candidate, check_metadata=False) for candidate in (schema, prior_schema)
        ):
            raise ConvertError("Merge requires the same sale columns and types.")
        if any(
            w["type"] in {"incomplete_download", "orphan_lines", "unclassified_sales", "unknown_lines"}
            for w in old["load_warnings"]
        ):
            raise ConvertError("Merge requires a complete base export.")
        if _utc(old["synced_through"]) > _utc(metadata["synced_through"]):
            raise ConvertError("The incremental export is older than the base export.")
    except (KeyError, TypeError, ValueError) as exc:
        previous.close()
        raise ConvertError(f"Cannot merge into the existing Parquet file. {exc}") from exc
    return previous, old


def convert(
    jsonl: Path,
    shop_context: dict,
    target: Path,
    *,
    status: dict | None = None,
    expected_objects: int | None = None,
    api_version: str = API_VERSION,
    store: str | None = None,
    merge: bool = False,
    allow_incomplete: bool = False,
    track_sync: bool = False,
    history_gap: bool = False,
) -> dict:
    """Index the parents, stream the sales, and atomically replace the destination."""
    try:
        import pyarrow as pa
        import pyarrow.compute as pc
        import pyarrow.parquet as pq
    except ImportError:
        raise ConvertError("Shopify conversion requires pyarrow. Install claude-ecom[parquet].") from None

    while "data" in shop_context and "shop" not in shop_context:
        shop_context = shop_context["data"]
    shop = shop_context["shop"]
    tz = ZoneInfo(shop["ianaTimezone"])
    scopes = (shop_context.get("currentAppInstallation") or {}).get("accessScopes", [])
    read_all = any(scope["handle"] == "read_all_orders" for scope in scopes)
    operation = _operation(status)
    if expected_objects is None and operation.get("objectCount") is not None:
        expected_objects = int(operation["objectCount"])
    if expected_objects is not None and expected_objects < 0:
        raise ConvertError("The expected object count must be nonnegative.")
    now = datetime.now(timezone.utc)
    watermark = _utc(operation["createdAt"]) if operation.get("createdAt") else now
    history_floor = None if read_all else (watermark - timedelta(days=60)).isoformat()
    warnings = []

    def warn(kind, message):
        warnings.append({"type": kind, "message": message})

    def incomplete(kind, message):
        if not allow_incomplete or merge:
            raise IncompleteExport(message)
        warn(kind, message)

    if operation.get("status") not in (None, "COMPLETED"):
        incomplete("incomplete_download", "The Shopify bulk operation did not complete.")
    metadata = {
        "schema_version": SCHEMA_VERSION,
        "source_format": "shopify_api",
        "store": store or shop.get("myshopifyDomain"),
        "api_version": api_version,
        "timezone": tz.key,
        "revenue_basis": "net_sales",
        "revenue_definition": (
            "Shopify net sales exclude taxes, shipping, duties, fees, gift cards, tips and test orders, "
            f"with purchases booked on the processed date and later adjustments on their agreement date in {tz.key}. "
            f"{CANCELLATION_TREATMENT}"
        ),
        "grain": "sale",
        "read_all_orders": read_all,
        "history_floor": history_floor,
        "synced_through": watermark.isoformat(),
        "load_warnings": warnings,
    }

    schema = _schema(pa)
    target.parent.mkdir(parents=True, exist_ok=True)
    # Staging on the destination filesystem keeps replacement atomic. Older Arrow releases need a
    # second, batched Parquet write to attach metadata that is only known after streaming the sales.
    staging_dir = jsonl.parent if track_sync else target.parent
    with tempfile.TemporaryDirectory(dir=staging_dir) as work, jsonl.open("rb") as handle:
        raw_stat = os.fstat(handle.fileno())
        orders, agreements, lines, unknown = _index(handle, tz)
        if expected_objects is not None and expected_objects != lines:
            incomplete(
                "incomplete_download",
                f"Read {lines} lines but Shopify reported {expected_objects} objects. The download is incomplete.",
            )
        if track_sync:
            metadata["bulk_operation_id"] = operation["gid"]
            if not merge:
                metadata["last_full_sync"] = metadata["synced_through"]
                metadata["last_full_order_count"] = sum(not order.test for order in orders.values())
        diagnostics = {
            "test_orders": sum(o.test for o in orders.values()),
            "orders_without_order_agreement": sum(not o.test and not o.has_purchase for o in orders.values()),
            "orphan_sales": 0,
            "unclassified_sales": 0,
        }
        excluded = Counter()
        staged = Path(work) / "orders.parquet"
        staged.touch(mode=0o600)
        currencies = set()
        written_orders = set()
        order_statuses = {}
        source_order_index = {}
        first_purchase = None
        rows = 0
        # These column types round-trip through Parquet's native schema. An embedded Arrow schema
        # would hide footer keys added after writer creation when readers call read_schema().
        with pq.ParquetWriter(staged, schema, store_schema=False) as writer:

            def write(table):
                nonlocal first_purchase, rows
                if not len(table):
                    return
                writer.write_table(table)
                rows += len(table)
                currencies.update(pc.unique(table["currency"]).to_pylist())
                written_orders.update(pc.unique(table["order_id"]).to_pylist())
                first = pc.min(pc.filter(table["order_date"], pc.equal(table["row_type"], "purchase"))).as_py()
                if first is not None and (first_purchase is None or first < first_purchase):
                    first_purchase = first

            if merge:
                previous, old = _check_merge(pq, target, schema, metadata)
                metadata["history_floor"] = old["history_floor"]
                if track_sync:
                    metadata["last_full_sync"] = old["last_full_sync"]
                    metadata["last_full_order_count"] = old["last_full_order_count"]
                if any(w["type"] == "orders_without_purchase" for w in old["load_warnings"]):
                    warn(
                        "orders_without_purchase",
                        "The base export contained orders without an ORDER agreement. Some may still be missing "
                        "from the purchase counts.",
                    )
                replaced_ids = {_legacy_id(gid) for gid in orders}
                if track_sync:
                    source_order_index = {
                        order_id: created_at
                        for order_id, created_at in old.get("source_order_index", {}).items()
                        if order_id not in replaced_ids
                    }
                status_metadata = old.get("order_status_exceptions")
                if status_metadata is not None:
                    order_statuses = {
                        order_id: (cancelled, status, Counter({code: Decimal(net) for code, net in amounts.items()}))
                        for order_id, (cancelled, status, amounts) in status_metadata.items()
                        if order_id not in replaced_ids
                    }
                replaced = pa.array(list(replaced_ids), type=pa.string())
                with previous:
                    for batch in previous.iter_batches(batch_size=ROW_GROUP_SIZE):
                        keep = pc.invert(pc.is_in(batch["order_id"], value_set=replaced))
                        retained = pa.Table.from_batches([batch.filter(keep)])
                        if "financial_status" not in retained.column_names:
                            retained = retained.append_column("financial_status", pa.nulls(len(retained), pa.string()))
                        if status_metadata is None:
                            # Files from before status metadata only have evidence of retained orders on sale rows.
                            cancelled_sales = retained.select(["order_id", "amount", "currency"]).filter(
                                retained["cancelled"]
                            )
                            for sale in cancelled_sales.to_pylist():
                                _, _, net = order_statuses.setdefault(sale["order_id"], (True, None, Counter()))
                                net[sale["currency"]] += Decimal(str(sale["amount"]))
                        write(retained)

            handle.seek(0)
            pending = []
            for row in _sale_rows(handle, orders, agreements, diagnostics, excluded):
                pending.append(row)
                if len(pending) == ROW_GROUP_SIZE:
                    write(pa.Table.from_pylist(pending, schema=schema))
                    pending.clear()
            if pending:
                write(pa.Table.from_pylist(pending, schema=schema))

            final_stat = os.fstat(handle.fileno())
            if (raw_stat.st_size, raw_stat.st_mtime_ns) != (final_stat.st_size, final_stat.st_mtime_ns):
                raise ConvertError("The source JSONL changed during conversion.")
            if diagnostics["orphan_sales"]:
                incomplete("orphan_lines", f"{diagnostics['orphan_sales']} sale line(s) have no agreement or order.")
            if diagnostics["unclassified_sales"]:
                incomplete(
                    "unclassified_sales",
                    f"{diagnostics['unclassified_sales']} sale line(s) have unknown accounting treatment.",
                )
            if unknown:
                incomplete("unknown_lines", f"{unknown} line(s) were not recognized as orders, agreements or sales.")
            if diagnostics["orders_without_order_agreement"]:
                warn(
                    "orders_without_purchase",
                    f"{diagnostics['orders_without_order_agreement']} non-test order(s) have no ORDER agreement "
                    "and contribute no purchases.",
                )
            if len(currencies) > 1:
                currency = "mixed"
                warn("mixed_currency", f"Sales span multiple shop currencies ({', '.join(sorted(currencies))}).")
            else:
                currency = next(iter(currencies), shop["currencyCode"])
            for gid, order in orders.items():
                if not order.test and (order.cancelled or order.financial_status in ("VOIDED", "EXPIRED")):
                    order_statuses[_legacy_id(gid)] = (
                        order.cancelled,
                        order.financial_status,
                        order.cancelled_net or Counter(),
                    )
            diagnostics["cancelled_orders"] = sum(cancelled for cancelled, _, _ in order_statuses.values())
            diagnostics["cancelled_orders_with_nonzero_net"] = sum(
                cancelled and any(net.values()) for cancelled, _, net in order_statuses.values()
            )
            counts = Counter(status for _, status, _ in order_statuses.values())
            if order_statuses:
                totals = Counter()
                for cancelled, _, net in order_statuses.values():
                    if cancelled:
                        for code, amount in net.items():
                            totals[code] += amount
                net_text = ", ".join(f"{value.normalize():,f} {code}" for code, value in sorted(totals.items()))
                if not net_text:
                    net_text = f"0 {currency}" if currency != "mixed" else "0"
                warn(
                    "shopify_order_status",
                    f"The source ledger has {diagnostics['cancelled_orders']:,} cancelled order(s). "
                    f"{diagnostics['cancelled_orders_with_nonzero_net']:,} retain non-zero net sales "
                    f"(combined net {net_text}). {CANCELLATION_TREATMENT} "
                    f"Financial status identifies {counts['VOIDED']:,} voided and {counts['EXPIRED']:,} expired "
                    "order(s) across the source ledger. They remain included. Without financial status, "
                    "the ledger cannot identify orders with voided or expired payments.",
                )
            if track_sync:
                # ordersCount uses test:false. Include source orders without sales rows, such
                # as gift-card-only orders. Pre-existing caches may be missing those IDs, so
                # the count is a lower bound until the next full refresh.
                for gid, order in orders.items():
                    order_id = _legacy_id(gid)
                    if not order.test and (not read_all or order_id not in written_orders):
                        source_order_index[order_id] = order.created_at if not read_all else None
                if read_all:
                    cached_count = len(written_orders) + len(source_order_index)
                else:
                    # Older retained orders may be outside Shopify's count under read_orders.
                    # The bulk watermark follows the count request, making this cutoff conservative.
                    cutoff = watermark - timedelta(days=60)
                    source_order_index = {
                        order_id: created_at
                        for order_id, created_at in source_order_index.items()
                        if created_at and _utc(created_at) >= cutoff
                    }
                    cached_count = len(source_order_index)
                metadata["source_order_index"] = source_order_index
                count = shop_context.get("ordersCount") or {}
                reported = str(count.get("count"))
                if (
                    merge
                    and count.get("precision") == "EXACT"
                    and re.fullmatch(r"[0-9]+", reported)
                    and cached_count > int(reported)
                ):
                    metadata["refresh_for_deleted_orders"] = True
                    warn(
                        "deleted_orders",
                        "The cache has more non-test orders than Shopify reported. "
                        "The next sync will run a full refresh to remove any deleted orders.",
                    )
            metadata["order_status_exceptions"] = {
                order_id: (cancelled, status, {code: str(amount) for code, amount in net.items()})
                for order_id, (cancelled, status, net) in order_statuses.items()
            }
            if not read_all:
                floor = metadata["history_floor"][:10]
                warn(
                    "history_limited",
                    f"Without read_all_orders Shopify returns only orders created in the last 60 days, "
                    f"starting near {floor}. Earlier purchases and later adjustments to them can be missing, "
                    "which also limits new and returning customer analysis.",
                )
            if history_gap:
                warn(
                    "history_dropped",
                    "Older cached history was dropped because at least 59 days passed between syncs "
                    "and Shopify limits access to orders created in the last 60 days.",
                )
            metadata["currency"] = currency
            metadata["first_order_date_local"] = first_purchase.isoformat() if first_purchase else None
            encoded = json.dumps(metadata).encode()
            inline_metadata = hasattr(writer, "add_key_value_metadata")
            if inline_metadata:
                writer.add_key_value_metadata({META_KEY: encoded})

        if not inline_metadata:
            tagged = staged.with_name("tagged.parquet")
            tagged.touch(mode=0o600)
            with (
                pq.ParquetFile(staged) as untagged,
                pq.ParquetWriter(tagged, schema.with_metadata({META_KEY: encoded})) as writer,
            ):
                for batch in untagged.iter_batches(batch_size=ROW_GROUP_SIZE):
                    writer.write_batch(batch)
            staged = tagged

        diagnostics["excluded_lines"] = dict(sorted(excluded.items()))
        os.chmod(staged, 0o600)
        os.replace(staged, target)
    return {
        "ok": True,
        "path": str(target),
        "rows": rows,
        "orders": len(written_orders),
        "currency": currency,
        "diagnostics": diagnostics,
        "warnings": warnings,
    }
