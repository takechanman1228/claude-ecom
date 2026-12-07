"""Order data loading and validation for ecommerce datasets (CSV / Parquet).

``load_orders`` returns one row per order or per line item with canonical
columns (``order_id``, ``order_date``, ``customer_id``, ``amount``,
``is_adjustment`` ...) and describes what it loaded on ``DataFrame.attrs``:

``currency``
    ISO 4217 code, ``"mixed"`` when the file holds several currencies, or
    ``None`` when the file does not say. Never assumed.
``revenue_basis``
    What ``amount`` means. One of:

    - ``"net_sales"`` — after discounts, before tax and shipping (verified
      from the file's structure, e.g. Shopify Subtotal)
    - ``"net_sales_incl_tax"`` — after discounts, before shipping, but tax is
      included in the prices (tax-inclusive Shopify stores)
    - ``"quantity_x_price"`` — derived as quantity × unit price; order-level
      discounts, tax and shipping treatment unknown
    - ``"as_supplied"`` — an amount column used as found; not verified
    - ``"declared"`` — the caller stated the definition
``revenue_definition``
    One human sentence describing the above.
``amount_source``
    Original column name(s) ``amount`` was taken or derived from.
``grain``
    ``"line_item"`` (several rows per order) or ``"order"``.
``load_warnings``
    List of ``{"type": str, "message": str}`` — everything the loader
    excluded, could not parse, could not verify, or had to interpret.
``source_format``
    ``"shopify"`` or ``"generic"``.

Reading rules. The loader never guesses silently: it reads a value correctly,
or says in a load warning what it did, or stops with a ``ValueError``.

* CSV columns are read as text first, so ids keep leading zeros and every
  digit; numbers and dates are then parsed one column at a time.
* Order ids, customer ids and SKUs are trimmed, customer ids that are e-mail
  addresses are lower-cased, and blank ids are missing. Rows without an order
  id are dropped (an error when most rows lack one); rows without a usable
  amount are dropped, never kept as zero-revenue orders.
* Dates written year-first (ISO) are read as written. Numeric day/month dates
  (``05/01/2025``) are read day-first or month-first for the whole column: a
  value whose first field is above 12 settles day-first, one whose second
  field is above 12 settles month-first, both at once is an error, and a
  column that fits both readings is read **month-first** with an
  ``ambiguous_date_format`` warning (``load_orders(date_format=...)``
  overrides). Dates before 1990 or after next year are checked.
* UTC offsets are dropped, keeping the wall-clock time as written, unless
  ``timezone`` is given; UTC timestamps are flagged.
* Number separators (``1,234.50`` / ``1.234,50``) are decided per column.
* Purchase lines in an order share its earliest purchase timestamp.
  Explicit adjustment rows retain their event timestamps.
* A generic file can supply ``is_adjustment`` per line. Missing roles are
  inferred from negative order totals. Zero-total orders count as purchases
  when no role is supplied.
"""

from __future__ import annotations

import json
import os
import re
import warnings as _stdlib_warnings
from dataclasses import dataclass, field
from datetime import date

import numpy as np
import pandas as pd

from .metrics import ROW_TYPE_COLUMN, adjustment_mask, validate_row_types
from .shopify import META_KEY

# ---------------------------------------------------------------------------
# Column mappings — Shopify export → internal canonical names
# ---------------------------------------------------------------------------
# Header names follow Shopify's "Order export CSV structure" help page; they
# are matched case-insensitively ("Lineitem sku" / "Lineitem SKU",
# "Cancelled at" / "Canceled at").
#
# ``amount`` is deliberately absent: Shopify's ``Total`` includes shipping and
# taxes, so it is not revenue. ``_normalise_shopify_orders`` derives ``amount``
# from ``Subtotal`` and the line items instead.

SHOPIFY_ORDER_COLUMNS = {
    "Name": "order_id",
    "Created at": "order_date",
    "Email": "customer_id",
    "Financial Status": "financial_status",
    "Fulfillment Status": "fulfillment_status",
    "Currency": "currency",
    "Subtotal": "subtotal",
    "Shipping": "shipping",
    "Taxes": "tax",
    "Total": "order_total",
    "Discount Code": "discount_code",
    "Discount Amount": "order_discount",
    "Refunded Amount": "refunded_amount",
    "Refunded at": "refunded_at",
    "Cancelled at": "cancelled_at",
    "Canceled at": "cancelled_at",
    "Billing City": "city",
    "Lineitem name": "product_name",
    "Lineitem quantity": "quantity",
    "Lineitem price": "item_price",
    "Lineitem sku": "sku",
    "Lineitem discount": "line_discount",
    "Vendor": "vendor",
}

# Financial statuses that mean the order never became a sale.
SHOPIFY_EXCLUDED_FINANCIAL_STATUSES = {"voided", "expired"}

# Column names (lower-cased) that carry an ISO currency code in generic files.
_CURRENCY_COLUMN_NAMES = (
    "currency",
    "currency_code",
    "currency code",
    "currencycode",
    "order_currency",
    "order currency",
    "shop_currency",
    "shop currency",
    "presentment_currency",
    "presentment currency",
    "iso_currency",
    "iso_currency_code",
    "currency_iso",
)

SHOPIFY_PRODUCT_COLUMNS = {
    "Handle": "product_id",
    "Title": "name",
    "Variant Price": "price",
    "Variant SKU": "sku",
    "Vendor": "vendor",
    "Type": "category",
    "Tags": "tags",
    "Variant Inventory Qty": "stock_quantity",
}


GENERIC_ORDER_REQUIRED = {"order_id", "order_date", "amount", "customer_id"}
GENERIC_PRODUCT_REQUIRED = {"product_id", "name", "price", "category"}
GENERIC_INVENTORY_REQUIRED = {"sku", "quantity_on_hand"}

# Currencies whose minor unit has three decimals (ISO 4217).
_THREE_DECIMAL_CURRENCIES = {"BHD", "IQD", "JOD", "KWD", "LYD", "OMR", "TND"}
# Currencies without a minor unit: a separator in "¥1,000" can only group thousands.
_ZERO_DECIMAL_CURRENCIES = {
    "BIF",
    "CLP",
    "DJF",
    "GNF",
    "ISK",
    "JPY",
    "KMF",
    "KRW",
    "PYG",
    "RWF",
    "UGX",
    "VND",
    "VUV",
    "XAF",
    "XOF",
    "XPF",
}
_ZERO_DECIMAL_SYMBOLS = ("¥", "￥", "₩", "₫")

# The text dtype pandas uses for strings: "str" on pandas 3, object on pandas 2.
_TEXT_DTYPE = pd.Series(["x"]).dtype
_MISSING_TOKENS = {"NA", "N/A", "NULL", "null", "None", "NaN", "nan", "-"}

# ---------------------------------------------------------------------------
# Column alias auto-mapping for arbitrary CSV formats
# ---------------------------------------------------------------------------

_ORDER_COLUMN_ALIASES: dict[str, list[str]] = {
    "order_id": [
        "order_id",
        "order id",
        "order_number",
        "order number",
        "invoice",
        "invoice number",
        "invoice/item number",
        "transaction_id",
        "transaction id",
    ],
    "order_date": [
        "order_date",
        "order date",
        "date",
        "created_at",
        "created at",
        "purchase_date",
        "purchase date",
        "transaction_date",
        "transaction date",
        "day",
        "invoicedate",
        "invoice_date",
        "invoice date",
    ],
    # ``amount`` is chosen by ``_amount_candidates`` (ranked by name), not by
    # first alias match; this list documents the common names.
    "amount": [
        "amount",
        "total",
        "sale (dollars)",
        "sale_amount",
        "sale amount",
        "total_amount",
        "total amount",
        "revenue",
        "grand_total",
        "grand total",
        "total sales",
        "net sales",
    ],
    "customer_id": [
        "customer_id",
        "customer id",
        "email",
        "customer_email",
        "buyer_id",
        "store number",
        "store_number",
        "store name",
        "user_id",
        "client_id",
    ],
}

_ORDER_COLUMN_OPTIONAL_ALIASES: dict[str, list[str]] = {
    "product_name": [
        "product_name",
        "product name",
        "item description",
        "item_description",
        "product",
        "item",
        "lineitem name",
        "product title",
        "description",
        "item_name",
        "item name",
    ],
    "quantity": [
        "quantity",
        "bottles sold",
        "qty",
        "units",
        "items",
        "lineitem quantity",
    ],
    "sku": [
        "sku",
        "item number",
        "item_number",
        "variant_id",
        "lineitem sku",
        "stockcode",
        "stock_code",
        "stock code",
        "product_code",
        "product code",
    ],
    "discount": [
        "discount",
        "discount_amount",
        "discount amount",
        "discounts",
    ],
    "category": [
        "category",
        "category name",
        "category_name",
        "product_type",
        "product type",
    ],
    "city": [
        "city",
        "billing city",
        "shipping city",
    ],
    "item_price": [
        "item_price",
        "item price",
        "unit_price",
        "unit price",
        "lineitem price",
        "price",
    ],
}

_CANONICAL_ORDER_COLUMNS = frozenset({**_ORDER_COLUMN_ALIASES, **_ORDER_COLUMN_OPTIONAL_ALIASES})

# --- revenue column choice --------------------------------------------------
# A column whose name says it is one of these is never revenue.
_AMOUNT_EXCLUDED_TOKENS = frozenset(
    {
        "tax",
        "taxes",
        "vat",
        "gst",
        "hst",
        "pst",
        "shipping",
        "ship",
        "freight",
        "delivery",
        "postage",
        "handling",
        "fee",
        "fees",
        "tip",
        "tips",
        "gratuity",
        "duty",
        "duties",
        "customs",
        "refund",
        "refunds",
        "refunded",
        "return",
        "returns",
        "returned",
        "discount",
        "discounts",
        "coupon",
        "coupons",
        "promo",
        "cost",
        "costs",
        "cogs",
        "margin",
        "profit",
        "commission",
        "quantity",
        "qty",
        "units",
        "unit",
        "items",
        "count",
        "number",
        "num",
        "id",
        "rate",
        "percent",
        "pct",
        "avg",
        "average",
        "mean",
        "weight",
        "compare",
        "lifetime",
        "ltv",
        "clv",
        "points",
        "balance",
        "outstanding",
        "due",
    }
)
_AMOUNT_TOKENS = frozenset(
    {"amount", "amt", "total", "revenue", "sales", "sale", "subtotal", "gmv", "turnover", "value", "paid", "net"}
)
_AMOUNT_SALES_TOKENS = frozenset({"revenue", "sales", "sale", "gmv", "turnover"})
_AMOUNT_TIER_LABELS = {-1: "named amount", 0: "net", 1: "subtotal", 2: "revenue/sales", 3: "total/amount"}

# --- fuzzy matching: names that rule a column out for a canonical column ------
_MONEY_SIDE_TOKENS = frozenset(
    {
        "tax",
        "taxes",
        "vat",
        "gst",
        "hst",
        "shipping",
        "freight",
        "delivery",
        "postage",
        "fee",
        "fees",
        "tip",
        "tips",
        "duty",
        "duties",
        "refund",
        "refunds",
        "refunded",
    }
)
_FUZZY_EXCLUDED_TOKENS: dict[str, frozenset[str]] = {
    "order_id": frozenset(
        {
            "customer",
            "user",
            "buyer",
            "client",
            "email",
            "sku",
            "product",
            "variant",
            "item",
            "line",
            "tracking",
            "refund",
            "return",
            "shipment",
            "parent",
        }
    ),
    "order_date": frozenset(
        {
            "cancel",
            "cancelled",
            "canceled",
            "cancellation",
            "refund",
            "refunded",
            "return",
            "returned",
            "ship",
            "shipped",
            "shipping",
            "deliver",
            "delivered",
            "delivery",
            "fulfil",
            "fulfill",
            "fulfilled",
            "fulfillment",
            "fulfilment",
            "update",
            "updated",
            "modified",
            "due",
            "closed",
            "birth",
            "birthday",
            "dob",
            "expiry",
            "expires",
            "expiration",
            "signup",
            "registered",
            "first",
            "last",
        }
    ),
    "customer_id": frozenset(
        {"order", "orders", "invoice", "transaction", "sku", "product", "variant", "item", "line", "tracking", "count"}
    ),
    "quantity": _MONEY_SIDE_TOKENS
    | {"return", "returned", "cancel", "cancelled", "price", "amount", "stock", "inventory", "available", "hand"},
    "discount": _MONEY_SIDE_TOKENS | {"code", "codes", "type", "name", "title", "rate", "percent", "pct", "reason"},
    "item_price": _MONEY_SIDE_TOKENS | {"compare", "cost", "wholesale", "msrp", "total", "discount"},
    "sku": frozenset({"order", "customer", "quantity", "price"}),
    "product_name": frozenset({"id", "sku", "code", "price", "quantity", "type", "category"}),
}


def _name_tokens(name) -> list[str]:
    """Lower-case word tokens of a column name ("NetAmount" -> ["net", "amount"])."""
    text = re.sub(r"([a-z])([A-Z])", r"\1 \2", str(name))
    return re.findall(r"[a-z0-9]+", text.lower())


def _amount_tier(name) -> int | None:
    """Preference of a column name as revenue (lower is better); None if it is not a revenue name.

    -1 the canonical name ``amount`` itself, 0 net, 1 subtotal, 2 revenue or
    sales, 3 total / amount / value. Names that say tax, VAT, shipping,
    freight, fee, tip, duty, refund, discount, cost ... are never revenue.
    """
    tokens = _name_tokens(name)
    if tokens == ["amount"]:
        return -1
    found = set(tokens)
    if not found & _AMOUNT_TOKENS or found & _AMOUNT_EXCLUDED_TOKENS:
        return None
    if "net" in found:
        return 0
    if "subtotal" in found or {"sub", "total"} <= found:
        return 1
    if found & _AMOUNT_SALES_TOKENS:
        return 2
    return 3


def _looks_numeric(series: pd.Series) -> bool:
    """True when most of a sample of the column reads as numbers."""
    if pd.api.types.is_bool_dtype(series.dtype):
        return False
    if pd.api.types.is_numeric_dtype(series.dtype):
        return True
    sample = series.dropna().head(50)
    if sample.empty:
        return False
    parsed = _parse_numbers(sample)
    readable = len(sample) - parsed.n_bad - parsed.n_missing
    return readable > 0 and parsed.n_bad <= 0.2 * len(sample)


