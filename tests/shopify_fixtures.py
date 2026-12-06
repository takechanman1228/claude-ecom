#!/usr/bin/env python3
"""Write synthetic bulk-operation JSONL fixtures for Shopify sales conversion.

Shape follows the Admin API bulk-operation docs (one object per line; a child
node is its own line with ``__parentId`` = its parent's id; nested non-connection
objects stay inline). Lines are shuffled because the CLI never sets
``groupObjects``, so the converter must not rely on order. GID type names for
agreements and sales are assumptions; the converter does not depend on them.

Shop: Asia/Tokyo, JPY, taxes included (10%).

    python3 make_fixture.py OUT_DIR [--large N]
"""

from __future__ import annotations

import argparse
import json
import random
from decimal import Decimal
from pathlib import Path

CUR = "JPY"
_ids = {"agr": 9000, "sale": 50000, "li": 70000, "ref": 800}


def _next(kind: str) -> int:
    _ids[kind] += 1
    return _ids[kind]


def money(x, cur=CUR):
    return {"shopMoney": {"amount": str(Decimal(str(x))), "currencyCode": cur}}


def order_obj(n, processed, customer, *, created=None, updated=None, cancelled=None, test=False, cur=CUR, source="web"):
    return {
        "id": f"gid://shopify/Order/{n}",
        "name": f"#{n}",
        "createdAt": created or processed,
        "processedAt": processed,
        "updatedAt": updated or processed,
        "cancelledAt": cancelled,
        "test": test,
        "currencyCode": cur,
        "taxesIncluded": True,
        "sourceName": source,
        "customer": {"id": f"gid://shopify/Customer/{customer}"} if customer else None,
    }


def agreement_obj(order_id, reason, happened, refund=False):
    a = {
        "id": f"gid://shopify/SalesAgreement/{_next('agr')}",
        "happenedAt": happened,
        "reason": reason,
        "__parentId": order_id,
    }
    if refund:
        a["refund"] = {"id": f"gid://shopify/Refund/{_next('ref')}"}
    return a


def sale_obj(agreement_id, line_type, action, qty, total, tax, disc=0, item=None, cur=CUR):
    s = {
        "id": f"gid://shopify/Sale/{_next('sale')}",
        "actionType": action,
        "lineType": line_type,
        "quantity": qty,
        "totalAmount": money(total, cur),
        "totalTaxAmount": money(tax, cur),
        "totalDiscountAmountBeforeTaxes": money(disc, cur),
        "__parentId": agreement_id,
    }
    if item is not None:  # only ProductSale carries the fragment's lineItem
        s["lineItem"] = item
    return s


ITEMS = {}


def item(sku, name, vendor="Example Vendor"):
    if sku not in ITEMS:
        ITEMS[sku] = {"id": f"gid://shopify/LineItem/{_next('li')}", "sku": sku, "name": name, "vendor": vendor}
    # each order has its own line item id in reality; reuse is harmless here
    return dict(ITEMS[sku], id=f"gid://shopify/LineItem/{_next('li')}")