def _amount_candidates(df: pd.DataFrame) -> list[tuple[str, int]]:
    """Columns that could hold revenue, best first: ``[(column, tier), ...]``.

    Ranked by name (the canonical ``amount``, then net, subtotal, revenue or
    sales, total), then by position in the file. Columns that are exact
    aliases of another canonical column, or whose values are not numbers, are
    left out.
    """
    other_aliases = {
        alias
        for canonical, aliases in {**_ORDER_COLUMN_ALIASES, **_ORDER_COLUMN_OPTIONAL_ALIASES}.items()
        if canonical != "amount"
        for alias in [canonical, *aliases]
    }
    found = []
    for position, column in enumerate(df.columns):
        if str(column).strip().lower() in other_aliases:
            continue
        tier = _amount_tier(column)
        if tier is None or not _looks_numeric(df[column]):
            continue
        found.append((tier, position, str(column)))
    return [(column, tier) for tier, _, column in sorted(found)]


def _auto_map_columns(df: pd.DataFrame) -> tuple[pd.DataFrame, dict[str, str]]:
    """Try to auto-map columns to canonical names using aliases.

    ``amount`` is chosen by name rank (see ``_amount_candidates``), so a tax
    or shipping column is never taken as revenue. Returns the renamed
    DataFrame and a dict of applied mappings ``{original: canonical}``.
    """
    col_lower_map: dict[str, str] = {}
    for c in df.columns:
        col_lower_map.setdefault(str(c).lower().strip(), c)
    rename_map: dict[str, str] = {}

    for canonical, aliases in {**_ORDER_COLUMN_ALIASES, **_ORDER_COLUMN_OPTIONAL_ALIASES}.items():
        if canonical in df.columns:
            continue  # already present
        if canonical == "amount":
            for column, _tier in _amount_candidates(df):
                if column not in rename_map and column not in _CANONICAL_ORDER_COLUMNS:
                    rename_map[column] = "amount"
                    break
            continue
        for alias in aliases:
            column = col_lower_map.get(alias)
            if column is not None and column not in rename_map:
                rename_map[column] = canonical
                break

    if rename_map:
        df = df.rename(columns=rename_map)
    return df, rename_map


def _token_similarity(a: str, b: str) -> float:
    """Jaccard similarity on word tokens of two strings."""
    tokens_a = set(a.lower().replace("_", " ").split())
    tokens_b = set(b.lower().replace("_", " ").split())
    if not tokens_a or not tokens_b:
        return 0.0
    intersection = tokens_a & tokens_b
    union = tokens_a | tokens_b
    return len(intersection) / len(union)


def _infer_column_type(series: pd.Series) -> str:
    """Detect column type from sample values: date, currency, id, or unknown."""
    sample = series.dropna().head(20)
    if sample.empty:
        return "unknown"
    if pd.api.types.is_datetime64_any_dtype(series.dtype):
        return "date"
    if pd.api.types.is_bool_dtype(series.dtype):
        return "unknown"
    if pd.api.types.is_numeric_dtype(series.dtype):
        values = sample.astype(float)
        if ((values % 1 == 0) & values.between(19000101, 22001231)).all():
            return "date"
        return "currency"
    text = _text(sample.astype(str)).dropna()
    if text.empty:
        return "unknown"
    if _flags(text.str.fullmatch(r"(?:19|20|21)\d{6}")).all():
        return "date"
    numbers = _parse_numbers(text)
    if (len(text) - numbers.n_bad - numbers.n_missing) / len(text) > 0.8:
        return "currency"
    try:
        dates, _notes = _parse_datetimes(text)
    except ValueError:
        dates = None
    if dates is not None and dates.notna().mean() > 0.8:
        return "date"
    if series.nunique() / max(len(series), 1) > 0.8:
        return "id"
    return "unknown"


def _fuzzy_map_columns(
    df: pd.DataFrame, already_mapped: dict[str, str] | None = None
) -> tuple[pd.DataFrame, dict[str, str]]:
    """Tier 2: Token + value-type inference for unmapped required columns.

    Only maps columns that are still missing after exact alias matching, and
    never a column whose name rules it out (a cancellation date as the order
    date, a refunded quantity as the quantity ...). ``amount`` is not
    fuzzy-matched: ``_amount_candidates`` already ranks every amount-like name.
    """
    all_aliases = {**_ORDER_COLUMN_ALIASES, **_ORDER_COLUMN_OPTIONAL_ALIASES}
    rename_map: dict[str, str] = {}
    used_cols: set[str] = set()
    if already_mapped:
        # already_mapped is {original_col: canonical_name}.
        # After Tier 1 rename, canonical names are now the df column names.
        # Protect them from being re-consumed as fuzzy source columns.
        used_cols.update(already_mapped.values())

    # Type hints for canonical columns
    expected_types = {
        "order_id": "id",
        "order_date": "date",
        "customer_id": "id",
        "discount": "currency",
        "quantity": "currency",
    }
    type_cache: dict[str, str] = {}

    for canonical, aliases in all_aliases.items():
        if canonical in df.columns or canonical == "amount":
            continue
        excluded = _FUZZY_EXCLUDED_TOKENS.get(canonical, frozenset())
        best_score = 0.0
        best_col = None
        # All alias tokens for similarity
        alias_tokens = " ".join(aliases)
        for col in df.columns:
            if col in used_cols or col in rename_map or col in _CANONICAL_ORDER_COLUMNS:
                continue
            if set(_name_tokens(col)) & excluded:
                continue
            sim = max(_token_similarity(str(col), alias_tokens), _token_similarity(str(col), canonical))
            # Boost if value type matches
            if canonical in expected_types:
                if col not in type_cache:
                    type_cache[col] = _infer_column_type(df[col])
                if type_cache[col] == expected_types[canonical]:
                    sim += 0.2
            if sim > best_score:
                best_score = sim
                best_col = col
        if best_col and best_score >= 0.5:
            rename_map[best_col] = canonical
            used_cols.add(best_col)

    if rename_map:
        df = df.rename(columns=rename_map)
    return df, rename_map


@dataclass
class ValidationResult:
    """Result of schema validation."""

    valid: bool
    missing_columns: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)


# ---------------------------------------------------------------------------
# Format detection
# ---------------------------------------------------------------------------

_SHOPIFY_MARKERS = {"name", "created at", "financial status"}


def _read_table(path: str, nrows: int | None = None) -> pd.DataFrame:
    """Read a CSV or Parquet file (by extension).

    CSV cells are read as text, so identifiers keep leading zeros and all
    their digits and a blank cell cannot turn a column into floats; the
    loader parses numbers and dates itself. Parquet columns keep their types.
    """
    name = str(path)
    if name.lower().endswith((".parquet", ".pq")):
        from pyarrow.parquet import read_schema

        # Read the rows and metadata from the same file, even if a sync replaces the path.
        with open(path, "rb") as handle:
            df = pd.read_parquet(handle)
            handle.seek(0)
            encoded = (read_schema(handle).metadata or {}).get(META_KEY)
        if encoded is not None:
            attrs = json.loads(encoded)
            if not isinstance(attrs, dict):
                raise ValueError("claude_ecom Parquet metadata must be a JSON object.")
            # The converter uses these indexes for merges. Analysis only needs the summary warnings.
            attrs.pop("order_status_exceptions", None)
            attrs.pop("source_order_index", None)
            df.attrs = {**attrs, "_normalized_parquet": True}
        return df.head(nrows) if nrows else df
    if os.path.isfile(name) and os.path.getsize(name) == 0:
        raise ValueError(f"{name} has no order rows: the file is empty (no header line either).")
    # pandas' own parser only: with ``engine="pyarrow"`` the types are inferred
    # before ``dtype=str`` is applied (on pandas 2.x ``00123`` came back as
    # ``123`` and offsets were converted to UTC), so it cannot be used here.
    try:
        return pd.read_csv(path, dtype=str, nrows=nrows, low_memory=False, keep_default_na=False, na_values=[""])
    except pd.errors.EmptyDataError as exc:
        raise ValueError(f"{name} has no order rows: the file has no header line.") from exc


def _format_from_columns(columns) -> str:
    cols = {str(c).strip().lower() for c in columns}
    return "shopify" if _SHOPIFY_MARKERS.issubset(cols) else "generic"


def detect_format(path: str) -> str:
    """Detect the file format from schema metadata or CSV column names."""
    sample = _read_table(path, nrows=5)
    if sample.attrs.get("_normalized_parquet") and sample.attrs.get("source_format"):
        return sample.attrs["source_format"]
    return _format_from_columns(sample.columns)


# ---------------------------------------------------------------------------
# Schema validation
# ---------------------------------------------------------------------------


def validate_schema(df: pd.DataFrame, schema: str) -> ValidationResult:
    """Validate that *df* contains the columns required by *schema*.

    Parameters
    ----------
    schema : str
        One of ``"orders"``, ``"products"``, ``"inventory"``.
    """
    required_map = {
        "orders": GENERIC_ORDER_REQUIRED,
        "products": GENERIC_PRODUCT_REQUIRED,
        "inventory": GENERIC_INVENTORY_REQUIRED,
    }
    required = required_map.get(schema, set())
    present = set(df.columns)
    missing = sorted(required - present)
    warnings: list[str] = []
    if schema == "orders" and "discount" not in present:
        warnings.append("'discount' column missing — discount analysis will be skipped")
    return ValidationResult(valid=len(missing) == 0, missing_columns=missing, warnings=warnings)


# ---------------------------------------------------------------------------
# Text helpers
# ---------------------------------------------------------------------------


def _add_warning(warnings: list[dict], type_: str, message: str) -> None:
    warnings.append({"type": type_, "message": message})


def currency_decimals(currency: str | None) -> int:
    """Decimal places of the currency's minor unit, with two as the display default."""
    if currency in _ZERO_DECIMAL_CURRENCIES:
        return 0
    return 3 if currency in _THREE_DECIMAL_CURRENCIES else 2


def _fmt_money(value: float, currency: str | None = None) -> str:
    text = f"{value:,.{currency_decimals(currency)}f}"
    return f"{text} {currency}" if currency and currency != "mixed" else text


def _flags(result) -> np.ndarray:
    """A str-accessor or comparison result as a numpy bool array (missing -> False)."""
    if isinstance(result, (pd.Series, pd.Index)):
        if result.dtype == bool:
            return result.to_numpy()
        return pd.Series(result).astype("boolean").fillna(False).to_numpy(dtype=bool)
    return np.asarray(result, dtype=bool)


def _is_text(series: pd.Series) -> bool:
    if isinstance(series.dtype, pd.StringDtype):
        return True
    return series.dtype == object and pd.api.types.infer_dtype(series, skipna=True) in ("string", "empty")


def _stringify(series: pd.Series) -> pd.Series:
    """Values as text in the default text dtype, missing as NaN; whole floats lose the ``.0``."""
    missing = series.isna().to_numpy()
    values = series
    if pd.api.types.is_float_dtype(series.dtype):
        present = series[~missing]
        if len(present) and bool((present % 1 == 0).all()) and float(present.abs().max()) < 2**63:
            values = series.astype("Int64")
    text = values.astype(object).astype(str).to_numpy(dtype=object)
    text[missing] = np.nan
    return pd.Series(text, index=series.index, dtype=object).astype(_TEXT_DTYPE)


def _text(series: pd.Series) -> pd.Series:
    """Stripped text in the default text dtype; blank or whitespace-only values become NaN."""
    if isinstance(series.dtype, pd.StringDtype) and series.dtype.storage == "pyarrow":
        out = series.str.strip()  # Arrow strips in bulk; factorizing first would only add work
        blank = _flags(out == "")
        return out.mask(blank) if blank.any() else out
    codes, u = _factorized_text(series)  # Python-object strings: strip each distinct value once
    return _take(u, codes, series.index)


def _factorized(series: pd.Series) -> tuple[np.ndarray, pd.Series]:
    """``(codes, uniques)`` with the distinct values as text (default text dtype); code -1 marks a missing cell.

    Ids, amounts and currency codes repeat heavily, so string work done on the
    uniques and mapped back with :func:`_take` is much cheaper than per row.
    """
    codes, uniques = pd.factorize(series)
    u = pd.Series(uniques)
    if not (u.dtype == _TEXT_DTYPE and _is_text(u)):
        u = _stringify(u)
    return codes, u


def _take(uniques: pd.Series, codes: np.ndarray, index) -> pd.Series:
    """Row values from per-unique values (code -1 gives a missing value)."""
    if len(uniques) == 0:
        return pd.Series(np.nan, index=index, dtype=object).astype(_TEXT_DTYPE)
    return pd.Series(uniques.array.take(codes, allow_fill=True), index=index)


def _factorized_text(series: pd.Series, *, missing_tokens: bool = False) -> tuple[np.ndarray, pd.Series]:
    """Like :func:`_factorized`, with values stripped and blank or whitespace-only cells counted as missing."""
    codes, u = _factorized(series)
    stripped = u.str.strip()
    blank = _flags(stripped == "")
    if missing_tokens:
        blank = blank | stripped.isin(_MISSING_TOKENS).to_numpy()
    new_codes, clean = pd.factorize(stripped.mask(blank) if blank.any() else stripped)
    return np.append(new_codes, -1)[codes], pd.Series(clean, dtype=u.dtype)


def _clean_text(series: pd.Series, lower: bool = False) -> pd.Series:
    """Strip whitespace; empty strings become missing (NaN)."""
    codes, u = _factorized_text(series)
    return _take(u.str.lower() if lower else u, codes, series.index)


def _examples(values, limit: int = 3) -> str:
    return ", ".join(repr(str(v)) for v in list(values)[:limit])


# ---------------------------------------------------------------------------
# Numbers
# ---------------------------------------------------------------------------

_NUM_JUNK = r"[$€£¥₩₹₽₺₫₱฿₪₦₴¢\s\u00a0\u202f'’]"
_NUM_PLAIN = r"(?:-?\d+(?:\.\d+)?(?:[eE][+-]?\d+)?)"
_NUM_INT = r"(?:-?\d+)"
_NUM_DOT3 = r"(?:-?[1-9]\d{0,2}\.\d{3})"
_NUM_COMMA3 = r"(?:-?[1-9]\d{0,2},\d{3})"
_NUM_DOT_DEC = r"(?:-?\d*\.\d+)"
_NUM_COMMA_DEC = r"(?:-?\d*,\d+)"
_NUM_US_GROUPED = r"(?:-?[1-9]\d{0,2}(?:,\d{3})+\.\d*|-?[1-9]\d{0,2}(?:,\d{3}){2,})"
_NUM_EU_GROUPED = r"(?:-?[1-9]\d{0,2}(?:\.\d{3})+,\d*|-?[1-9]\d{0,2}(?:\.\d{3}){2,})"
_NUM_SCI = r"(?:-?\d+(?:\.\d+)?[eE][+-]?\d+)"


@dataclass
class _Numbers:
    """Result of parsing one column as numbers."""

    values: pd.Series
    n_missing: int = 0  # blank cells
    n_bad: int = 0  # present but unreadable
    bad_examples: list[str] = field(default_factory=list)
    note: tuple[str, str] | None = None  # (warning type, message) about how the column was read


def _codes_to_values(values_u: np.ndarray, codes: np.ndarray, index, keep_int: bool) -> pd.Series:
    if keep_int and values_u.dtype.kind in "iu" and not (codes < 0).any():
        return pd.Series(values_u[codes], index=index)
    floats = np.append(values_u.astype(float), np.nan)  # code -1 picks the trailing NaN
    return pd.Series(floats[codes], index=index)


def _parse_numbers(series: pd.Series, column: str = "value", integers: bool = False, decimals: int = 2) -> _Numbers:
    """Parse a column of numbers written as text, deciding the separators for the whole column.

    Currency symbols, ISO codes, spaces, accounting negatives ``(12.50)`` and
    trailing minus signs are accepted. The decimal separator is decided per
    column, never per value: a value such as ``12.50`` or ``1,234.50`` only
    fits a decimal point, ``12,50`` or ``1.234,50`` only a decimal comma.

    * only decimal-point evidence (or none needed): read as written;
    * only decimal-comma evidence: the whole column is read European style,
      with a note;
    * both: read with decimal points, the other values are unreadable, note;
    * no evidence but values such as ``1.234`` / ``1,234`` that fit both: a
      single separator followed by three digits is read as a thousands
      separator (``1.234`` -> 1234), with a note saying so. In a currency
      without decimals (or a ¥ / ₩ / ₫ sign in the values), that is the
      only possible reading. For a three-decimal currency, prefer the decimal
      reading unless other values establish the separator convention.

    With ``integers`` a column of whole numbers without gaps stays int64.
    """
    if pd.api.types.is_bool_dtype(series.dtype):
        return _Numbers(series.astype(float))
    if pd.api.types.is_numeric_dtype(series.dtype):
        return _Numbers(series, n_missing=int(series.isna().sum()))
    codes, u = _factorized_text(series, missing_tokens=True)
    n_missing = int((codes < 0).sum())
    if len(u) == 0:
        return _Numbers(pd.Series(np.nan, index=series.index, dtype=float), n_missing=n_missing)

    def fm(values: pd.Series, pattern: str) -> np.ndarray:
        return _flags(values.str.fullmatch(pattern))

    # Fast path: plain numbers with no value that could be a thousands-dot number.
    if fm(u, _NUM_PLAIN).all() and (decimals == 3 or not fm(u, _NUM_DOT3).any()):
        values_u = pd.to_numeric(u).to_numpy()
        return _Numbers(_codes_to_values(values_u, codes, series.index, integers), n_missing=n_missing)

    c = u.str.replace(_NUM_JUNK, "", regex=True)
    c = c.str.replace(r"^[A-Za-z]{3}([-(\d.,])", r"\1", regex=True)
    c = c.str.replace(r"([\d.,)])[A-Za-z]{3}$", r"\1", regex=True)
    c = c.str.replace(r"^\((.+)\)$", r"-\1", regex=True)
    c = c.str.replace(r"^\+", "", regex=True)
    c = c.str.replace(r"^([\d.,]+)-$", r"-\1", regex=True)

    is_int = fm(c, _NUM_INT)
    dot3 = fm(c, _NUM_DOT3)
    comma3 = fm(c, _NUM_COMMA3)
    sci = fm(c, _NUM_SCI)
    us_only = (fm(c, _NUM_DOT_DEC) & ~dot3) | fm(c, _NUM_US_GROUPED)
    eu_only = (fm(c, _NUM_COMMA_DEC) & ~comma3) | fm(c, _NUM_EU_GROUPED)
    us_ok = is_int | sci | dot3 | comma3 | us_only
    eu_ok = is_int | dot3 | comma3 | eu_only

    weights = np.bincount(codes[codes >= 0], minlength=len(u))  # rows per unique value

    def rows(mask: np.ndarray) -> int:
        return int(weights[mask].sum())

    def first(mask: np.ndarray) -> str:
        return str(u[mask].iloc[0])

    def plain(mask: np.ndarray, separator: str) -> str:
        return str(c[mask].iloc[0]).replace(separator, "")

    note = None
    if us_only.any() and eu_only.any():
        reading = "us"
        note = (
            "mixed_number_formats",
            f"Column '{column}' mixes decimal points (e.g. '{first(us_only)}') and decimal commas "
            f"(e.g. '{first(eu_only)}'). It was read with decimal points; the {rows(eu_only & ~us_ok):,} values "
            "written with a decimal comma could not be read.",
        )
    elif eu_only.any():
        reading = "eu"
        note = (
            "decimal_comma_numbers",
            f"Column '{column}' is written in European number format (e.g. '{first(eu_only)}'): the whole column "
            "was read with ',' as the decimal separator and '.' as the thousands separator.",
        )
    elif us_only.any():
        reading = "us"
    elif (dot3.any() or comma3.any()) and (
        decimals == 0 or _flags(u.str.contains("|".join(_ZERO_DECIMAL_SYMBOLS), regex=True)).any()
    ):
        reading = "grouped"  # no decimals in this currency: every separator groups thousands
    elif decimals == 3:
        reading = "eu" if comma3.any() and not dot3.any() else "us"
    elif dot3.any() and not comma3.any():
        reading = "eu"
        example = first(dot3)
        note = (
            "ambiguous_number_format",
            f"Column '{column}' has {rows(dot3):,} values such as '{example}' that could be a decimal number or a "
            f"whole number with a thousands separator, and no value in the column settles it. They were read with "
            f"'.' as a thousands separator ('{example}' = {plain(dot3, '.')}); if the dots are decimal "
            "points, these values are 1,000 times too large.",
        )
    elif comma3.any() and not dot3.any():
        reading = "us"
        example = first(comma3)
        note = (
            "ambiguous_number_format",
            f"Column '{column}' has {rows(comma3):,} values such as '{example}' that could be a whole number with a "
            f"thousands separator or a decimal number with a decimal comma, and no value in the column settles it. "
            f"They were read with ',' as a thousands separator ('{example}' = {plain(comma3, ',')}); if the "
            "commas are decimal commas, these values are 1,000 times too large.",
        )
    elif dot3.any() and comma3.any():
        reading = "us"
        note = (
            "ambiguous_number_format",
            f"Column '{column}' has values such as '{first(dot3)}' and '{first(comma3)}' and no value settles which "
            "separator is the decimal one. They were read with '.' as the decimal point and ',' as the thousands "
            "separator.",
        )
    else:
        reading = "us"

    if reading == "us":
        ok = us_ok
        normalised = c.str.replace(",", "", regex=False)
    elif reading == "grouped":
        ok = is_int | dot3 | comma3 | fm(c, _NUM_US_GROUPED) | fm(c, _NUM_EU_GROUPED)
        normalised = c.str.replace(r"[.,]", "", regex=True)
    else:
        ok = eu_ok
        normalised = c.str.replace(".", "", regex=False).str.replace(",", ".", regex=False)
    values_u = pd.to_numeric(normalised.where(ok), errors="coerce")
    bad_u = values_u.isna().to_numpy()
    values = _codes_to_values(values_u.to_numpy(), codes, series.index, integers)
    return _Numbers(
        values,
        n_missing=n_missing,
        n_bad=rows(bad_u),
        bad_examples=[str(v) for v in u[bad_u].head(3)],
        note=note,
    )


def _apply_number_note(parsed: _Numbers, warnings: list[dict]) -> None:
    if parsed.note is not None:
        _add_warning(warnings, *parsed.note)


# ---------------------------------------------------------------------------
# Dates
# ---------------------------------------------------------------------------

# A UTC designator or offset after a time of day, e.g. "2025-01-13 23:30:00 -0500",
# "2025-01-13T23:30:00Z", "...+09:00". The time-of-day anchor keeps "13-01-2025"
# (ends in "-2025") from matching.
_ZONE_AT_END = r"(?i)\d:\d{2}(?::\d{2}(?:[.,]\d+)?)?\s*(?:z|utc|gmt|[+-]\d{2}(?::?\d{2})?)$"
_ZONE_SPLIT = r"(?i)^(.*\d:\d{2}(?::\d{2}(?:[.,]\d+)?)?)\s*(z|utc|gmt|[+-]\d{2}(?::?\d{2})?)$"
# Numeric dates with the day and month first in either order: 05/01/2025, 5.1.25 7:45, 13-01-2025.
_DMY = r"^(\d{1,2})[/.\-](\d{1,2})[/.\-](\d{4}|\d{2})(?:[ T,]+(.+))?$"
# Year-first dates with dots, which pandas' ISO parser does not take: 2025.01.31.
_YMD_DOTS = r"^(\d{4})\.(\d{1,2})\.(\d{1,2})(?:[ T]+(.+))?$"

_DATE_ORDER_ALIASES = {
    "auto": None,
    "dayfirst": "dayfirst",
    "dmy": "dayfirst",
    "ddmmyyyy": "dayfirst",
    "monthfirst": "monthfirst",
    "mdy": "monthfirst",
    "mmddyyyy": "monthfirst",
}
_EARLIEST_PLAUSIBLE_DATE = pd.Timestamp("1990-01-01")
_DATETIME_DTYPE = pd.to_datetime(pd.Series(["2025-01-31 12:00:00"])).dtype


def _check_date_format(value: str | None) -> str | None:
    """Normalise the ``date_format`` argument: None, "dayfirst", "monthfirst" or a strptime pattern."""
    if value is None:
        return None
    text = str(value).strip()
    if "%" in text:
        return text
    key = re.sub(r"[\s_\-/.]", "", text.lower())
    if key in _DATE_ORDER_ALIASES:
        return _DATE_ORDER_ALIASES[key]
    raise ValueError(
        f"Unknown date_format {value!r}: use 'dayfirst', 'monthfirst', 'auto', or a strptime pattern such as "
        "'%d/%m/%Y %H:%M'."
    )


def _check_timezone(value: str | None) -> str | None:
    if value is None or not str(value).strip():
        return None
    name = str(value).strip()
    try:
        pd.Timestamp("2000-01-01", tz=name)
    except Exception as exc:  # noqa: BLE001 - pandas raises several types for unknown zones
        raise ValueError(
            f"Unknown time zone {value!r}: use an IANA name such as 'America/New_York' or 'Europe/Berlin'."
        ) from exc
    return name


def _latest_plausible_date() -> pd.Timestamp:
    return pd.Timestamp(year=pd.Timestamp.now().year + 1, month=12, day=31, hour=23, minute=59, second=59)


def _is_utc(tz) -> bool:
    try:
        winter = pd.Timestamp("2021-01-15", tz=tz).utcoffset()
        summer = pd.Timestamp("2021-07-15", tz=tz).utcoffset()
    except Exception:  # noqa: BLE001
        return False
    return winter == summer == pd.Timedelta(0)


def _offset_minutes(zone: str) -> float:
    zone = zone.strip().upper()
    if zone in ("Z", "UTC", "GMT"):
        return 0.0
    sign = -1.0 if zone.startswith("-") else 1.0
    digits = zone[1:].replace(":", "")
    return sign * (int(digits[:2]) * 60 + int(digits[2:4] or 0))


def _utc_note(n: int, total: int, column: str, example: str) -> dict:
    return {
        "type": "timestamps_in_utc",
        "message": (
            f"{n:,} of {total:,} order timestamps in '{column}' are in UTC (e.g. '{example}'). Dates were taken from "
            "the UTC clock, so orders placed in the store's evening (west of UTC) or early morning (east of UTC) can "
            "fall on a different day, or month, than the store's local day. If the store is not on UTC, reload with "
            "timezone='<store time zone>' (e.g. 'America/New_York') to convert before taking the date."
        ),
    }


def _zone_notes(n_zoned: int, n_unzoned: int, timezone: str, column: str) -> list[dict]:
    notes = []
    if n_zoned:
        notes.append(
            {
                "type": "timezone_converted",
                "message": f"{n_zoned:,} order timestamps in '{column}' carried a time zone or UTC offset and were "
                f"converted to {timezone} before taking the date.",
            }
        )
    if n_unzoned:
        notes.append(
            {
                "type": "timezone_not_applied",
                "message": f"timezone='{timezone}' was not applied to {n_unzoned:,} order timestamps in '{column}' "
                "that carry no time zone or UTC offset; they were taken as already in store-local time.",
            }
        )
    return notes


def _aware_to_local(values: pd.Series, timezone: str | None, column: str) -> tuple[pd.Series, list[dict]]:
    """Datetimes (possibly tz-aware) to naive store-local wall-clock times."""
    tz = values.dt.tz
    present = int(values.notna().sum())
    if tz is None:
        return values, (_zone_notes(0, present, timezone, column) if timezone else [])
    if timezone:
        return values.dt.tz_convert(timezone).dt.tz_localize(None), _zone_notes(present, 0, timezone, column)
    notes = []
    if _is_utc(tz) and present:
        example = str(values.dropna().iloc[0])
        notes.append(_utc_note(present, present, column, example))
    return values.dt.tz_localize(None), notes


def _numeric_dates(series: pd.Series, column: str) -> pd.Series:
    """Numbers as dates: only YYYYMMDD values (20250131), never epoch counts."""
    values = series.astype(float)
    present = values.notna()
    out = pd.Series(pd.NaT, index=series.index, dtype="datetime64[ns]")
    if not present.any():
        return out
    v = values[present]
    yyyymmdd = (v % 1 == 0) & v.between(19000101, 22001231)
    if yyyymmdd.mean() < 0.5:
        examples = _examples(v[~yyyymmdd].map(lambda x: f"{x:.0f}" if x % 1 == 0 else f"{x}").unique())
        raise ValueError(
            f"The order date column '{column}' holds numbers (e.g. {examples}), not dates. Numbers are not read as "
            "dates because they could be timestamps in seconds, milliseconds or nanoseconds; write the dates as "
            "2025-01-31 or 20250131."
        )
    text = v[yyyymmdd].astype("int64").astype(str)
    out.loc[text.index] = pd.to_datetime(text, format="%Y%m%d", errors="coerce")
    return out