def build_main():
    """Hand-built scenarios. Returns (lines, expected)."""
    L = []

    def add_order(o):
        L.append(o)
        return o["id"]

    # 1001 Sep: history for C1 (two units, plus shipping that is not net sales)
    o = add_order(order_obj(1001, "2026-09-15T03:00:00Z", 1))
    a = agreement_obj(o, "ORDER", "2026-09-15T03:00:00Z")
    L.append(a)
    L.append(sale_obj(a["id"], "PRODUCT", "ORDER", 2, 6600, 600, 0, item("TEE-01", "Organic Tee")))
    L.append(sale_obj(a["id"], "SHIPPING", "ORDER", 1, 550, 50))

    # 1002: 2026-10-31T16:30Z is 2026-11-01 01:30 JST -> November locally, October in UTC.
    # 10% discount: 5,500 -> 4,950 incl. tax; tax 450; discount before taxes 500.
    o = add_order(order_obj(1002, "2026-10-31T16:30:00Z", 2))
    a = agreement_obj(o, "ORDER", "2026-10-31T16:30:00Z")
    L.append(a)
    L.append(sale_obj(a["id"], "PRODUCT", "ORDER", 1, 4950, 450, 500, item("HOOD-02", "Hoodie")))

    # 1003: returning C1; gift card and tip lines are not sales
    o = add_order(order_obj(1003, "2026-11-10T01:00:00Z", 1))
    a = agreement_obj(o, "ORDER", "2026-11-10T01:00:00Z")
    L.append(a)
    L.append(sale_obj(a["id"], "PRODUCT", "ORDER", 1, 2200, 200, 0, item("MUG-03", "Mug")))
    L.append(sale_obj(a["id"], "GIFT_CARD", "ORDER", 1, 5000, 0))
    L.append(sale_obj(a["id"], "TIP", "ORDER", 1, 300, 0))

    # 1004: no customer
    o = add_order(order_obj(1004, "2026-11-12T05:00:00Z", None, source="pos"))
    a = agreement_obj(o, "ORDER", "2026-11-12T05:00:00Z")
    L.append(a)
    L.append(sale_obj(a["id"], "PRODUCT", "ORDER", 3, 3300, 300, 0, item("SOCK-04", "Socks")))

    # 1005: Nov purchase; refund in December (1 unit back, shipping refunded, a refund discrepancy)
    o = add_order(order_obj(1005, "2026-11-15T02:00:00Z", 3, updated="2026-12-02T03:00:00Z"))
    a = agreement_obj(o, "ORDER", "2026-11-15T02:00:00Z")
    L.append(a)
    L.append(sale_obj(a["id"], "PRODUCT", "ORDER", 2, 8800, 800, 0, item("JKT-05", "Jacket")))
    L.append(sale_obj(a["id"], "SHIPPING", "ORDER", 1, 550, 50))
    r = agreement_obj(o, "REFUND", "2026-12-02T03:00:00Z", refund=True)
    L.append(r)
    L.append(sale_obj(r["id"], "PRODUCT", "RETURN", -1, -4400, -400, 0, item("JKT-05", "Jacket")))
    L.append(sale_obj(r["id"], "SHIPPING", "RETURN", -1, -550, -50))
    L.append(sale_obj(r["id"], "ADJUSTMENT", "UPDATE", 0, -100, 0))

    # 1006: cancelled next day with a full refund; sale stays on Nov 20, reversal on Nov 21
    o = add_order(
        order_obj(1006, "2026-11-20T00:30:00Z", 4, cancelled="2026-11-21T02:00:00Z", updated="2026-11-21T02:00:00Z")
    )
    a = agreement_obj(o, "ORDER", "2026-11-20T00:30:00Z")
    L.append(a)
    L.append(sale_obj(a["id"], "PRODUCT", "ORDER", 1, 6600, 600, 0, item("BAG-06", "Tote Bag")))
    r = agreement_obj(o, "REFUND", "2026-11-21T02:00:00Z", refund=True)
    L.append(r)
    L.append(sale_obj(r["id"], "PRODUCT", "RETURN", -1, -6600, -600, 0, item("BAG-06", "Tote Bag")))

    # 1007: test order -> excluded entirely
    o = add_order(order_obj(1007, "2026-11-22T00:00:00Z", 9, test=True))
    a = agreement_obj(o, "ORDER", "2026-11-22T00:00:00Z")
    L.append(a)
    L.append(sale_obj(a["id"], "PRODUCT", "ORDER", 1, 9999, 909, 0, item("TEST-07", "Test product")))

    # 1008: order edit next day removes B (1,000 net) and adds C (2,000 net)
    o = add_order(order_obj(1008, "2026-11-25T03:00:00Z", 2, updated="2026-11-26T03:00:00Z"))
    a = agreement_obj(o, "ORDER", "2026-11-25T03:00:00Z")
    L.append(a)
    L.append(sale_obj(a["id"], "PRODUCT", "ORDER", 1, 3300, 300, 0, item("TEE-01", "Organic Tee")))
    L.append(sale_obj(a["id"], "PRODUCT", "ORDER", 1, 1100, 100, 0, item("STK-08", "Sticker")))
    e = agreement_obj(o, "ORDER_EDIT", "2026-11-26T03:00:00Z")
    L.append(e)
    L.append(sale_obj(e["id"], "PRODUCT", "UPDATE", -1, -1100, -100, 0, item("STK-08", "Sticker")))
    L.append(sale_obj(e["id"], "PRODUCT", "UPDATE", 1, 2200, 200, 0, item("MUG-03", "Mug")))

    # 1010: December purchase by returning C3
    o = add_order(order_obj(1010, "2026-12-03T10:00:00Z", 3))
    a = agreement_obj(o, "ORDER", "2026-12-03T10:00:00Z")
    L.append(a)
    L.append(sale_obj(a["id"], "PRODUCT", "ORDER", 1, 3300, 300, 0, item("TEE-01", "Organic Tee")))

    # 1011: 2026-11-30T15:30Z is 2026-12-01 00:30 JST -> December locally
    o = add_order(order_obj(1011, "2026-11-30T15:30:00Z", 5))
    a = agreement_obj(o, "ORDER", "2026-11-30T15:30:00Z")
    L.append(a)
    L.append(sale_obj(a["id"], "PRODUCT", "ORDER", 1, 1650, 150, 0, item("SOCK-04", "Socks")))

    # 1013: imported historical order: created in Nov, processedAt backdated to August
    o = add_order(
        order_obj(
            1013,
            "2026-08-20T01:00:00Z",
            7,
            created="2026-11-28T00:00:00Z",
            updated="2026-11-28T00:00:00Z",
            source="import",
        )
    )
    a = agreement_obj(o, "ORDER", "2026-11-28T00:00:00Z")
    L.append(a)
    L.append(sale_obj(a["id"], "PRODUCT", "ORDER", 1, 2750, 250, 0, item("CAP-13", "Cap")))

    expected = {
        # month -> figures the converter + proposed engine rule must produce
        "2026-08": {"net_sales": 2500, "orders": 1, "purchase_sales": 2500, "post_order": 0, "discounts": 0},
        "2026-09": {"net_sales": 6000, "orders": 1, "purchase_sales": 6000, "post_order": 0, "discounts": 0},
        "2026-11": {
            "net_sales": 22500,
            "orders": 6,
            "purchase_sales": 27500,
            "post_order": -5000,
            "discounts": 500,
            "gross_sales": 28000,
        },
        "2026-12": {"net_sales": 400, "orders": 2, "purchase_sales": 4500, "post_order": -4100, "discounts": 0},
        "excluded": {"test_orders": 1, "gift_card_lines": 1, "tip_lines": 1, "shipping_lines": 3},
    }
    return L, expected