def _decide_day_month(
    first: pd.Series, second: pd.Series, raw: pd.Series, date_format: str | None, column: str, notes: list[dict]
) -> str:
    """ "dayfirst" or "monthfirst" for the whole column (see module docstring)."""
    day_only = ((first > 12) & (first <= 31)).to_numpy()
    month_only = ((second > 12) & (second <= 31)).to_numpy()
    if date_format in ("dayfirst", "monthfirst"):
        contradicting = month_only if date_format == "dayfirst" else day_only
        if contradicting.any():
            raise ValueError(
                f"date_format='{date_format}' does not fit {int(contradicting.sum()):,} order dates in '{column}' "
                f"such as {_examples(raw[contradicting].unique())}."
            )
        return date_format
    if day_only.any() and month_only.any():
        raise ValueError(
            f"Order dates in '{column}' contradict each other: {_examples(raw[day_only].unique(), 2)} can only be "
            f"day-first, but {_examples(raw[month_only].unique(), 2)} can only be month-first, so the column cannot "
            "be read one way. Fix the file, or state the format with date_format (e.g. '%d/%m/%Y')."
        )
    if day_only.any():
        return "dayfirst"
    if month_only.any():
        return "monthfirst"
    ambiguous = ((first != second) & (first <= 12) & (second <= 12)).to_numpy()
    if ambiguous.any():
        i = int(np.flatnonzero(ambiguous)[0])
        a, b = int(first.iloc[i]), int(second.iloc[i])
        example = str(raw.iloc[i])
        day_first = pd.Timestamp(2000, b, a).strftime("%B")
        month_first = pd.Timestamp(2000, a, b).strftime("%B")
        notes.append(
            {
                "type": "ambiguous_date_format",
                "message": (
                    f"{int(ambiguous.sum()):,} order dates in '{column}' such as '{example}' can be read day-first "
                    f"({a} {day_first}) or month-first ({b} {month_first}), and no date in the column settles it. "
                    "They were read month-first (MM/DD/YYYY), the default. If the file writes dates day-first, "
                    "reload with date_format='dayfirst'."
                ),
            }
        )
    return "monthfirst"


def _parse_wall_clock(wall: pd.Series, date_format: str | None, column: str, notes: list[dict]) -> pd.Series:
    """Parse naive date/time text, deciding day/month order for the whole column."""
    with _stdlib_warnings.catch_warnings():
        _stdlib_warnings.simplefilter("ignore", UserWarning)
        if date_format is not None and "%" in date_format:
            return pd.to_datetime(wall, format=date_format, errors="coerce")
        try:
            out = pd.to_datetime(wall, format="ISO8601", errors="coerce")
        except (ValueError, TypeError):
            out = pd.to_datetime(wall, format="ISO8601", errors="coerce", utc=True).dt.tz_localize(None)
        rest = out.isna().to_numpy() & wall.notna().to_numpy()
        if not rest.any():
            return out
        out = out.copy()
        sub = wall[rest]

        def fill(index, values) -> None:
            values = pd.Series(values, index=index)
            good = values.notna()
            if good.any():
                out.loc[index[good.to_numpy()]] = values[good]

        # YYYYMMDD written by a float column: "20250105.0"
        m8 = _flags(sub.str.fullmatch(r"\d{8}\.0+"))
        if m8.any():
            fill(sub.index[m8], pd.to_datetime(sub[m8].str.slice(0, 8), format="%Y%m%d", errors="coerce"))

        # Year-first with dots: 2025.01.31
        ymd = sub.str.extract(_YMD_DOTS)
        is_ymd = ymd[0].notna().to_numpy()
        if is_ymd.any():
            p = ymd[is_ymd]
            iso = p[0] + "-" + p[1].str.zfill(2) + "-" + p[2].str.zfill(2) + (" " + p[3]).fillna("")
            fill(p.index, pd.to_datetime(iso, format="ISO8601", errors="coerce"))

        # Day and month first, in an order decided for the whole column.
        order = date_format
        parts = sub.str.extract(_DMY)
        is_dmy = parts[0].notna().to_numpy()
        if is_dmy.any():
            p = parts[is_dmy]
            first, second = p[0].astype(int), p[1].astype(int)
            order = _decide_day_month(first, second, sub[is_dmy], date_format, column, notes)
            day, month = (p[0], p[1]) if order == "dayfirst" else (p[1], p[0])
            year = p[2].astype(int)
            year = year.where(p[2].str.len() == 4, np.where(year < 69, 2000 + year, 1900 + year))
            date_text = year.astype(str) + "-" + month.str.zfill(2) + "-" + day.str.zfill(2)
            time_text = p[3]
            parsed = pd.to_datetime(date_text + (" " + time_text).fillna(""), format="ISO8601", errors="coerce")
            ampm = parsed.isna() & _flags(time_text.str.contains(r"(?i)[ap]\.?m\.?$"))
            if ampm.any():
                retry = date_text[ampm] + " " + time_text[ampm].str.upper().str.replace(".", "", regex=False)
                with_seconds = pd.to_datetime(retry, format="%Y-%m-%d %I:%M:%S %p", errors="coerce")
                without = pd.to_datetime(retry, format="%Y-%m-%d %I:%M %p", errors="coerce")
                parsed = parsed.copy()
                parsed.loc[retry.index] = with_seconds.fillna(without)
            fill(p.index, parsed)

        # Month names ("5 Jan 2025", "Jan 5, 2025"); digits-only leftovers stay unreadable.
        left = out.loc[sub.index].isna().to_numpy() & _flags(sub.str.contains(r"[A-Za-z]{3}"))
        if left.any():
            named = sub[left]
            dayfirst = order == "dayfirst"
            parsed = pd.to_datetime(named, errors="coerce", dayfirst=dayfirst)
            missing = parsed.isna().to_numpy()
            if missing.any():
                parsed = parsed.copy()
                parsed.loc[named.index[missing]] = pd.to_datetime(
                    named[missing], format="mixed", errors="coerce", dayfirst=dayfirst
                )
            fill(named.index, parsed)
        return out


def _parse_datetimes(
    series: pd.Series, *, date_format: str | None = None, timezone: str | None = None, column: str = "order_date"
) -> tuple[pd.Series, list[dict]]:
    """Parse *series* to naive store-local datetimes; returns ``(values, notes)``.

    An order placed at 23:30 store time belongs to that calendar day, so UTC
    offsets are dropped, not applied (converting to UTC would move evening
    orders into the next day), unless *timezone* names the store's zone: then
    zoned values are converted to it first. Values in UTC are reported.
    Unparseable values become ``NaT``. Raises ``ValueError`` when the column
    cannot be read one way (see ``_decide_day_month``) or holds numbers that
    are not YYYYMMDD dates.
    """
    if pd.api.types.is_datetime64_any_dtype(series.dtype):
        return _aware_to_local(series, timezone, column)
    if pd.api.types.is_numeric_dtype(series.dtype) and not pd.api.types.is_bool_dtype(series.dtype):
        return _numeric_dates(series, column), []
    if isinstance(series.dtype, pd.StringDtype) and series.dtype.storage == "pyarrow":
        text = _text(series)  # Arrow parses in bulk
        text = text.mask(text.isin(_MISSING_TOKENS))
        codes, distinct = np.arange(len(text)), text
    else:
        # Python-object strings: parse each distinct value once (the lines of an order share a timestamp).
        codes, distinct = _factorized_text(series, missing_tokens=True)
        text = None
    if date_format is None and len(distinct):
        # Fast path: the whole column is ISO 8601 (with at most one UTC offset).
        try:
            with _stdlib_warnings.catch_warnings():
                _stdlib_warnings.simplefilter("ignore", UserWarning)
                _stdlib_warnings.simplefilter("ignore", FutureWarning)  # pandas 2: mixed offsets
                parsed = pd.to_datetime(distinct, format="ISO8601")
        except (ValueError, TypeError, OverflowError):
            parsed = None
        # pandas 2 returns an object column for mixed offsets instead of raising.
        if parsed is not None and pd.api.types.is_datetime64_any_dtype(parsed.dtype):
            if text is None:
                parsed = pd.Series(parsed.array.take(codes, allow_fill=True), index=series.index)
            return _aware_to_local(parsed, timezone, column)
    if text is None:
        text = _take(distinct, codes, series.index)

    notes: list[dict] = []
    has_zone = _flags(text.str.contains(_ZONE_AT_END, regex=True))
    wall = text
    offsets = None
    if has_zone.any():
        wall = text.where(~has_zone, text.str.replace(_ZONE_SPLIT, r"\1", regex=True))
        zones = text.str.replace(_ZONE_SPLIT, r"\2", regex=True).where(has_zone)
        zone_codes, zone_values = pd.factorize(zones)
        minutes = np.append(np.array([_offset_minutes(str(z)) for z in zone_values], dtype=float), np.nan)
        offsets = minutes[zone_codes]
    parsed = _parse_wall_clock(wall, date_format, column, notes)
    readable = parsed.notna().to_numpy()
    if offsets is not None:
        zoned = has_zone & readable
        if timezone:
            utc = parsed[zoned] - pd.to_timedelta(offsets[zoned], unit="m")
            local = utc.dt.tz_localize("UTC").dt.tz_convert(timezone).dt.tz_localize(None)
            parsed = parsed.copy()
            parsed.loc[local.index] = local
            notes.extend(_zone_notes(int(zoned.sum()), int((~has_zone & readable).sum()), timezone, column))
        else:
            in_utc = zoned & (offsets == 0)
            if in_utc.any():
                example = str(text[in_utc].iloc[0])
                notes.append(_utc_note(int(in_utc.sum()), int(readable.sum()), column, example))
    elif timezone:
        notes.extend(_zone_notes(0, int(readable.sum()), timezone, column))
    return parsed, notes


def _parse_local_datetime(series: pd.Series) -> pd.Series:
    """Parse *series* to naive datetimes, keeping the wall-clock time as written (no notes)."""
    return _parse_datetimes(series)[0]


def _parse_order_dates(
    df: pd.DataFrame,
    warnings: list[dict],
    *,
    date_format: str | None = None,
    timezone: str | None = None,
    column: str = "order_date",
    currency: str | None = None,
) -> pd.DataFrame:
    """Parse ``order_date`` in place; drop rows whose date is unreadable or implausible.

    A date before 1990 or after the end of next year is a placeholder, a typo
    or a misread column (e.g. numbers read as epoch nanoseconds land on
    1970-01-01): such rows are dropped with a warning, and when they are most
    of the file loading stops.
    """
    if "order_date" not in df.columns:
        return df
    raw = df["order_date"]
    parsed, notes = _parse_datetimes(raw, date_format=date_format, timezone=timezone, column=column)
    warnings.extend(notes)
    bad = parsed.isna().to_numpy()
    if bad.all() and len(df):
        raise ValueError("Could not parse any order dates — check the date column")

    def revenue(mask: np.ndarray) -> str:
        if "amount" not in df.columns:
            return ""
        return f", revenue {_fmt_money(float(df.loc[mask, 'amount'].sum()), currency)}"

    if bad.any():
        examples = [str(v) for v in raw[bad].dropna().unique()[:3]]
        detail = f" (e.g. {', '.join(examples)})" if examples else " (blank)"
        _add_warning(
            warnings,
            "rows_dropped_missing_date",
            f"Dropped {int(bad.sum()):,} of {len(df):,} rows with a missing or unreadable order date{detail}"
            f"{revenue(bad)}.",
        )
    latest = _latest_plausible_date()
    implausible = ~bad & ((parsed < _EARLIEST_PLAUSIBLE_DATE) | (parsed > latest)).to_numpy()
    if implausible.any():
        n_bad, n_dated = int(implausible.sum()), int((~bad).sum())
        pairs = list(zip(raw[implausible].astype(str), parsed[implausible].dt.date.astype(str), strict=False))[:3]
        example = ", ".join(f"'{r}' read as {p}" for r, p in pairs)
        window = f"{_EARLIEST_PLAUSIBLE_DATE.date()} to {latest.date()}"
        if 2 * n_bad > n_dated:
            raise ValueError(
                f"{n_bad:,} of {n_dated:,} order dates in '{column}' fall outside {window} (e.g. {example}): the date "
                "column was probably misread. Check the column, or state its format with date_format."
            )
        _add_warning(
            warnings,
            "implausible_dates",
            f"Dropped {n_bad:,} of {len(df):,} rows dated outside {window} (e.g. {example}){revenue(implausible)}. "
            "Such dates are placeholders or typos, not order dates.",
        )
    drop = bad | implausible
    if drop.any():
        df, parsed = df.loc[~drop], parsed[~drop]
    # One resolution whatever path parsed the column (pandas' default for parsed text).
    return df.assign(order_date=parsed.astype(_DATETIME_DTYPE))


# ---------------------------------------------------------------------------
# Identifiers, duplicates, missing values, column types
# ---------------------------------------------------------------------------

_ID_COLUMNS = (("order_id", "order id"), ("customer_id", "customer id"), ("sku", "SKU"))


def _normalise_ids(
    df: pd.DataFrame, warnings: list[dict], names: dict[str, str], report_email_case: bool = True
) -> pd.DataFrame:
    """Order ids, customer ids and SKUs as exact text: trimmed, e-mails lower-cased, blank -> missing.

    ``Alice@Example.com`` and ``alice@example.com``, or ``C1`` and ``C1 ``,
    are one customer. Numbers keep every digit (a Parquet integer id becomes
    its decimal text). Every change is counted in an ``ids_normalised``
    warning; with ``report_email_case=False`` (Shopify, whose Email column is
    always compared case-insensitively) lower-casing alone is not reported.
    """
    updates: dict[str, pd.Series] = {}
    changes: list[str] = []
    blanks: list[str] = []
    for col, label in _ID_COLUMNS:
        if col not in df.columns:
            continue
        raw = df[col]
        name = names.get(col, col)
        if pd.api.types.is_float_dtype(raw.dtype) and raw.notna().any() and float(raw.abs().max()) > 2**53:
            _add_warning(
                warnings,
                "id_precision_loss",
                f"Column '{name}' stores {label}s as floating-point numbers above 2^53 "
                f"(e.g. {raw.dropna().iloc[0]:.0f}); digits may already have been lost in the file, which can merge "
                f"different {label}s. Store ids as text.",
            )
        # Work on the distinct values (ids repeat on every line of an order), then map back to rows.
        codes, text = _factorized(raw)
        weights = np.bincount(codes[codes >= 0], minlength=len(text))  # rows per distinct value
        clean = text.str.strip()
        baseline = text  # what a reported change is measured against
        if col == "customer_id":
            email = _flags(clean.str.contains("@", regex=False))
            if email.any():
                clean = clean.where(~email, clean.str.lower())
                if not report_email_case:
                    baseline = text.where(~email, text.str.lower())
        blank = _flags(clean == "")
        missing = blank if col == "sku" else blank | clean.isin(_MISSING_TOKENS).to_numpy()
        if missing.any():
            clean = clean.mask(missing)
        changed = ~missing & _flags(clean != baseline)
        if changed.any():
            i = int(np.flatnonzero(changed)[0])  # codes follow first appearance: this is the first changed row
            what = "trimmed or lower-cased" if col == "customer_id" and report_email_case else "trimmed"
            part = (
                f"{label} ('{name}'): {int(weights[changed].sum()):,} values {what} "
                f"(e.g. {text.iloc[i]!r} -> {clean.iloc[i]!r})"
            )
            merged = int(baseline[~missing].nunique()) - int(clean.nunique())
            if merged > 0:
                part += f", merging {merged:,} ids into others"
            changes.append(part)
        if blank.any():
            blanks.append(f"{label}: {int(weights[blank].sum()):,}")
        updates[col] = _take(clean, codes, df.index)
    if changes or blanks:
        message = ""
        if changes:
            message = (
                "Identifiers were normalised so one order, customer or product is not counted twice: "
                + "; ".join(changes)
                + "."
            )
        if blanks:
            message += f"{' ' if message else ''}Whitespace-only ids were treated as missing ({', '.join(blanks)})."
        _add_warning(warnings, "ids_normalised", message)
    return df.assign(**updates) if updates else df


def _exact_duplicate_rows(df: pd.DataFrame, hints: tuple[np.ndarray, ...] = ()) -> np.ndarray | None:
    """Rows identical in every column to an earlier row (as read, before any cleaning), or None.

    Candidates are narrowed on integer codes, one column at a time, starting
    with the order id and any *hints* (cheap arrays aligned with *df*, such as
    parsed amounts, equal whenever the raw cells are equal); every raw column
    then confirms the remaining few.
    """
    if "order_id" not in df.columns or len(df) < 2:
        return None
    try:
        key, _ = pd.factorize(df["order_id"])
        candidates = np.arange(len(df))
        steps = [*hints, *(c for c in df.columns if c != "order_id"), None]
        for step in steps:
            repeated = pd.Series(key).duplicated(keep=False).to_numpy()
            candidates, key = candidates[repeated], key[repeated]
            if not len(candidates) or step is None:
                break
            values = df[step].iloc[candidates] if isinstance(step, str) else np.asarray(step)[candidates]
            codes, uniques = pd.factorize(values)
            key, _ = pd.factorize(key.astype(np.int64) * (len(uniques) + 2) + codes + 1)
    except TypeError:  # unhashable cells (e.g. lists in a Parquet column)
        return None
    if not len(candidates):
        return None
    copies = pd.Series(key).duplicated(keep="first").to_numpy()
    out = np.zeros(len(df), dtype=bool)
    out[candidates[copies]] = True
    return out


def _drop_rows_without_order_id(
    df: pd.DataFrame,
    warnings: list[dict],
    id_name: str,
    value: pd.Series | None,
    value_label: str,
    currency: str | None,
) -> pd.DataFrame:
    """Rows without an order id cannot be attributed to an order: drop them, or stop if they are most rows."""
    missing = df["order_id"].isna().to_numpy()
    n_missing = int(missing.sum())
    if not n_missing:
        return df
    total = len(df)
    if 2 * n_missing > total:
        raise ValueError(
            f"{n_missing:,} of {total:,} rows have no order id in column '{id_name}', so they cannot be grouped into "
            f"orders. Check that '{id_name}' is the order id column, or fill it in."
        )
    worth = ""
    if value is not None:
        worth = f", {value_label} {_fmt_money(float(value[missing].sum()), currency)}"
    _add_warning(
        warnings,
        "rows_dropped_missing_order_id",
        f"Dropped {n_missing:,} of {total:,} rows with no order id in '{id_name}'{worth}: they cannot be attributed "
        "to an order, so they are not counted in revenue, orders or customers.",
    )
    return df.loc[~missing]


def _restore_types(df: pd.DataFrame, keep: set[str]) -> pd.DataFrame:
    """Give text columns the loader does not interpret the types pandas would have inferred.

    Whole numbers become int64, other numbers float64, true/false columns
    bool. Columns that look like identifiers (a leading zero such as ``007``,
    or more than 15 digits) stay text so no digit is lost.
    """
    updates: dict[str, pd.Series] = {}
    for col in df.columns:
        if col in keep:
            continue
        s = df[col]
        if not _is_text(s):
            continue
        present = s.notna()
        if not present.any():
            updates[col] = pd.Series(np.nan, index=s.index, dtype=float)
            continue
        lowered = s[present].str.strip().str.lower()
        if present.all() and lowered.isin(["true", "false"]).all():
            updates[col] = s.str.strip().str.lower() == "true"
            continue
        stripped = s.str.strip()
        if not _flags(stripped.str.fullmatch(_NUM_PLAIN)).sum() == int(present.sum()):
            continue
        # Identifiers: a leading zero, or a whole number too long for a float to hold exactly.
        if _flags(stripped.str.match(r"-?0\d")).any() or _flags(stripped.str.fullmatch(r"-?\d{16,}")).any():
            continue
        updates[col] = pd.to_numeric(stripped)
    return df.assign(**updates) if updates else df


def _unify_order_dates(df: pd.DataFrame, codes: np.ndarray, warnings: list[dict]) -> pd.DataFrame:
    """Give every line of an order the order's earliest timestamp; warn when an order spanned several days."""
    dates = df["order_date"]
    grouped = dates.groupby(codes, sort=False)
    earliest = grouped.transform("min")
    differs = _flags(earliest != dates) & dates.notna().to_numpy()
    if not differs.any():
        return df
    latest = grouped.transform("max")
    multi_day = (latest.dt.normalize() != earliest.dt.normalize()).to_numpy()
    if multi_day.any():
        n_orders = int(np.unique(codes[multi_day]).size)
        i = int(np.flatnonzero(multi_day)[0])
        example = (
            f"order {df['order_id'].iloc[i]!r}: {earliest.iloc[i]:%Y-%m-%d %H:%M} to {latest.iloc[i]:%Y-%m-%d %H:%M}"
        )
        _add_warning(
            warnings,
            "order_dates_unified",
            f"{n_orders:,} orders have lines dated on different days (e.g. {example}). Every line now carries its "
            "order's earliest timestamp, so each order is counted once, on one day and in one period.",
        )
    return df.assign(order_date=earliest)


def _unify_order_customers(df: pd.DataFrame, warnings: list[dict]) -> pd.DataFrame:
    """Use the first non-missing customer ID on every line of an order."""
    if "customer_id" not in df or not df["order_id"].duplicated().any():
        return df
    customers = df.groupby("order_id", sort=False)["customer_id"]
    conflicts = int(customers.nunique().gt(1).sum())
    if conflicts:
        _add_warning(
            warnings,
            "order_customer_conflict",
            f"{conflicts:,} orders have multiple customer IDs. Every line uses the first non-missing ID in row order.",
        )
    return df.assign(customer_id=customers.transform("first"))


def _negative_order_totals(df: pd.DataFrame, codes: np.ndarray) -> pd.Series:
    totals = df["amount"].groupby(codes, sort=False).transform("sum")
    return totals.round(6).lt(0)


def _validate_adjustments(df: pd.DataFrame, warnings: list[dict], codes: np.ndarray | None = None) -> pd.DataFrame:
    flags = df["is_adjustment"]
    if pd.api.types.is_numeric_dtype(flags):
        missing = flags.isna()
        is_adjustment = flags.isin((1,))
        valid = flags.isin((0, 1))
    else:
        flags = flags.astype("string").str.strip().str.lower()
        missing = flags.isna() | flags.eq("")
        is_adjustment = flags.isin(("true", "yes", "y", "1"))
        valid = is_adjustment | flags.isin(("false", "no", "n", "0"))
    if not (valid | missing).all():
        raise ValueError("is_adjustment must contain true/false, yes/no or 1/0 values.")
    if missing.any():
        if codes is None:
            codes, _ = pd.factorize(df["order_id"])
        is_adjustment = is_adjustment.where(~missing, _negative_order_totals(df, codes))
        _add_warning(
            warnings,
            "missing_adjustment_flags",
            f"{int(missing.sum()):,} rows have blank is_adjustment flags. These rows were classified using "
            "negative order totals.",
        )
    return df.assign(is_adjustment=is_adjustment)


def _mark_adjustments(df: pd.DataFrame, codes: np.ndarray, warnings: list[dict], currency: str | None) -> pd.DataFrame:
    """Add ``is_adjustment``: True on every row of an order id whose amounts sum to less than zero."""
    is_adjustment = _negative_order_totals(df, codes).to_numpy()
    df = df.assign(is_adjustment=is_adjustment)
    if is_adjustment.any():
        docs = np.unique(codes[is_adjustment])
        first_rows = pd.Series(np.arange(len(df))).groupby(codes).first()
        examples = _examples(df["order_id"].iloc[first_rows.loc[docs[:3]].to_numpy()])
        total = float(df.loc[is_adjustment, "amount"].sum())
        _add_warning(
            warnings,
            "adjustment_documents",
            f"{docs.size:,} documents have a negative total (e.g. {examples}), together "
            f"{_fmt_money(total, currency)}: refunds, returns or cancellations recorded under their own id, not "
            "orders. They are marked is_adjustment: their amounts reduce revenue in the period they are dated, but "
            "they are not counted as orders, customers or repeat purchases.",
        )
    negative = (df["amount"] < 0).to_numpy() & ~is_adjustment
    if negative.any():
        _add_warning(
            warnings,
            "negative_amounts",
            f"{int(negative.sum()):,} rows inside orders with a positive total have negative amounts totalling "
            f"{_fmt_money(float(df.loc[negative, 'amount'].sum()), currency)} (returned items, credits or discount "
            "lines); they reduce revenue in the period they are dated.",
        )
    return df


def _find_currency_column(df: pd.DataFrame) -> str | None:
    lower_to_actual = {str(c).strip().lower(): c for c in df.columns}
    for name in _CURRENCY_COLUMN_NAMES:
        if name in lower_to_actual:
            return lower_to_actual[name]
    return None


def _currency_codes(series: pd.Series) -> pd.Series:
    codes = _text(series)
    codes = codes.mask(codes.isin(_MISSING_TOKENS)).str.upper()
    return codes.where(_flags(codes.str.fullmatch(r"[A-Z]{3}")))


def _peek_currency(df: pd.DataFrame) -> str | None:
    """The single currency in the file, for formatting messages before ``_resolve_currency``."""
    if "currency" not in df.columns:
        return None
    present = _currency_codes(df["currency"]).dropna().unique()
    return str(present[0]) if len(present) == 1 else None


def _resolve_currency(df: pd.DataFrame, warnings: list[dict]) -> tuple[pd.DataFrame, str | None]:
    """Read the currency from the data. Returns ``(df, code | "mixed" | None)``.

    Only 3-letter codes count; anything else in the column is ignored. With
    several currencies the amounts are left untouched (summing them is
    meaningless) and a warning carries the per-currency breakdown.
    """
    if "currency" not in df.columns:
        return df, None
    codes = _currency_codes(df["currency"])
    df = df.assign(currency=codes.astype(object).where(codes.notna(), np.nan))
    present = sorted(codes.dropna().unique())
    if not present:
        return df, None
    if len(present) == 1:
        return df, present[0]
    _add_warning(warnings, "mixed_currency", str(MixedCurrencyError(_currency_breakdown(df))))
    return df, "mixed"


def _currency_breakdown(orders: pd.DataFrame) -> list[dict]:
    if orders.empty or "currency" not in orders:
        return []
    sale_id = orders["order_id"].mask(adjustment_mask(orders))
    grouped = (
        orders.assign(_sale_id=sale_id)
        .groupby("currency", dropna=False, sort=True)
        .agg(rows=("order_id", "size"), orders=("_sale_id", "nunique"), amount=("amount", "sum"))
    )
    return [
        {
            "currency": str(code) if pd.notna(code) else None,
            "rows": int(row.rows),
            "orders": int(row.orders),
            "amount": round(float(row.amount), currency_decimals(code)),
        }
        for code, row in grouped.iterrows()
    ]


class MixedCurrencyError(ValueError):
    def __init__(self, currencies: list[dict]):
        self.currencies = currencies
        parts = []
        for row in currencies:
            code = row["currency"] or "Unknown"
            if row["amount"] is None:
                parts.append(f"{code} ({row['rows']:,} source rows): amount and orders unavailable ({row['reason']})")
            else:
                amount = f"{row['amount']:,.{currency_decimals(code)}f}"
                parts.append(f"{code} {amount} ({row['orders']:,} orders) from {row['rows']:,} usable rows")
        detail = " " + "; ".join(parts) + "." if parts else ""
        super().__init__(f"The file holds several currencies.{detail} Use --only-currency CODE to analyse one.")


def require_single_currency(orders: pd.DataFrame) -> None:
    if orders.attrs.get("currency") == "mixed" or ("currency" in orders and orders["currency"].nunique() > 1):
        raise MixedCurrencyError(orders.attrs.get("currency_breakdown") or _currency_breakdown(orders))


def _file_currency_codes(df: pd.DataFrame, fmt: str, column: str) -> pd.Series:
    codes = _currency_codes(df[column])
    if not codes.isna().any() or not codes.notna().any():
        return codes
    names = {str(c).strip().lower(): c for c in df.columns}
    aliases = ("name",) if fmt == "shopify" else _ORDER_COLUMN_ALIASES["order_id"]
    id_column = next((names[alias] for alias in aliases if alias in names), None)
    if id_column is None:
        return codes
    ids = _text(df[id_column])
    ids = ids.mask(ids.isin(_MISSING_TOKENS))
    grouped = codes.groupby(ids, sort=False)
    return codes.fillna(grouped.transform("first").where(grouped.transform("nunique").eq(1)))


# ---------------------------------------------------------------------------
# Loaders
# ---------------------------------------------------------------------------


def _round_allocation(
    raw: pd.Series, target: pd.Series, df: pd.DataFrame, allocated: np.ndarray, scale: int
) -> pd.Series:
    """Allocate whole minor units by largest remainder, breaking ties by line fields."""
    units = np.round(raw * scale)
    if allocated.any():
        keys = df.loc[allocated, "order_id"]
        quota = raw[allocated].abs() * scale
        base = np.floor(quota)
        target_units = np.round(target[allocated].abs() * scale)
        remaining = target_units - base.groupby(keys, sort=False).transform("sum")
        unassigned = remaining.gt(0)
        assigned = base
        if unassigned.any():
            tie_fields = [
                c for c in ("sku", "product_name", "quantity", "item_price", "line_discount", "vendor") if c in df
            ]
            candidates = quota.index[unassigned]
            ranked = (
                df.loc[candidates, tie_fields]
                .assign(_remainder=quota - base)
                .sort_values(["_remainder", *tie_fields], ascending=[False, *([True] * len(tie_fields))], kind="stable")
            )
            rank = ranked.groupby(keys, sort=False).cumcount().reindex(keys.index)
            assigned = base + (rank < remaining)
        units.loc[allocated] = assigned * np.sign(target[allocated])
    return units / scale