def build_delta():
    """Orders updated after the first sync's watermark (2026-12-04T00:00Z)."""
    L = []
    # 1010 now carries a full refund on Dec 5 (the whole order comes back, not just the change)
    o = order_obj(1010, "2026-12-03T10:00:00Z", 3, updated="2026-12-05T02:00:00Z")
    L.append(o)
    a = agreement_obj(o["id"], "ORDER", "2026-12-03T10:00:00Z")
    L.append(a)
    L.append(sale_obj(a["id"], "PRODUCT", "ORDER", 1, 3300, 300, 0, item("TEE-01", "Organic Tee")))
    r = agreement_obj(o["id"], "REFUND", "2026-12-05T02:00:00Z", refund=True)
    L.append(r)
    L.append(sale_obj(r["id"], "PRODUCT", "RETURN", -1, -3300, -300, 0, item("TEE-01", "Organic Tee")))
    # 1012: new order
    o = order_obj(1012, "2026-12-05T01:00:00Z", 6)
    L.append(o)
    a = agreement_obj(o["id"], "ORDER", "2026-12-05T01:00:00Z")
    L.append(a)
    L.append(sale_obj(a["id"], "PRODUCT", "ORDER", 5, 11000, 1000, 0, item("MUG-03", "Mug")))
    expected = {"2026-12": {"net_sales": 7400, "orders": 3}}
    return L, expected


def build_edge():
    """Failure cases: mixed shop currency, an order with no ORDER agreement, a truncated file."""
    L = []
    o = order_obj(2001, "2026-11-02T00:00:00Z", 11)
    L.append(o)
    a = agreement_obj(o["id"], "ORDER", "2026-11-02T00:00:00Z")
    L.append(a)
    L.append(sale_obj(a["id"], "PRODUCT", "ORDER", 1, 1100, 100, 0, item("TEE-01", "Organic Tee")))
    # shop currency was USD when this one was placed
    o = order_obj(2002, "2026-11-03T00:00:00Z", 12, cur="USD")
    L.append(o)
    a = agreement_obj(o["id"], "ORDER", "2026-11-03T00:00:00Z")
    L.append(a)
    L.append(sale_obj(a["id"], "PRODUCT", "ORDER", 1, "11.00", "1.00", 0, item("TEE-01", "Organic Tee"), cur="USD"))
    # non-test order with no agreements at all
    L.append(order_obj(2003, "2026-11-04T00:00:00Z", 13))
    # a sale whose agreement line is missing (as in a cut-off download)
    L.append(
        sale_obj("gid://shopify/SalesAgreement/1", "PRODUCT", "ORDER", 1, 1100, 100, 0, item("TEE-01", "Organic Tee"))
    )
    return L, {}