def _drop_shopify_duplicate_rows(df: pd.DataFrame, copies: np.ndarray, warnings: list[dict]) -> pd.DataFrame:
    """Drop rows that exactly repeat an earlier row of a Shopify export, unless the Subtotal shows they are real.

    A repeated first row of an order (the one carrying Subtotal, Total,
    Financial Status) is always an export artefact: Shopify writes order-level
    fields once per order. A repeated line-item row can be a real second line
    of the same product (e.g. with different line properties, which the export
    omits); it is kept when the order's Subtotal adds up only with it, and
    dropped otherwise. Units and discounts would double if artefacts were kept.
    """
    level = [c for c in ("subtotal", "order_total", "financial_status") if c in df.columns]
    first_row_copy = copies & (df[level].notna().any(axis=1).to_numpy() if level else False)
    line_copy = copies & ~first_row_copy
    keep = np.zeros(len(df), dtype=bool)
    if line_copy.any() and {"subtotal", "quantity", "item_price"}.issubset(df.columns):
        kept_rows = ~first_row_copy
        frame = df.loc[kept_rows]
        keys = _text(frame["order_id"])
        line_value = frame["quantity"].fillna(0) * frame["item_price"].fillna(0)
        if "line_discount" in frame.columns:
            line_value = line_value - frame["line_discount"].fillna(0)
        copy_value = line_value.where(line_copy[kept_rows], 0.0)
        grouped = pd.DataFrame({"all": line_value, "copies": copy_value}).groupby(keys, sort=False).sum()
        subtotal = frame.groupby(keys, sort=False)["subtotal"].first()
        discount = (
            frame.groupby(keys, sort=False)["order_discount"].first().fillna(0)
            if "order_discount" in frame.columns
            else 0.0
        )

        def fits(gross: pd.Series) -> pd.Series:
            return ((gross - subtotal).abs() <= 0.011) | ((gross - discount - subtotal).abs() <= 0.011)

        real = fits(grouped["all"]) & ~fits(grouped["all"] - grouped["copies"])
        real_orders = set(real.index[real.to_numpy()])
        keep = line_copy & _text(df["order_id"]).isin(real_orders).to_numpy()
    drop = copies & ~keep
    if drop.any():
        _add_warning(
            warnings,
            "duplicate_rows_dropped",
            f"Dropped {int(drop.sum()):,} rows that exactly repeat an earlier row of the export (every column "
            f"identical; {int(df.loc[drop, 'order_id'].nunique()):,} orders). Shopify writes each line item once, so "
            "repeated rows are an export artefact; keeping them would double those lines' units and discounts.",
        )
    if keep.any():
        _add_warning(
            warnings,
            "duplicate_rows_kept",
            f"Kept {int(keep.sum()):,} line-item rows that exactly repeat another line of the same order "
            f"({int(df.loc[keep, 'order_id'].nunique()):,} orders): the order's Subtotal adds up only with them, so "
            "they are separate lines of the same product, not export duplicates.",
        )
    return df.loc[~drop] if drop.any() else df


def _shopify_status_history(df: pd.DataFrame, date_format: str | None, timezone: str | None) -> list[dict]:
    """Retain the dates and sales of relevant orders before export-time exclusions."""
    cancelled = df["cancelled_at"].notna() if "cancelled_at" in df else False
    refunded = df["refunded_amount"].gt(0) if "refunded_amount" in df else pd.Series(False, index=df.index)
    if "financial_status" in df:
        refunded = refunded | df["financial_status"].str.lower().isin(("refunded", "partially_refunded"))
    if "refunded_at" in df:
        refunded = refunded | df["refunded_at"].notna()
    affected = cancelled | refunded
    if not np.any(affected):
        return []

    affected_rows = df.loc[affected]
    by_order = affected_rows.groupby("order_id", sort=False)
    events = by_order["order_date"].min().dt.strftime("%Y-%m-%d").to_frame()
    events["amount"] = by_order["amount"].sum()
    for column in ("cancelled_at", "refunded_at"):
        if column in affected_rows and affected_rows[column].notna().any():
            try:
                dates, _ = _parse_datetimes(
                    by_order[column].first(), date_format=date_format, timezone=timezone, column=column
                )
            except ValueError:
                # An unparseable optional event date still records an event of unknown timing.
                dates = pd.Series(pd.NaT, index=events.index)
            events[column] = dates.dt.strftime("%Y-%m-%d")
    events["refunded"] = refunded.loc[affected].groupby(affected_rows["order_id"], sort=False).any()
    return events.astype(object).where(events.notna(), None).to_dict("records")


def shopify_historical_status_warning(attrs: dict, start: date, end: date, *, historical: bool) -> dict | None:
    """Report later export-time status and refunds whose dates were not supplied."""
    records = attrs.get("shopify_status_history")
    if not historical or attrs.get("source_format") != "shopify" or not records:
        return None
    events = pd.DataFrame.from_records(records)
    window = events.loc[events["order_date"].between(start.isoformat(), end.isoformat())]
    cutoff = end.isoformat()
    cancelled = window.get("cancelled_at", pd.Series(None, index=window.index, dtype=object))
    refunded_at = window.get("refunded_at", pd.Series(None, index=window.index, dtype=object))
    late_cancel = cancelled.notna() & cancelled.gt(cutoff)
    late_refund = refunded_at.notna() & refunded_at.gt(cutoff)
    later = late_cancel | late_refund
    unknown_refund = window["refunded"] & refunded_at.isna()
    if not (later.any() or unknown_refund.any()):
        return None

    currency = attrs.get("currency")
    amount = round(float(window.loc[later, "amount"].sum()), currency_decimals(currency))
    message = f"The Shopify export reflects order status at export time. Historical range ends {cutoff}."
    if later.any():
        message += (
            f" {int(later.sum()):,} orders in the range had a later cancellation or refund"
            f" ({_fmt_money(amount, currency)} in order sales)."
        )
        if late_cancel.any():
            removed = _fmt_money(float(window.loc[late_cancel, "amount"].sum()), currency)
            message += f" Later cancellations exclude {int(late_cancel.sum()):,} of those orders ({removed})."
    undated_sales = round(float(window.loc[unknown_refund, "amount"].sum()), currency_decimals(currency))
    if unknown_refund.any():
        unknown_sales = _fmt_money(undated_sales, currency)
        message += (
            f" {int(unknown_refund.sum()):,} refunded orders ({unknown_sales} in order sales) have no usable "
            "refund date. The export cannot establish whether their refunds came after the range."
        )
    return {
        "type": "shopify_historical_status",
        "end": cutoff,
        "count": int(later.sum()),
        "amount": amount,
        "undated_refund_count": int(unknown_refund.sum()),
        "undated_refund_order_sales": undated_sales,
        "message": message + " Historical order status is not reconstructed and refunds are not deducted.",
    }


def _normalise_shopify_orders(
    df: pd.DataFrame,
    *,
    date_format: str | None = None,
    timezone: str | None = None,
    declared_currency: str | None = None,
) -> pd.DataFrame:
    """Normalise a Shopify admin order export.

    Shopify writes one row per line item and fills the order-level columns
    (Subtotal, Shipping, Taxes, Total, Discount Amount, Currency, Financial
    Status ...) only on the first row of each order. This function:

    * drops rows that exactly repeat another row (an export artefact that
      would double units and discounts) and reports them, unless the order's
      Subtotal shows a repeated line is a real line item;
    * fills order-level fields down to every row of the order;
    * sets ``amount`` to **net sales after discounts, before tax and
      shipping**: each order's ``Subtotal`` allocated to its line items in
      proportion to ``Lineitem price × Lineitem quantity`` (less any
      ``Lineitem discount``), rounded to the minor unit so line amounts sum exactly
      to the order's Subtotal;
    * sets ``discount`` to the product discount each line absorbed
      (list value − ``amount``, exactly 0 for undiscounted lines). Shipping
      discounts are not in it, because they do not reduce Subtotal;
    * excludes orders that never became a sale — a ``Cancelled at`` date, or
      Financial Status ``voided`` / ``expired`` — and reports them;
    * keeps refunded orders and does **not** deduct refunds: the export has a
      single order-level ``Refunded Amount`` that can include shipping and
      tax and carries no refund date. The refunded total is reported.

    ``shipping``, ``tax`` and ``refunded_amount`` are kept on the first row of
    each order only (0 elsewhere), so column sums stay correct.
    """
    warnings: list[dict] = []

    lower_to_actual = {str(c).strip().lower(): c for c in df.columns}
    rename: dict[str, str] = {}
    for source, canonical in SHOPIFY_ORDER_COLUMNS.items():
        actual = lower_to_actual.get(source.lower())
        if actual is not None and canonical not in rename.values():
            rename[actual] = canonical
    original = {canonical: actual for actual, canonical in rename.items()}
    df = df.rename(columns=rename)
    if "order_id" not in df.columns:
        return df  # not an order export; schema validation reports what is missing

    copies = _exact_duplicate_rows(df)  # judged on the rows as exported, before any cleaning

    # --- types --------------------------------------------------------------
    unparseable: dict[str, int] = {}
    money_cols = ("subtotal", "shipping", "tax", "order_total", "order_discount", "refunded_amount")
    numbers: dict[str, pd.Series] = {}
    decimals = currency_decimals(_peek_currency(df) or declared_currency)
    for col in (*money_cols, "quantity", "item_price", "line_discount"):
        if col in df.columns:
            parsed = _parse_numbers(
                df[col],
                original.get(col, col),
                integers=col == "quantity",
                decimals=2 if col == "quantity" else decimals,
            )
            numbers[col] = parsed.values
            _apply_number_note(parsed, warnings)
            if parsed.n_bad:
                unparseable[original.get(col, col)] = parsed.n_bad
    df = df.assign(**numbers)
    if unparseable:
        detail = ", ".join(f"{name}: {n:,}" for name, n in unparseable.items())
        _add_warning(
            warnings, "unparseable_numbers", f"Values that could not be read as numbers were ignored ({detail})."
        )
    texts = {
        col: _clean_text(df[col])
        for col in (
            "financial_status",
            "fulfillment_status",
            "currency",
            "discount_code",
            "cancelled_at",
            "refunded_at",
            "city",
        )
        if col in df.columns
    }
    for name in ("cancelled_at", "refunded_at"):
        if name in texts:
            texts[name] = texts[name].mask(texts[name].isin(_MISSING_TOKENS))
    df = df.assign(**texts)
    currency_hint = _peek_currency(df)
    if copies is not None:
        df = _drop_shopify_duplicate_rows(df, copies, warnings)
    df = _normalise_ids(df, warnings, original, report_email_case=False)

    list_value = None
    if "quantity" in df.columns and "item_price" in df.columns:
        list_value = df["quantity"].fillna(0) * df["item_price"].fillna(0)
    df = _drop_rows_without_order_id(
        df, warnings, original["order_id"], list_value, "line items at list price", currency_hint
    )
    df = _unify_order_customers(df, warnings)

    # --- fill order-level fields down to every line of the order ---------------
    order_level = [
        c
        for c in (
            "order_date",
            "financial_status",
            "fulfillment_status",
            "currency",
            "discount_code",
            "cancelled_at",
            "refunded_at",
            "city",
            *money_cols,
        )
        if c in df.columns
    ]
    by_order = df["order_id"]
    if order_level:
        filled = df.groupby(by_order, sort=False)[order_level].transform("first")
        df = df.assign(**{c: filled[c] for c in order_level})
    is_first = ~by_order.duplicated()
    nan = pd.Series(np.nan, index=df.index, dtype=float)

    def col(name: str) -> pd.Series:
        return df[name] if name in df.columns else nan

    # --- amount: Subtotal allocated to line items ------------------------------
    has_lines = "quantity" in df.columns and "item_price" in df.columns
    if has_lines:
        line_gross = df["quantity"].fillna(0) * df["item_price"].fillna(0)
        line_pre = (line_gross - col("line_discount").fillna(0)).clip(lower=0)
        order_pre = line_pre.groupby(by_order, sort=False).transform("sum")

    subtotal = col("subtotal")
    from_total = col("order_total") - col("shipping") - col("tax")
    target = subtotal.fillna(from_total)
    total_source = " − ".join(original.get(c, c) for c in ("order_total", "shipping", "tax"))
    n_from_total = int((is_first & subtotal.isna() & from_total.notna()).sum())
    amount_sources = []
    has_subtotal = subtotal.notna().any()
    if has_subtotal:
        source = original["subtotal"]
        if has_lines:
            source += f" (allocated by {original['item_price']} × {original['quantity']})"
        amount_sources.append(source)

    # Preserve the line-derived estimate for exports that omit the Subtotal column.
    if "subtotal" not in df.columns and has_lines:
        price_or_qty_missing = df["quantity"].isna() | df["item_price"].isna()
        complete_lines = ~price_or_qty_missing.groupby(by_order, sort=False).transform("any")
        line_estimate = (order_pre - col("order_discount").fillna(0)).clip(lower=0).where(complete_lines)
        n_from_lines = int((is_first & line_estimate.notna()).sum())
        if n_from_lines:
            line_source = (
                f"{original['item_price']} × {original['quantity']} − "
                f"{original.get('order_discount', 'Discount Amount')}"
            )
            amount_sources.append(line_source)
            _add_warning(
                warnings,
                "subtotal_missing",
                f"The export has no Subtotal column. Net sales for {n_from_lines:,} orders were derived from "
                f"{line_source}. Shipping discounts can also be deducted by this estimate.",
            )
        n_from_total = int((is_first & line_estimate.isna() & from_total.notna()).sum())
        target = line_estimate.fillna(target)
    if n_from_total:
        amount_sources.append(total_source)
        _add_warning(
            warnings,
            "subtotal_missing",
            f"{n_from_total:,} orders had no usable Subtotal. Net sales were derived from {total_source}.",
        )
    amount_source = " or ".join(amount_sources) or None
    scale = 10**decimals

    if has_lines:
        allocated = (order_pre > 0).to_numpy() & target.notna().to_numpy()
        target = np.round(target * scale) / scale
        ratio = (target / order_pre).where(order_pre > 0)
        raw_amount = (line_pre * ratio).where(order_pre > 0, target.where(is_first, 0.0))
        amount = _round_allocation(raw_amount, target, df, allocated, scale)
        # Rounded to the minor unit: float residue (1e-17) must not make an undiscounted line "discounted".
        discount = (np.round((line_gross - amount) * scale) / scale).clip(lower=0).fillna(0.0) + 0.0
    else:
        amount = np.round(target * scale).where(is_first, 0.0) / scale
        discount = np.round(col("order_discount").where(is_first, 0.0).fillna(0.0) * scale) / scale
    missing_amount = target.isna()
    n_no_amount = int((is_first & missing_amount).sum())
    if n_no_amount:
        _add_warning(
            warnings,
            "amount_unavailable",
            f"Dropped {n_no_amount:,} orders with no usable sales amount. A usable Subtotal or all of "
            "Total, Shipping and Taxes are required to derive net sales.",
        )

    extra = {"amount": amount, "discount": discount}
    for name in ("shipping", "tax", "refunded_amount"):
        if name in df.columns:
            extra[name] = df[name].where(is_first, 0.0).fillna(0.0)
    df = df.assign(**extra).loc[~missing_amount]

    # --- dates -------------------------------------------------------------------
    date_warnings: list[dict] = []
    df = _parse_order_dates(
        df,
        date_warnings,
        date_format=date_format,
        timezone=timezone,
        column=original.get("order_date", "Created at"),
        currency=currency_hint,
    )
    by_order = df["order_id"]
    is_first = ~by_order.duplicated()

    # --- orders that never became a sale ---------------------------------------
    cancelled = df["cancelled_at"].notna() if "cancelled_at" in df.columns else pd.Series(False, index=df.index)
    if "financial_status" in df.columns:
        status = df["financial_status"].str.lower()
        unpaid = pd.Series(_flags(status.isin(sorted(SHOPIFY_EXCLUDED_FINANCIAL_STATUSES))), index=df.index)
        unpaid = unpaid & ~cancelled
    else:
        unpaid = pd.Series(False, index=df.index)
    excluded = cancelled | unpaid
    n_orders_all = int(by_order.nunique())

    status_history = _shopify_status_history(df, date_format, timezone)
    export_last_order = df["order_date"].max().date().isoformat() if len(df) else None
    df_kept = df.loc[~excluded]
    df_kept, currency = _resolve_currency(df_kept, warnings)
    currency = currency or currency_hint

    if excluded.any():
        parts = []
        for label, mask in (("cancelled", cancelled), ("voided/expired (never paid)", unpaid)):
            if mask.any():
                lost = _fmt_money(df.loc[mask, "amount"].sum(), currency)
                parts.append(f"{int(by_order[mask].nunique()):,} {label}, net sales {lost}")
        _add_warning(
            warnings,
            "orders_excluded",
            f"Excluded {int(by_order[excluded].nunique()):,} of {n_orders_all:,} orders that never became a sale: "
            + "; ".join(parts)
            + ". Rule: an order with a 'Cancelled at' date, or Financial Status voided/expired, is not counted.",
        )
    df = df_kept
    by_order = df["order_id"]
    is_first = ~by_order.duplicated()
    net_sales = float(df["amount"].sum())

    # --- refunds: reported, not deducted ----------------------------------------
    if "refunded_amount" in df.columns:
        refunded = df["refunded_amount"] > 0
        if refunded.any():
            total_refunded = float(df.loc[refunded, "refunded_amount"].sum())
            share = f" ({total_refunded / net_sales:.1%} of net sales)" if net_sales > 0 else ""
            _add_warning(
                warnings,
                "refunds_not_deducted",
                f"{int(by_order[refunded].nunique()):,} orders have refunds totalling "
                f"{_fmt_money(total_refunded, currency)}{share}. Refunds are NOT deducted from revenue: the export "
                "gives an order-level refunded amount that can include shipping and tax.",
            )

    # --- tax-inclusive pricing ---------------------------------------------------
    revenue_basis = "net_sales"
    if has_subtotal and {"tax", "shipping", "order_total"}.issubset(df.columns):
        first = df.loc[is_first & (df["tax"] > 0) & df["order_total"].notna()]
        order_net = df.loc[first.index, "subtotal"]
        tol = min(0.011, 1.1 / scale)
        exclusive = (order_net + first["shipping"] + first["tax"] - first["order_total"]).abs() <= tol
        inclusive = (order_net + first["shipping"] - first["order_total"]).abs() <= tol
        n_incl, n_excl = int(inclusive.sum()), int(exclusive.sum())
        if n_incl:
            revenue_basis = "net_sales_incl_tax"
            tax_incl = float(first.loc[inclusive, "tax"].sum())
            mixed = f" ({n_excl:,} other taxed orders have tax added on top)" if n_excl else ""
            _add_warning(
                warnings,
                "tax_included_in_prices",
                f"{n_incl:,} of {len(first):,} taxed orders have tax included in the prices "
                f"(Total = Subtotal + Shipping){mixed}. Their revenue includes {_fmt_money(tax_incl, currency)} of tax "
                "(this figure also covers any tax on shipping), because the export does not split it per line.",
            )

    # --- customers ---------------------------------------------------------------
    if "customer_id" in df.columns:
        no_customer = df["customer_id"].isna()
        if no_customer.any():
            _add_warning(
                warnings,
                "missing_customer_id",
                f"{int(by_order[no_customer].nunique()):,} of {int(by_order.nunique()):,} orders have no email "
                f"(net sales {_fmt_money(df.loc[no_customer, 'amount'].sum(), currency)}). They count toward revenue "
                "and orders but cannot be attributed to a customer.",
            )
    warnings.extend(date_warnings)

    df = df.drop(
        columns=[
            c
            for c in ("subtotal", "order_total", "order_discount", "line_discount", "cancelled_at", "refunded_at")
            if c in df
        ]
    )
    df = df.reset_index(drop=True)
    codes, _uniques = pd.factorize(df["order_id"])
    df = _mark_adjustments(df, codes, warnings, currency)
    df = _restore_types(
        df,
        keep={
            "order_id",
            "customer_id",
            "sku",
            "product_name",
            "financial_status",
            "fulfillment_status",
            "currency",
            "discount_code",
            "city",
            "vendor",
        },
    )

    if amount_source is None:
        revenue_basis = "as_supplied"
        definition = (
            f"{amount_source or 'No amount column'} used as supplied; tax and shipping could not be separated "
            "(Shopify export without Subtotal); refunds not deducted"
        )
    elif revenue_basis == "net_sales_incl_tax":
        definition = (
            "Sales after discounts, before shipping, INCLUDING tax (Shopify Subtotal of a tax-inclusive store); "
            "refunds not deducted"
        )
    elif has_subtotal and not n_from_total:
        definition = "Net sales after discounts, before tax and shipping (Shopify Subtotal); refunds not deducted"
    else:
        definition = (
            f"Net sales after discounts, before tax and shipping (derived: {amount_source}); refunds not deducted"
        )

    df.attrs.update(
        {
            "currency": currency,
            "revenue_basis": revenue_basis,
            "revenue_definition": definition,
            "amount_source": amount_source,
            "grain": _grain(df),
            "load_warnings": warnings,
            "source_format": "shopify",
            "shopify_status_history": status_history,
            "shopify_export_last_order": export_last_order,
        }
    )
    return df


def _grain(df: pd.DataFrame) -> str:
    if "order_id" in df.columns and df["order_id"].duplicated().any():
        return "line_item"
    return "order"


def _tax_shipping_columns(df: pd.DataFrame) -> list[str]:
    """Numeric columns whose name says tax or shipping (candidates for being inside a total)."""
    found = []
    for column in df.columns:
        name = str(column).lower().replace("_", " ")
        if not re.search(r"\b(tax|taxes|vat|gst|shipping|freight|delivery)\b", name):
            continue
        sample = df[column].dropna().head(50)
        if sample.empty or pd.api.types.is_bool_dtype(sample):
            continue
        parsed = _parse_numbers(sample)
        if parsed.n_bad / len(sample) <= 0.2:
            found.append(str(column))
    return found


_DUP_COLUMN = "__exact_duplicate_row"


def _normalise_generic_orders(
    df: pd.DataFrame,
    *,
    date_format: str | None = None,
    timezone: str | None = None,
    declared_currency: str | None = None,
) -> pd.DataFrame:
    """Normalise an arbitrary order file by column-name matching.

    The amount column is used **as supplied**: nothing in a generic file
    proves whether it is before or after discounts, tax and shipping, so the
    loader says which column it used and flags tax/shipping columns that sit
    next to it instead of asserting a definition.
    """
    import logging

    log = logging.getLogger(__name__)
    warnings: list[dict] = []
    tax_shipping = _tax_shipping_columns(df)
    has_subtotal_column = any(str(c).strip().lower().replace("_", " ") in ("subtotal", "sub total") for c in df.columns)
    amount_ranking = _amount_candidates(df)

    # Tier 1: Auto-map column names from common aliases
    df, mapped = _auto_map_columns(df)
    if mapped:
        log.info("Auto-mapped columns: %s", mapped)
    # Tier 2: Fuzzy matching for still-missing required columns
    missing = GENERIC_ORDER_REQUIRED - set(df.columns)
    if missing:
        df, fuzzy_mapped = _fuzzy_map_columns(df, already_mapped=mapped)
        if fuzzy_mapped:
            log.info("Fuzzy-mapped columns: %s", fuzzy_mapped)
            mapped.update(fuzzy_mapped)
    original = {canonical: str(source) for source, canonical in mapped.items()}

    chosen_amount = original.get("amount", "amount" if "amount" in df.columns else None)
    if len(amount_ranking) > 1 and chosen_amount == amount_ranking[0][0]:
        chosen, tier = amount_ranking[0]
        others = ", ".join(f"'{c}'" for c, _ in amount_ranking[1:])
        _add_warning(
            warnings,
            "amount_column_choice",
            f"Revenue is taken from '{chosen}' ({_AMOUNT_TIER_LABELS[tier]}); other amount-like columns were not "
            f"used: {others}. Preference: a column named 'amount', then net, subtotal, revenue/sales, total; ties go "
            "to the column further left. Columns named for tax, shipping, fees, tips, duties, refunds or discounts "
            "are never revenue.",
        )

    currency_column = _find_currency_column(df)
    if currency_column is not None and currency_column != "currency" and "currency" not in df.columns:
        df = df.rename(columns={currency_column: "currency"})

    derive = "amount" not in df.columns and "quantity" in df.columns and "item_price" in df.columns
    if derive:
        qty_name, price_name = original.get("quantity", "quantity"), original.get("item_price", "item_price")
        amount_source = f"{qty_name} × {price_name}"
        revenue_basis = "quantity_x_price"
        definition = (
            f"Derived as {qty_name} × {price_name}; order-level discounts are not deducted, and whether the unit "
            "price includes tax is not verified"
        )
    elif "amount" in df.columns:
        amount_source = original.get("amount", "amount")
        revenue_basis = "as_supplied"
        definition = (
            f"Amount column '{amount_source}' used as supplied; discount, tax and shipping treatment not verified"
        )
    else:
        amount_source, revenue_basis, definition = None, "as_supplied", "No amount column found"

    def finish(frame: pd.DataFrame, currency: str | None, grain: str | None = None) -> pd.DataFrame:
        frame.attrs.update(
            {
                "currency": currency,
                "revenue_basis": revenue_basis,
                "revenue_definition": definition,
                "amount_source": amount_source,
                "grain": grain or _grain(frame),
                "load_warnings": warnings,
                "source_format": "generic",
            }
        )
        return frame

    if (GENERIC_ORDER_REQUIRED - {"amount"}) - set(df.columns) or not (derive or "amount" in df.columns):
        return finish(df, None)  # load_orders reports the missing columns

    raw = df  # as read: exact duplicates are judged on these cells

    # --- identifiers ---------------------------------------------------------------
    df = _normalise_ids(df, warnings, original)

    # --- numbers -------------------------------------------------------------------
    unparseable: dict[str, int] = {}
    numbers: dict[str, pd.Series] = {}
    amount_detail = ""
    currency = _peek_currency(df) or declared_currency
    decimals = currency_decimals(currency)
    if derive:
        qty = _parse_numbers(df["quantity"], qty_name, integers=True)
        price = _parse_numbers(df["item_price"], price_name, decimals=decimals)
        for parsed in (qty, price):
            _apply_number_note(parsed, warnings)
        numbers["quantity"], numbers["item_price"] = qty.values, price.values
        numbers["amount"] = qty.values * price.values
        parts = []
        for name, parsed in ((qty_name, qty), (price_name, price)):
            if parsed.n_missing:
                parts.append(f"{name} blank: {parsed.n_missing:,}")
            if parsed.n_bad:
                parts.append(f"{name} unreadable: {parsed.n_bad:,}, e.g. {_examples(parsed.bad_examples)}")
        amount_detail = "; ".join(parts)
    elif "amount" in df.columns:
        parsed = _parse_numbers(df["amount"], amount_source, decimals=decimals)
        _apply_number_note(parsed, warnings)
        numbers["amount"] = parsed.values.astype(float)
        parts = []
        if parsed.n_missing:
            parts.append(f"blank: {parsed.n_missing:,}")
        if parsed.n_bad:
            parts.append(f"unreadable: {parsed.n_bad:,}, e.g. {_examples(parsed.bad_examples)}")
        amount_detail = "; ".join(parts)
    for col in ("quantity", "item_price", "discount"):
        if col in df.columns and col not in numbers:
            parsed = _parse_numbers(
                df[col],
                original.get(col, col),
                integers=col == "quantity",
                decimals=2 if col == "quantity" else decimals,
            )
            _apply_number_note(parsed, warnings)
            numbers[col] = parsed.values.fillna(0) if col == "discount" else parsed.values
            if parsed.n_bad:
                unparseable[original.get(col, col)] = parsed.n_bad
    if "discount" in numbers:
        discount = numbers["discount"]
        n_negative = int((discount < 0).sum())
        if n_negative and not (discount > 0).any():
            # Some reports write discounts as negative amounts. The engine's discount rate and
            # discounted-order test take them as positive amounts given away.
            numbers["discount"] = discount.abs()
            _add_warning(
                warnings,
                "negative_discounts",
                f"The discount column {original.get('discount', 'discount')!r} holds no positive value and "
                f"{n_negative:,} negative ones, so it was read as discounts written with a minus sign and its "
                "sign was reversed.",
            )
        elif n_negative:
            _add_warning(
                warnings,
                "mixed_sign_discounts",
                f"The discount column {original.get('discount', 'discount')!r} holds both positive and negative "
                f"values ({n_negative:,} negative). They were used as written; discount totals and rates net "
                "the two against each other.",
            )
    if currency:
        for name in ("amount", "discount"):
            if name in numbers:
                numbers[name] = numbers[name].round(decimals)
    df = df.assign(**numbers)
    if unparseable:
        detail = ", ".join(f"{name}: {n:,}" for name, n in unparseable.items())
        _add_warning(
            warnings,
            "unparseable_numbers",
            f"Values that could not be read as numbers were ignored ({detail}).",
        )
    text_columns = {
        "order_id",
        "customer_id",
        "sku",
        "product_name",
        "category",
        "city",
        "currency",
        "order_date",
        "is_adjustment",
    }
    df = _restore_types(df, keep=text_columns | set(numbers) | {"amount"})
    # Rows are still aligned with ``raw``; the parsed amount narrows the search cheaply.
    copies = _exact_duplicate_rows(raw, hints=(df["amount"].to_numpy(),))
    if copies is not None:
        df = df.assign(**{_DUP_COLUMN: copies})
    currency_hint = _peek_currency(df)

    # --- rows that cannot be counted -------------------------------------------------
    df = _drop_rows_without_order_id(
        df, warnings, original.get("order_id", "order_id"), df["amount"], "revenue", currency_hint
    )
    df = _unify_order_customers(df, warnings)
    no_amount = df["amount"].isna().to_numpy()
    if no_amount.any():
        n_rows, total = int(no_amount.sum()), len(df)
        if n_rows == total:
            raise ValueError(
                f"No row has a usable amount in {amount_source!r} ({amount_detail}); there is no revenue to analyse."
            )
        has_amount = pd.Series(~no_amount, index=df.index).groupby(df["order_id"], sort=False).transform("any")
        lost_orders = int(df.loc[no_amount & ~has_amount.to_numpy(), "order_id"].nunique())
        lost = (
            f" {lost_orders:,} orders had no other rows and are not counted at all."
            if lost_orders
            else " Every affected order still has other rows."
        )
        _add_warning(
            warnings,
            "rows_dropped_missing_amount",
            f"Dropped {n_rows:,} of {total:,} rows with no usable amount in {amount_source!r} ({amount_detail}). "
            f"Their revenue is unknown, so they are not counted as revenue, orders or units, rather than as "
            f"zero-revenue orders.{lost}",
        )
        df = df.loc[~no_amount]

    # --- dates ---------------------------------------------------------------------
    df = _parse_order_dates(
        df,
        warnings,
        date_format=date_format,
        timezone=timezone,
        column=original.get("order_date", "order_date"),
        currency=currency_hint,
    )
    df = df.reset_index(drop=True)
    codes, uniques = pd.factorize(df["order_id"])
    validate_row_types(df)
    if ROW_TYPE_COLUMN not in df and "is_adjustment" in df:
        df = _validate_adjustments(df, warnings, codes)
    if ROW_TYPE_COLUMN in df or "is_adjustment" in df:
        purchase = ~adjustment_mask(df)
        dates = _unify_order_dates(df.loc[purchase], codes[purchase.to_numpy()], warnings)["order_date"]
        df.loc[purchase, "order_date"] = dates
    elif len(uniques) < len(df):
        df = _unify_order_dates(df, codes, warnings)

    if _DUP_COLUMN in df.columns:
        dup = df[_DUP_COLUMN].to_numpy(dtype=bool)
        df = df.drop(columns=[_DUP_COLUMN])
        if dup.any():
            extra = f"revenue {_fmt_money(float(df.loc[dup, 'amount'].sum()), currency_hint)}"
            if "quantity" in df.columns:
                extra += f", {float(df.loc[dup, 'quantity'].sum()):,.0f} units"
            _add_warning(
                warnings,
                "duplicate_rows",
                f"{int(dup.sum()):,} rows are exact copies of an earlier row (every column identical) in "
                f"{int(df.loc[dup, 'order_id'].nunique()):,} orders, carrying {extra}. They were kept, because two "
                "identical lines can be legitimate; if the file repeats rows by mistake, these totals are overstated "
                "by that much.",
            )

    if revenue_basis == "as_supplied" and amount_source is not None:
        source_name = amount_source.lower()
        if tax_shipping and "net" not in source_name and "subtotal" not in source_name:
            hint = " A 'Subtotal' column is also present and may be the net figure." if has_subtotal_column else ""
            _add_warning(
                warnings,
                "amount_may_include_tax_shipping",
                f"Amount column '{amount_source}' may include tax and/or shipping: the file also has "
                f"{', '.join(repr(c) for c in tax_shipping)}.{hint} Revenue is used as supplied.",
            )
    if ROW_TYPE_COLUMN not in df and "is_adjustment" not in df:
        df = _mark_adjustments(df, codes, warnings, currency_hint)
    df, currency = _resolve_currency(df, warnings)

    # Counted in orders, like the Shopify loader and the engine (a line-item file
    # has several rows per order); adjustment documents are not orders.
    real = ~adjustment_mask(df).to_numpy()
    no_customer = df["customer_id"].isna().to_numpy() & real
    if no_customer.any():
        revenue = _fmt_money(float(df.loc[no_customer, "amount"].sum()), currency)
        _add_warning(
            warnings,
            "missing_customer_id",
            f"{int(df.loc[no_customer, 'order_id'].nunique()):,} of {int(df.loc[real, 'order_id'].nunique()):,} "
            f"orders have no customer id (revenue {revenue}). They count toward revenue and orders but cannot be "
            "attributed to a customer.",
        )
    return finish(df, currency, "line_item" if len(uniques) < len(df) else "order")