def build_large(n_orders: int, seed: int = 7):
    """Random store for a throughput check: ~1.6 agreements and ~2.5 sales per agreement."""
    rnd = random.Random(seed)
    L = []
    skus = [(f"SKU-{i:04d}", f"Product {i}") for i in range(400)]
    for k in range(n_orders):
        n = 100000 + k
        day = rnd.randrange(0, 730)
        ts = f"2025-{1 + (day // 28) % 12:02d}-{1 + day % 28:02d}T{rnd.randrange(24):02d}:00:00Z"
        cust = rnd.randrange(1, max(2, n_orders // 3)) if rnd.random() > 0.05 else None
        o = order_obj(n, ts, cust)
        L.append(o)
        a = agreement_obj(o["id"], "ORDER", ts)
        L.append(a)
        lines = []
        for _ in range(rnd.choice((1, 1, 2, 3, 4))):
            sku, name = rnd.choice(skus)
            q = rnd.choice((1, 1, 2))
            price = rnd.choice((1100, 2200, 3300, 5500))
            lines.append((sku, name, q, price))
            L.append(sale_obj(a["id"], "PRODUCT", "ORDER", q, q * price, q * price // 11, 0, item(sku, name)))
        L.append(sale_obj(a["id"], "SHIPPING", "ORDER", 1, 550, 50))
        if rnd.random() < 0.08:
            r = agreement_obj(o["id"], "REFUND", ts, refund=True)
            L.append(r)
            sku, name, q, price = lines[0]
            L.append(sale_obj(r["id"], "PRODUCT", "RETURN", -q, -q * price, -(q * price // 11), 0, item(sku, name)))
    return L


def write(lines, path: Path, seed: int = 1):
    random.Random(seed).shuffle(lines)  # no groupObjects: children may come before parents
    with path.open("w") as f:
        for obj in lines:
            f.write(json.dumps(obj, separators=(",", ":")) + "\n")
    return len(lines)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("out_dir")
    ap.add_argument("--large", type=int, default=0, help="also write a random store with N orders")
    args = ap.parse_args()
    out = Path(args.out_dir)
    out.mkdir(parents=True, exist_ok=True)

    shop = {
        "data": {  # `shopify store execute --json` on CLI 5 wraps the result in "data"
            "shop": {
                "name": "Fixture Store",
                "myshopifyDomain": "synthetic-shop.example.com",
                "ianaTimezone": "Asia/Tokyo",
                "currencyCode": "JPY",
            },
            "currentAppInstallation": {
                "accessScopes": [{"handle": "read_orders"}, {"handle": "read_all_orders"}, {"handle": "read_customers"}]
            },
            "ordersCount": {"count": 12, "precision": "EXACT"},
        }
    }
    (out / "shop_context.json").write_text(json.dumps(shop, indent=2))

    main_lines, main_expected = build_main()
    n = write(main_lines, out / "orders_bulk.jsonl")
    (out / "bulk_status.json").write_text(
        json.dumps(
            {
                "id": "gid://shopify/BulkOperation/1",
                "status": "COMPLETED",
                "objectCount": str(n),
                "createdAt": "2026-12-04T00:00:00Z",
            }
        )
    )
    delta_lines, delta_expected = build_delta()
    nd = write(delta_lines, out / "orders_bulk_delta.jsonl", seed=2)
    (out / "bulk_status_delta.json").write_text(
        json.dumps(
            {
                "id": "gid://shopify/BulkOperation/2",
                "status": "COMPLETED",
                "objectCount": str(nd),
                "createdAt": "2026-12-06T00:00:00Z",
            }
        )
    )
    edge_lines, _ = build_edge()
    ne = write(edge_lines, out / "orders_bulk_edge.jsonl", seed=3)
    (out / "bulk_status_edge.json").write_text(
        json.dumps(
            {
                "id": "gid://shopify/BulkOperation/3",
                "status": "COMPLETED",
                "objectCount": str(ne + 1),
                "createdAt": "2026-12-06T00:00:00Z",
            }
        )
    )
    (out / "expected.json").write_text(json.dumps({"main": main_expected, "after_delta": delta_expected}, indent=2))
    print(f"main {n} lines, delta {nd} lines, edge {ne} lines -> {out}")
    if args.large:
        nl = write(build_large(args.large), out / "orders_bulk_large.jsonl", seed=4)
        (out / "bulk_status_large.json").write_text(
            json.dumps({"objectCount": str(nl), "createdAt": "2026-12-06T00:00:00Z"})
        )
        print(f"large {nl} lines ({args.large} orders)")


if __name__ == "__main__":
    main()