def _normalise_tagged_parquet(df: pd.DataFrame, *, declared_currency: str | None) -> pd.DataFrame:
    """Adopt normalized columns and metadata without reinterpreting sale dates."""
    validate_row_types(df)
    attrs = dict(df.attrs)
    if attrs.get("source_format") == "shopify_api":
        if ROW_TYPE_COLUMN not in df:
            raise ValueError("Shopify sales Parquet requires a row_type column.")
        if "order_date" in df and (
            not pd.api.types.is_datetime64_any_dtype(df["order_date"])
            or df["order_date"].dt.tz is not None
            or df["order_date"].isna().any()
        ):
            raise ValueError("Shopify sale dates must be non-null local timestamps.")

    warnings = [
        warning
        for warning in attrs.get("load_warnings", [])
        if not (isinstance(warning, dict) and warning.get("type") == "mixed_currency")
    ]
    if ROW_TYPE_COLUMN not in df and "is_adjustment" in df:
        df = _validate_adjustments(df, warnings)
    elif ROW_TYPE_COLUMN not in df and {"order_id", "amount"}.issubset(df.columns):
        codes, _ = pd.factorize(df["order_id"])
        df = _mark_adjustments(df, codes, warnings, declared_currency or attrs.get("currency"))
    df, code = _resolve_currency(df, warnings)
    currency = code or attrs.get("currency")
    precision_currency = currency or declared_currency
    if precision_currency and precision_currency != "mixed":
        decimals = currency_decimals(precision_currency)
        df = df.assign(**{name: df[name].round(decimals) for name in ("amount", "discount") if name in df})
    if "order_id" in df:
        df = _unify_order_customers(df, warnings)
    df.attrs = {**attrs, "currency": currency, "load_warnings": warnings}
    return df


def load_orders(
    path: str,
    fmt: str = "auto",
    nrows: int | None = None,
    *,
    currency: str | None = None,
    only_currency: str | None = None,
    revenue_definition: str | None = None,
    date_format: str | None = None,
    timezone: str | None = None,
) -> pd.DataFrame:
    """Load and normalise an orders file (CSV or Parquet).

    The returned frame documents itself on ``.attrs`` — currency, revenue
    definition, grain and load warnings; see the module docstring.

    Parameters
    ----------
    fmt : str
        ``"shopify"``, ``"generic"``, or ``"auto"`` (detect automatically).
    nrows : int | None
        If set, only read this many rows (useful for large files).
    currency : str | None
        Currency declared by the caller (ISO code). Used only when the file
        does not carry one; a conflict with the file is reported, and the
        file wins.
    only_currency : str | None
        Keep rows with this currency as stated in the file, including line
        items that inherit it from their order. Report the rows left out.
    revenue_definition : str | None
        What the amount column means, declared by the caller (e.g. "Net sales
        after discounts, before tax and shipping"). Replaces the loader's
        "used as supplied" wording for generic files; ignored for formats
        whose definition the loader establishes itself.
    date_format : str | None
        How numeric day/month dates are written: ``"dayfirst"`` (31/01/2025),
        ``"monthfirst"`` (01/31/2025), ``"auto"``/None (decided from the
        column; month-first with a warning when nothing settles it), or an
        explicit ``strptime`` pattern such as ``"%d.%m.%Y %H:%M"`` applied to
        every value. Year-first ISO dates are unaffected by the first three.
    timezone : str | None
        The store's IANA time zone (e.g. ``"America/New_York"``). Timestamps
        that carry a zone or UTC offset (tz-aware Parquet columns, ``...Z``,
        ``+09:00``) are converted to it before the local date is taken.
        Without it the wall-clock time as written is kept, and UTC timestamps
        are flagged because their dates may be shifted.

    Raises
    ------
    ValueError
        The file is empty or has only a header; the required columns are
        missing; most rows have no order id; no row has a usable amount or
        date; or the dates cannot be read one way.
    """
    date_format = _check_date_format(date_format)
    timezone = _check_timezone(timezone)
    df = _read_table(path, nrows=nrows)
    if df.empty:
        header = ", ".join(str(c) for c in list(df.columns)[:8])
        detail = f"only a header line ({header})" if header else "no data"
        raise ValueError(f"{path} has no order rows: the file contains {detail}.")
    if fmt == "auto":
        fmt = _format_from_columns(df.columns)
    declared = currency.strip().upper() if currency else None
    normalized_parquet = df.attrs.pop("_normalized_parquet", False)
    if normalized_parquet:
        if df.attrs.get("source_format") == "shopify_api" and timezone and timezone != df.attrs.get("timezone"):
            raise ValueError("The declared time zone differs from the Shopify sale dates stored in the file.")
        normalise = _normalise_tagged_parquet
        options = {"declared_currency": declared}
    else:
        normalise = _normalise_shopify_orders if fmt == "shopify" else _normalise_generic_orders
        options = {"date_format": date_format, "timezone": timezone, "declared_currency": declared}
    currency_column = _find_currency_column(df)
    codes = _currency_codes(df[currency_column]) if currency_column is not None else None
    selection_warning = None
    if only_currency is not None:
        only_currency = only_currency.strip().upper()
        if codes is None or not codes.eq(only_currency).any():
            present = ", ".join(sorted(codes.dropna().unique())) if codes is not None else ""
            raise ValueError(
                f"--only-currency {only_currency} matches no rows. File currencies: {present or 'none stated'}."
            )
        codes = _file_currency_codes(df, fmt, currency_column)
        keep = codes.eq(only_currency).fillna(False)
        excluded = [
            {"currency": str(code) if pd.notna(code) else None, "rows": int(count)}
            for code, count in codes.loc[~keep].value_counts(dropna=False, sort=False).items()
        ]
        parts = ", ".join(f"{row['currency'] or 'unknown'}: {row['rows']:,}" for row in excluded)
        selection_warning = {
            "type": "currency_filtered",
            "currency": only_currency,
            "excluded_rows": int((~keep).sum()),
            "excluded": excluded,
            "message": (
                f"--only-currency {only_currency} kept {int(keep.sum()):,} source rows and excluded "
                f"{int((~keep).sum()):,}" + (f" ({parts})." if parts else ".")
            ),
        }
        df = df.loc[keep].assign(**{currency_column: codes.loc[keep]})
        df = normalise(df, **options)
    elif codes is not None and codes.nunique() > 1:
        # Normalise each currency independently so allocation, status and adjustment warnings
        # never add amounts in different currencies or merge their orders.
        codes = _file_currency_codes(df, fmt, currency_column)
        df = df.assign(**{currency_column: codes})
        frames = []
        warnings = []
        breakdown = []
        for code, group in df.groupby(codes, dropna=False, sort=True):
            code = str(code) if pd.notna(code) else None
            try:
                frame = normalise(group, **(options | {"declared_currency": None}))
                validation = validate_schema(frame, "orders")
                if not validation.valid:
                    raise ValueError(f"missing required columns: {validation.missing_columns}")
            except ValueError as exc:
                breakdown.append(
                    {"currency": code, "rows": len(group), "orders": None, "amount": None, "reason": str(exc)}
                )
                continue
            warnings.extend(
                w for w in frame.attrs.get("load_warnings", []) if not normalized_parquet or w not in warnings
            )
            frames.append(frame)
            breakdown.extend(_currency_breakdown(frame) or [{"currency": code, "rows": 0, "orders": 0, "amount": 0}])
        attrs = dict(frames[0].attrs) if frames else dict(df.attrs) if normalized_parquet else {}
        if not normalized_parquet:
            attrs["grain"] = "line_item" if any(f.attrs.get("grain") == "line_item" for f in frames) else "order"
        df = pd.concat(frames, ignore_index=True) if frames else pd.DataFrame(columns=sorted(GENERIC_ORDER_REQUIRED))
        warning = str(MixedCurrencyError(breakdown))
        df.attrs = {
            **attrs,
            "currency": "mixed",
            "currency_breakdown": breakdown,
            "load_warnings": [{"type": "mixed_currency", "message": warning}, *warnings],
        }
    else:
        df = normalise(df, **options)
    validation = validate_schema(df, "orders")
    if not validation.valid:
        raise ValueError(f"Orders CSV missing required columns: {validation.missing_columns}")

    attrs = dict(df.attrs)
    warnings = list(attrs.get("load_warnings", []))
    if selection_warning:
        warnings.insert(0, selection_warning)
        if normalized_parquet and "first_order_date_local" in attrs:
            first_purchase = df.loc[~adjustment_mask(df), "order_date"].min()
            attrs["first_order_date_local"] = first_purchase.isoformat() if pd.notna(first_purchase) else None
    if currency:
        declared = currency.strip().upper()
        if attrs.get("currency") is None:
            attrs["currency"] = declared
        elif attrs["currency"] != declared:
            _add_warning(
                warnings,
                "currency_conflict",
                f"Declared currency {declared} does not match the file ({attrs['currency']}); "
                "the file's value is used.",
            )
    if revenue_definition and attrs.get("revenue_basis") in ("as_supplied", "quantity_x_price"):
        attrs["revenue_basis"] = "declared"
        attrs["revenue_definition"] = (
            f"{revenue_definition.strip().rstrip('.')} (declared by the caller for column "
            f"'{attrs.get('amount_source')}'; not verified by the loader)"
        )
    attrs["load_warnings"] = warnings
    df.attrs = attrs
    return df


def load_products(path: str) -> pd.DataFrame:
    """Load and normalise a products CSV."""
    df = pd.read_csv(path)
    # Try Shopify mapping first
    shopify_markers = {"Handle", "Title", "Variant Price"}
    if shopify_markers.issubset(set(df.columns)):
        rename = {k: v for k, v in SHOPIFY_PRODUCT_COLUMNS.items() if k in df.columns}
        df = df.rename(columns=rename)
    if "price" in df.columns:
        df["price"] = pd.to_numeric(df["price"], errors="coerce")
    validation = validate_schema(df, "products")
    if not validation.valid:
        raise ValueError(f"Products CSV missing required columns: {validation.missing_columns}")
    return df


def load_inventory(path: str) -> pd.DataFrame:
    """Load and normalise an inventory CSV."""
    df = pd.read_csv(path)
    if "quantity_on_hand" in df.columns:
        df["quantity_on_hand"] = pd.to_numeric(df["quantity_on_hand"], errors="coerce")
    validation = validate_schema(df, "inventory")
    if not validation.valid:
        raise ValueError(f"Inventory CSV missing required columns: {validation.missing_columns}")
    return df
