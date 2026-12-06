"""Tests for claude_ecom.loader."""

import json
import os

import pandas as pd
import pytest

from claude_ecom.loader import (
    _auto_map_columns,
    _fuzzy_map_columns,
    _normalise_generic_orders,
    detect_format,
    load_orders,
    validate_schema,
)

FIXTURES = os.path.join(os.path.dirname(__file__), "fixtures")
ORDERS_CSV = os.path.join(FIXTURES, "sample_orders.csv")
ONLINE_RETAIL_CSV = os.path.join(FIXTURES, "online_retail_sample.csv")


class TestDetectFormat:
    def test_generic_format(self):
        assert detect_format(ORDERS_CSV) == "generic"


class TestLoadOrders:
    def test_load_returns_dataframe(self):
        df = load_orders(ORDERS_CSV)
        assert isinstance(df, pd.DataFrame)
        assert len(df) == 500

    def test_required_columns_present(self):
        df = load_orders(ORDERS_CSV)
        for col in ("order_id", "order_date", "amount", "customer_id"):
            assert col in df.columns

    def test_order_date_is_datetime(self):
        df = load_orders(ORDERS_CSV)
        assert pd.api.types.is_datetime64_any_dtype(df["order_date"])

    def test_amount_is_numeric(self):
        df = load_orders(ORDERS_CSV)
        assert pd.api.types.is_numeric_dtype(df["amount"])


class TestValidateSchema:
    def test_valid_orders(self):
        df = load_orders(ORDERS_CSV)
        result = validate_schema(df, "orders")
        assert result.valid is True
        assert result.missing_columns == []

    def test_missing_columns(self):
        df = pd.DataFrame({"foo": [1]})
        result = validate_schema(df, "orders")
        assert result.valid is False
        assert len(result.missing_columns) > 0


class TestOnlineRetailFormat:
    def test_load_returns_dataframe(self):
        df = load_orders(ONLINE_RETAIL_CSV)
        assert isinstance(df, pd.DataFrame)
        assert len(df) == 5

    def test_required_columns_present(self):
        df = load_orders(ONLINE_RETAIL_CSV)
        for col in ("order_id", "order_date", "amount", "customer_id"):
            assert col in df.columns

    def test_optional_columns_mapped(self):
        df = load_orders(ONLINE_RETAIL_CSV)
        for col in ("sku", "product_name", "quantity"):
            assert col in df.columns

    def test_amount_derived(self):
        df = load_orders(ONLINE_RETAIL_CSV)
        # First row: 12 * 6.95 = 83.4
        assert abs(df["amount"].iloc[0] - 83.4) < 0.01

    def test_negative_quantity_amount(self):
        df = load_orders(ONLINE_RETAIL_CSV)
        # Row 4 (index 3): -2 * 4.95 = -9.9
        assert abs(df["amount"].iloc[3] - (-9.9)) < 0.01

    def test_order_date_is_datetime(self):
        df = load_orders(ONLINE_RETAIL_CSV)
        assert pd.api.types.is_datetime64_any_dtype(df["order_date"])

    def test_amount_not_overwritten(self):
        """When amount already present in CSV, derivation is skipped."""
        df = pd.DataFrame(
            {
                "order_id": ["A1"],
                "order_date": ["2024-01-01"],
                "amount": [100.0],
                "customer_id": ["C1"],
                "quantity": [10],
                "item_price": [5.0],
            }
        )
        df = _normalise_generic_orders(df)
        assert df["amount"].iloc[0] == 100.0

    def test_fuzzy_does_not_overwrite_tier1(self):
        """Tier 1 mapped columns should not be re-consumed by fuzzy mapper."""
        df = pd.DataFrame(
            {
                "Invoice": ["A1"],
                "order_date": ["2024-01-01"],
                "amount": [50.0],
                "customer_id": ["C1"],
            }
        )
        df, mapped = _auto_map_columns(df)
        assert mapped.get("Invoice") == "order_id"
        # Fuzzy should not remap order_id to something else
        df2, fuzzy_mapped = _fuzzy_map_columns(df, already_mapped=mapped)
        assert "order_id" in df2.columns


# ---------------------------------------------------------------------------
# Shopify order export: revenue definition, order-level fill-down, exclusions
# ---------------------------------------------------------------------------
#
# The fixture follows Shopify's documented export layout: one row per line
# item, order-level columns (Subtotal, Shipping, Taxes, Total, Discount
# Amount, Currency, Financial Status ...) only on the first row of an order.
#
#   #1001  2 lines, 8.00 order discount          Subtotal 72   Total 82.76
#   #1002  1 line                                Subtotal 40   Total 43.20
#   #1003  1 line, 5.00 *shipping* discount      Subtotal 40   Total 43.20
#   #1004  cancelled + refunded   -> excluded    Subtotal 60
#   #1005  voided                 -> excluded    Subtotal 25
#   #1006  2 lines, partially refunded (10.00)   Subtotal 70   Total 80.60
#   #1007  3 lines, line discount + order disc.  Subtotal 95   Total 107.60
#   #1008  no email, payment pending             Subtotal 20   Total 21.60
#   #1009  fully refunded (59.00), not cancelled Subtotal 50   Total 59.00

SHOPIFY_CSV = os.path.join(FIXTURES, "shopify_orders_export.csv")
KEPT_SUBTOTALS = {
    "#1001": 72.0,
    "#1002": 40.0,
    "#1003": 40.0,
    "#1006": 70.0,
    "#1007": 95.0,
    "#1008": 20.0,
    "#1009": 50.0,
}


def _warning(df, type_):
    found = [w for w in df.attrs["load_warnings"] if w["type"] == type_]
    return found[0]["message"] if found else None


def _write(tmp_path, frame, name="orders.csv"):
    path = tmp_path / name
    frame.to_csv(path, index=False)
    return str(path)


class TestShopifyExport:
    def test_detected_as_shopify(self):
        assert detect_format(SHOPIFY_CSV) == "shopify"
        assert load_orders(SHOPIFY_CSV).attrs["source_format"] == "shopify"

    def test_revenue_is_subtotal_not_total(self):
        df = load_orders(SHOPIFY_CSV)
        raw = pd.read_csv(SHOPIFY_CSV)
        assert df["amount"].sum() == pytest.approx(sum(KEPT_SUBTOTALS.values()))  # 387.00
        # The old mapping (Total -> amount) reported 539.76: tax, shipping and cancelled orders included.
        assert raw["Total"].sum() == pytest.approx(539.76)

    def test_line_amounts_sum_to_order_subtotal(self):
        df = load_orders(SHOPIFY_CSV)
        per_order = df.groupby("order_id")["amount"].sum().to_dict()
        assert per_order == pytest.approx(KEPT_SUBTOTALS)
        assert df["amount"].notna().all()

    def test_order_discount_allocated_proportionally(self):
        df = load_orders(SHOPIFY_CSV)
        o = df[df["order_id"] == "#1001"].set_index("sku")
        # 2 x 25.00 and 1 x 30.00 share an 8.00 discount 50:30
        assert o.loc["SHIRT-LIN", "amount"] == pytest.approx(45.0)
        assert o.loc["TOTE-CAN", "amount"] == pytest.approx(27.0)
        assert o.loc["SHIRT-LIN", "discount"] == pytest.approx(5.0)
        assert o.loc["TOTE-CAN", "discount"] == pytest.approx(3.0)

    def test_line_discount_stays_on_its_line(self):
        df = load_orders(SHOPIFY_CSV)
        o = df[df["order_id"] == "#1007"].set_index("sku")
        # jacket 40 - 5 line discount = 35; shirts 50; socks 20 -> 105, scaled to Subtotal 95 (to the cent)
        assert o.loc["JACK-RAIN", "amount"] == pytest.approx(35 * 95 / 105, abs=0.01)
        assert o.loc["SHIRT-LIN", "amount"] == pytest.approx(50 * 95 / 105, abs=0.01)
        assert o["amount"].sum() == pytest.approx(95.0, abs=1e-9)
        assert (o["amount"] + o["discount"]).sum() == pytest.approx(110.0)  # list value

    def test_shipping_discount_does_not_reduce_revenue(self):
        df = load_orders(SHOPIFY_CSV)
        o = df[df["order_id"] == "#1003"]
        assert o["amount"].sum() == pytest.approx(40.0)
        assert o["discount"].sum() == pytest.approx(0.0)

    def test_order_level_fields_filled_down(self):
        raw = pd.read_csv(SHOPIFY_CSV)
        assert raw["Financial Status"].isna().any()  # blank on 2nd+ line items in the export
        df = load_orders(SHOPIFY_CSV)
        assert df["financial_status"].notna().all()
        assert df["currency"].notna().all()
        assert df["order_date"].notna().all()
        assert df.groupby("order_id")["customer_id"].nunique(dropna=False).max() == 1

    def test_order_level_money_columns_only_on_first_row(self):
        df = load_orders(SHOPIFY_CSV)
        assert df["shipping"].sum() == pytest.approx(20.0)
        assert df["tax"].sum() == pytest.approx(5.76 + 3.20 + 3.20 + 5.60 + 7.60 + 1.60 + 4.00)
        assert df["refunded_amount"].sum() == pytest.approx(69.0)

    def test_email_normalised_as_customer_key(self):
        df = load_orders(SHOPIFY_CSV)
        # "Alice@Example.com" and "alice@example.com" are one customer
        assert df.loc[df["customer_id"] == "alice@example.com", "order_id"].nunique() == 2

    def test_cancelled_and_voided_orders_excluded_and_reported(self):
        df = load_orders(SHOPIFY_CSV)
        assert set(df["order_id"]) == set(KEPT_SUBTOTALS)
        msg = _warning(df, "orders_excluded")
        assert "2 of 9 orders" in msg
        assert "1 cancelled, net sales 60.00 USD" in msg
        assert "1 voided/expired (never paid), net sales 25.00 USD" in msg

    def test_refunded_orders_kept_and_refunds_reported_not_deducted(self):
        df = load_orders(SHOPIFY_CSV)
        assert {"#1006", "#1009"} <= set(df["order_id"])
        msg = _warning(df, "refunds_not_deducted")
        assert "2 orders" in msg and "69.00 USD" in msg and "NOT deducted" in msg
        assert "refunds not deducted" in df.attrs["revenue_definition"]

    def test_orders_without_email_reported(self):
        df = load_orders(SHOPIFY_CSV)
        assert df.loc[df["order_id"] == "#1008", "customer_id"].isna().all()
        assert "1 of 7 orders have no email" in _warning(df, "missing_customer_id")

    def test_attrs_contract(self):
        attrs = load_orders(SHOPIFY_CSV).attrs
        assert attrs["currency"] == "USD"
        assert attrs["revenue_basis"] == "net_sales"
        assert "after discounts, before tax and shipping" in attrs["revenue_definition"]
        assert "Subtotal" in attrs["amount_source"]
        assert attrs["grain"] == "line_item"
        assert all(set(w) == {"type", "message"} for w in attrs["load_warnings"])
        json.dumps(attrs)  # must be serialisable for review.json

    def test_headers_matched_case_insensitively(self, tmp_path):
        raw = pd.read_csv(SHOPIFY_CSV).rename(columns={"Lineitem sku": "Lineitem SKU", "Cancelled at": "Canceled at"})
        df = load_orders(_write(tmp_path, raw))
        assert "sku" in df.columns
        assert set(df["order_id"]) == set(KEPT_SUBTOTALS)  # the cancelled order is still excluded

    def test_without_subtotal_column_derives_and_says_so(self, tmp_path):
        raw = pd.read_csv(SHOPIFY_CSV).drop(columns=["Subtotal"])
        df = load_orders(_write(tmp_path, raw))
        per_order = df.groupby("order_id")["amount"].sum()
        assert per_order["#1001"] == pytest.approx(72.0)
        # the shipping discount cannot be told apart from a product discount without Subtotal
        assert per_order["#1003"] == pytest.approx(35.0)
        assert "no Subtotal column" in _warning(df, "subtotal_missing")
        assert "derived" in df.attrs["revenue_definition"]

    def test_order_level_export_without_line_items(self, tmp_path):
        raw = pd.read_csv(SHOPIFY_CSV)
        raw = raw[raw["Financial Status"].notna()].drop(columns=[c for c in raw.columns if c.startswith("Lineitem")])
        df = load_orders(_write(tmp_path, raw))
        assert df.attrs["grain"] == "order"
        assert df["amount"].sum() == pytest.approx(sum(KEPT_SUBTOTALS.values()))
        assert df.attrs["amount_source"] == "Subtotal"

    def test_tax_inclusive_store_is_flagged(self, tmp_path):
        raw = pd.read_csv(SHOPIFY_CSV)
        raw["Currency"] = raw["Currency"].replace("USD", "JPY")
        raw["Total"] = raw["Subtotal"] + raw["Shipping"]  # prices already include tax
        df = load_orders(_write(tmp_path, raw))
        assert df.attrs["revenue_basis"] == "net_sales_incl_tax"
        assert "INCLUDING tax" in df.attrs["revenue_definition"]
        msg = _warning(df, "tax_included_in_prices")
        assert "7 of 7 taxed orders" in msg and "30.96 JPY" in msg

    def test_tax_exclusive_store_is_not_flagged(self):
        assert _warning(load_orders(SHOPIFY_CSV), "tax_included_in_prices") is None

    def test_mixed_currency_is_not_summed_silently(self, tmp_path):
        raw = pd.read_csv(SHOPIFY_CSV)
        raw.loc[raw["Name"] == "#1002", "Currency"] = "CAD"
        df = load_orders(_write(tmp_path, raw))
        assert df.attrs["currency"] == "mixed"
        msg = _warning(df, "mixed_currency")
        assert "CAD 40.00 (1 orders)" in msg and "USD 347.00 (6 orders)" in msg

    def test_order_date_keeps_store_local_day(self):
        df = load_orders(SHOPIFY_CSV)
        first = df.loc[df["order_id"] == "#1001", "order_date"].iloc[0]
        # "2025-01-13 23:30:00 -0500" is Jan 13 in the store, Jan 14 in UTC
        assert first == pd.Timestamp("2025-01-13 23:30:00")
        assert df["order_date"].dt.tz is None


# ---------------------------------------------------------------------------
# Generic files: currency, revenue definition, number and date parsing
# ---------------------------------------------------------------------------


def _generic(**overrides):
    data = {
        "order_id": ["A1", "A2", "A3"],
        "order_date": ["2025-01-01", "2025-01-02", "2025-01-03"],
        "customer_id": ["C1", "C2", "C1"],
        "amount": [100.0, 50.0, 25.0],
    }
    data.update(overrides)
    return pd.DataFrame({k: v for k, v in data.items() if v is not None})


class TestMissingCustomerIdWarning:
    """Both loaders count orders without a customer id, not rows, and state their revenue."""

    def test_generic_counts_orders_and_states_revenue(self, tmp_path):
        frame = pd.DataFrame(
            {
                "order_id": ["A1", "A1", "A2", "A2", "A3"],
                "order_date": ["2025-01-01"] * 2 + ["2025-01-02"] * 2 + ["2025-01-03"],
                "customer_id": ["C1", "C1", None, None, "C2"],
                "amount": [10.0, 20.0, 12.5, 7.5, 40.0],
                "currency": ["EUR"] * 5,
            }
        )
        msg = _warning(load_orders(_write(tmp_path, frame)), "missing_customer_id")
        # Before: "2 of 5 rows have no customer id; ..." with no revenue.
        assert msg.startswith("1 of 3 orders have no customer id (revenue 20.00 EUR).")
        assert "rows" not in msg

    def test_generic_without_currency_states_plain_revenue(self, tmp_path):
        df = load_orders(_write(tmp_path, _generic(customer_id=["C1", None, None])))
        assert _warning(df, "missing_customer_id").startswith("2 of 3 orders have no customer id (revenue 75.00).")

    def test_shopify_counts_orders_too(self):
        msg = _warning(load_orders(SHOPIFY_CSV), "missing_customer_id")
        assert msg.startswith("1 of 7 orders have no email (net sales 20.00 USD).")


class TestCurrency:
    def test_unknown_currency_stays_unknown(self):
        assert load_orders(ORDERS_CSV).attrs["currency"] is None

    @pytest.mark.parametrize(
        "column", ["currency", "Currency", "currency_code", "Currency Code", "presentment_currency"]
    )
    def test_currency_read_from_column(self, tmp_path, column):
        df = load_orders(_write(tmp_path, _generic(**{column: ["jpy", "JPY", " JPY "]})))
        assert df.attrs["currency"] == "JPY"
        assert list(df["currency"]) == ["JPY", "JPY", "JPY"]

    def test_mixed_currency(self, tmp_path):
        df = load_orders(_write(tmp_path, _generic(currency=["USD", "EUR", "USD"])))
        assert df.attrs["currency"] == "mixed"
        msg = _warning(df, "mixed_currency")
        assert "EUR 50.00 (1 orders)" in msg and "USD 125.00 (2 orders)" in msg
        assert df["amount"].sum() == 175.0  # amounts untouched, not converted

    def test_non_iso_values_are_not_a_currency(self, tmp_path):
        df = load_orders(_write(tmp_path, _generic(currency=["$", "$", "$"])))
        assert df.attrs["currency"] is None

    def test_declared_currency_fills_a_gap_only(self, tmp_path):
        path = _write(tmp_path, _generic())
        assert load_orders(path, currency="jpy").attrs["currency"] == "JPY"
        path = _write(tmp_path, _generic(currency=["USD"] * 3), "with_currency.csv")
        df = load_orders(path, currency="JPY")
        assert df.attrs["currency"] == "USD"
        assert "Declared currency JPY does not match the file (USD)" in _warning(df, "currency_conflict")


class TestRevenueDefinition:
    def test_amount_column_is_as_supplied(self):
        attrs = load_orders(ORDERS_CSV).attrs
        assert attrs["revenue_basis"] == "as_supplied"
        assert attrs["amount_source"] == "amount"
        assert "not verified" in attrs["revenue_definition"]
        assert attrs["grain"] == "order"
        assert attrs["load_warnings"] == []

    def test_definition_names_the_original_column(self, tmp_path):
        frame = _generic(amount=None, **{"Grand Total": [100.0, 50.0, 25.0]})
        attrs = load_orders(_write(tmp_path, frame)).attrs
        assert attrs["amount_source"] == "Grand Total"
        assert "'Grand Total' used as supplied" in attrs["revenue_definition"]

    def test_quantity_times_price_is_labelled_as_derived(self):
        df = load_orders(ONLINE_RETAIL_CSV)
        assert df.attrs["revenue_basis"] == "quantity_x_price"
        assert df.attrs["amount_source"] == "Quantity × Price"
        assert df.attrs["grain"] == "line_item"
        # The negative line is its own document (C489435): an adjustment, not a negative line inside an order.
        assert "1 documents have a negative total (e.g. 'C489435'), together -9.90" in _warning(
            df, "adjustment_documents"
        )
        assert _warning(df, "negative_amounts") is None

    def test_total_next_to_tax_and_shipping_is_flagged(self, tmp_path):
        frame = _generic(amount=None, Total=[110.0, 55.0, 27.5], Tax=[10.0, 5.0, 2.5], Shipping=[0.0, 0.0, 0.0])
        df = load_orders(_write(tmp_path, frame))
        msg = _warning(df, "amount_may_include_tax_shipping")
        assert "'Total' may include tax and/or shipping" in msg and "'Tax'" in msg and "'Shipping'" in msg

    def test_subtotal_is_preferred_over_total(self, tmp_path):
        # Before: 'Total' (first alias) was used and a warning pointed at 'Subtotal'.
        frame = _generic(amount=None, Total=[110.0, 55.0, 27.5], Subtotal=[100.0, 50.0, 25.0], Tax=[10.0, 5.0, 2.5])
        df = load_orders(_write(tmp_path, frame))
        assert df.attrs["amount_source"] == "Subtotal"
        assert df["amount"].sum() == 175.0
        assert _warning(df, "amount_may_include_tax_shipping") is None
        assert "Revenue is taken from 'Subtotal' (subtotal)" in _warning(df, "amount_column_choice")
        assert "'Total'" in _warning(df, "amount_column_choice")

    def test_subtotal_column_is_pointed_out_when_total_is_named_amount(self, tmp_path):
        frame = _generic(amount=[110.0, 55.0, 27.5], Subtotal=[100.0, 50.0, 25.0], Tax=[10.0, 5.0, 2.5])
        df = load_orders(_write(tmp_path, frame))
        assert df.attrs["amount_source"] == "amount"  # the canonical name is the caller's explicit choice
        assert "'Subtotal' column is also present" in _warning(df, "amount_may_include_tax_shipping")

    def test_net_sales_column_is_not_flagged(self, tmp_path):
        frame = _generic(amount=None, **{"Net Sales": [100.0, 50.0, 25.0]}, Tax=[10.0, 5.0, 2.5])
        df = load_orders(_write(tmp_path, frame))
        assert _warning(df, "amount_may_include_tax_shipping") is None
        assert df.attrs["revenue_basis"] == "as_supplied"  # still not verified, only not contradicted

    def test_text_columns_named_shipping_do_not_trigger(self, tmp_path):
        frame = _generic(**{"Shipping City": ["Tokyo", "Osaka", "Tokyo"], "Taxable": [True, False, True]})
        assert _warning(load_orders(_write(tmp_path, frame)), "amount_may_include_tax_shipping") is None

    def test_declared_definition_replaces_as_supplied(self, tmp_path):
        path = _write(tmp_path, _generic())
        attrs = load_orders(path, revenue_definition="Net sales after discounts, before tax and shipping.").attrs
        assert attrs["revenue_basis"] == "declared"
        assert attrs["revenue_definition"].startswith("Net sales after discounts, before tax and shipping (declared")

    def test_declared_definition_does_not_override_shopify(self):
        attrs = load_orders(SHOPIFY_CSV, revenue_definition="Gross sales").attrs
        assert attrs["revenue_basis"] == "net_sales"
        assert "Gross sales" not in attrs["revenue_definition"]


class TestNumberParsing:
    def test_currency_symbols_and_thousands_separators(self, tmp_path):
        frame = _generic(amount=["$1,234.50", "¥ 2,000", "(15.00)"])
        df = load_orders(_write(tmp_path, frame))
        assert list(df["amount"]) == [1234.5, 2000.0, -15.0]
        assert _warning(df, "unparseable_numbers") is None

    def test_mixed_decimal_separators_are_reported_not_guessed(self, tmp_path):
        frame = _generic(amount=["12,50", "100.00", "abc"])
        df = load_orders(_write(tmp_path, frame))
        # The column is read one way (decimal point); the decimal-comma value and the text are not guessed.
        assert list(df["order_id"]) == ["A2"] and df["amount"].sum() == 100.0
        assert "mixes decimal points (e.g. '100.00') and decimal commas (e.g. '12,50')" in _warning(
            df, "mixed_number_formats"
        )
        msg = _warning(df, "rows_dropped_missing_amount")
        assert msg.startswith(
            "Dropped 2 of 3 rows with no usable amount in 'amount' (unreadable: 2, e.g. '12,50', 'abc')"
        )


class TestDateParsing:
    def test_offsets_are_dropped_not_applied(self, tmp_path):
        # offsets differ across the DST change; pandas refuses these outright without utc=True
        frame = _generic(order_date=["2025-01-13 23:30:00 -0500", "2025-03-15 00:20:00 -0400", "2025-06-01T08:00:00Z"])
        df = load_orders(_write(tmp_path, frame))
        assert df["order_date"].dt.tz is None
        assert [d.isoformat() for d in df["order_date"].dt.date] == ["2025-01-13", "2025-03-15", "2025-06-01"]

    def test_uniform_offset_stays_on_local_day(self, tmp_path):
        frame = _generic(
            order_date=["2025-01-31 23:59:00 +0900", "2025-02-01 00:01:00 +0900", "2025-02-01 09:00:00 +0900"]
        )
        df = load_orders(_write(tmp_path, frame))
        assert df["order_date"].dt.tz is None
        assert list(df["order_date"].dt.month) == [1, 2, 2]

    def test_dates_compare_with_plain_dates_and_timestamps(self, tmp_path):
        from datetime import date

        frame = _generic(
            order_date=["2025-01-13 23:30:00 -0500", "2025-01-20 09:15:00 -0500", "2025-02-02 12:00:00 -0500"]
        )
        df = load_orders(_write(tmp_path, frame))
        assert (df["order_date"] >= pd.Timestamp("2025-01-14")).sum() == 2  # raises for tz-aware values
        assert (df["order_date"].dt.date <= date(2025, 1, 13)).sum() == 1

    def test_day_first_dates_are_not_mistaken_for_offsets(self, tmp_path):
        df = load_orders(_write(tmp_path, _generic(order_date=["13-01-2025", "14-01-2025", "15-01-2025"])))
        assert [d.isoformat() for d in df["order_date"].dt.date] == ["2025-01-13", "2025-01-14", "2025-01-15"]

    def test_integer_yyyymmdd(self, tmp_path):
        df = load_orders(_write(tmp_path, _generic(order_date=[20250113, 20250114, 20250115])))
        assert df["order_date"].iloc[0] == pd.Timestamp("2025-01-13")

    def test_unreadable_dates_are_dropped_and_reported(self, tmp_path):
        frame = _generic(order_date=["2025-01-01", "Total", "2025-01-03"])
        df = load_orders(_write(tmp_path, frame))
        assert len(df) == 2 and df["order_date"].notna().all()
        msg = _warning(df, "rows_dropped_missing_date")
        assert "Dropped 1 of 3 rows" in msg and "Total" in msg

    def test_no_readable_dates_is_an_error(self, tmp_path):
        frame = _generic(order_date=["x", "y", "z"])
        with pytest.raises(ValueError, match="order dates"):
            load_orders(_write(tmp_path, frame))


class TestAttrsSurvive:
    def test_attrs_survive_copy_and_filtering(self):
        df = load_orders(SHOPIFY_CSV)
        assert df.copy().attrs["currency"] == "USD"
        assert df[df["amount"] > 30].attrs["revenue_basis"] == "net_sales"
        assert df.loc[df["order_date"] >= "2025-02-01"].attrs["grain"] == "line_item"

    def test_nrows_still_sets_attrs(self):
        df = load_orders(ORDERS_CSV, nrows=10)
        assert len(df) == 10 and df.attrs["revenue_basis"] == "as_supplied"


class TestParquet:
    def test_parquet_round_trip(self, tmp_path):
        pytest.importorskip("pyarrow")
        frame = _generic(currency=["JPY"] * 3)
        frame["order_date"] = pd.to_datetime(frame["order_date"]).dt.tz_localize("Asia/Tokyo")
        path = tmp_path / "orders.parquet"
        frame.to_parquet(path)
        df = load_orders(str(path))
        assert len(df) == 3 and df.attrs["currency"] == "JPY"
        assert df["order_date"].dt.tz is None
        assert df["order_date"].iloc[0] == pd.Timestamp("2025-01-01")


# ---------------------------------------------------------------------------
# Input-handling regressions. Rule: never guess silently -- read the value
# correctly, say in a load warning what was done, or stop with a clear error.
# ---------------------------------------------------------------------------


def _write_text(tmp_path, text, name="orders.csv"):
    path = tmp_path / name
    path.write_text(text, encoding="utf-8")
    return str(path)


def _types(df):
    return [w["type"] for w in df.attrs["load_warnings"]]


def _days(df):
    return [d.isoformat() for d in df["order_date"].dt.date]


class TestDayMonthOrder:
    """Item 1: the day/month order is decided for the whole column, not guessed per value."""

    def test_day_first_column_is_read_day_first(self, tmp_path):
        # Reviewer case: the first value fixed the format, then later values were parsed month-first.
        text = "order_id,order_date,customer_id,amount\n1,05/01/2025,a,10\n2,06/01/2025,b,20\n3,13/01/2025,c,30\n"
        text += "4,20/01/2025,d,40\n"
        df = load_orders(_write_text(tmp_path, text))
        assert _days(df) == ["2025-01-05", "2025-01-06", "2025-01-13", "2025-01-20"]  # was 2025-05-01 .. 2025-06-01
        assert "ambiguous_date_format" not in _types(df)

    def test_month_first_column_is_read_month_first(self, tmp_path):
        df = load_orders(
            _write_text(tmp_path, "order_id,order_date,customer_id,amount\n1,01/05/2025,a,10\n2,01/13/2025,b,20\n")
        )
        assert _days(df) == ["2025-01-05", "2025-01-13"]

    def test_ambiguous_column_uses_documented_default_and_says_so(self, tmp_path):
        path = _write_text(tmp_path, "order_id,order_date,customer_id,amount\n1,05/01/2025,a,10\n2,06/02/2025,b,20\n")
        df = load_orders(path)
        assert _days(df) == ["2025-05-01", "2025-06-02"]
        msg = _warning(df, "ambiguous_date_format")
        assert "2 order dates" in msg and "'05/01/2025'" in msg and "read month-first" in msg
        assert "date_format='dayfirst'" in msg
        stated = load_orders(path, date_format="dayfirst")
        assert _days(stated) == ["2025-01-05", "2025-02-06"]
        assert "ambiguous_date_format" not in _types(stated)

    def test_equal_day_and_month_is_not_ambiguous(self, tmp_path):
        df = load_orders(
            _write_text(tmp_path, "order_id,order_date,customer_id,amount\n1,01/01/2025,a,10\n2,02/02/2025,b,20\n")
        )
        assert _days(df) == ["2025-01-01", "2025-02-02"] and _types(df) == []

    def test_contradictory_column_is_an_error(self, tmp_path):
        path = _write_text(tmp_path, "order_id,order_date,customer_id,amount\n1,13/01/2025,a,10\n2,01/13/2025,b,20\n")
        with pytest.raises(ValueError, match="contradict each other"):
            load_orders(path)

    def test_stated_order_that_the_data_contradicts_is_an_error(self, tmp_path):
        path = _write_text(tmp_path, "order_id,order_date,customer_id,amount\n1,01/13/2025,a,10\n2,01/14/2025,b,20\n")
        with pytest.raises(ValueError, match="date_format='dayfirst' does not fit 2 order dates"):
            load_orders(path, date_format="dayfirst")

    def test_explicit_strptime_format(self, tmp_path):
        path = _write_text(
            tmp_path, "order_id,order_date,customer_id,amount\n1,31.01.2025 10:00,a,10\n2,01.02.2025 11:30,b,20\n"
        )
        df = load_orders(path, date_format="%d.%m.%Y %H:%M")
        assert list(df["order_date"]) == [pd.Timestamp("2025-01-31 10:00"), pd.Timestamp("2025-02-01 11:30")]

    def test_two_digit_years_times_and_am_pm(self, tmp_path):
        path = _write_text(
            tmp_path,
            "order_id,order_date,customer_id,amount\n1,1/13/25 7:45 PM,a,10\n"
            "2,1/14/25 7:45:10 am,b,20\n3,12/1/2024 13:05,c,30\n",
        )
        df = load_orders(path)
        assert list(df["order_date"]) == [
            pd.Timestamp("2025-01-13 19:45"),
            pd.Timestamp("2025-01-14 07:45:10"),
            pd.Timestamp("2024-12-01 13:05"),
        ]

    def test_online_retail_style_dates(self):
        df = load_orders(ONLINE_RETAIL_CSV)  # "12/1/2009 7:45": every value fits both readings
        assert df["order_date"].iloc[0] == pd.Timestamp("2009-12-01 07:45")
        assert "read month-first" in _warning(df, "ambiguous_date_format")

    def test_unknown_date_format_is_rejected(self, tmp_path):
        with pytest.raises(ValueError, match="Unknown date_format"):
            load_orders(_write(tmp_path, _generic()), date_format="yesterday")


class TestIdentifiers:
    """Item 2: ids are trimmed, e-mails lower-cased, blank ids missing -- and the changes are reported."""

    def test_emails_are_one_customer_whatever_the_case_or_spaces(self, tmp_path):
        text = (
            "order_id,order_date,email,amount\n1,2025-01-05,Alice@Example.com,100\n2,2025-02-05,alice@example.com,50\n"
            "3,2025-02-06,bob@example.com ,30\n4,2025-02-07,bob@example.com,20\n"
        )
        df = load_orders(_write_text(tmp_path, text))
        assert list(df["customer_id"]) == ["alice@example.com"] * 2 + ["bob@example.com"] * 2
        assert df["customer_id"].nunique() == 2  # was 4
        msg = _warning(df, "ids_normalised")
        assert "customer id ('email'): 2 values trimmed or lower-cased" in msg
        assert "'Alice@Example.com' -> 'alice@example.com'" in msg and "merging 2 ids into others" in msg

    def test_non_email_ids_are_trimmed_not_lower_cased_and_blank_is_missing(self, tmp_path):
        text = (
            "order_id,order_date,customer_id,amount\n1,2025-01-05,Alice,100\n2,2025-02-05,alice ,50\n"
            "3,2025-02-06, Bob,30\n4,2025-02-07,Bob,20\n5,2025-02-08, ,40\n"
        )
        df = load_orders(_write_text(tmp_path, text))
        assert list(df["customer_id"].iloc[:4]) == ["Alice", "alice", "Bob", "Bob"]
        assert pd.isna(df["customer_id"].iloc[4])  # a whitespace-only id is not a customer
        assert df["customer_id"].nunique() == 3
        assert "Whitespace-only ids were treated as missing (customer id: 1)" in _warning(df, "ids_normalised")
        assert _warning(df, "missing_customer_id").startswith("1 of 5 orders have no customer id (revenue 40.00)")

    def test_order_ids_and_skus_are_trimmed(self, tmp_path):
        text = "order_id,order_date,customer_id,amount,sku\nA1 ,2025-01-05,c1,10, SKU-1\nA1,2025-01-05,c1,5,SKU-1\n"
        df = load_orders(_write_text(tmp_path, text))
        assert df["order_id"].nunique() == 1 and set(df["sku"]) == {"SKU-1"}
        msg = _warning(df, "ids_normalised")
        assert "order id ('order_id'): 1 values trimmed" in msg and "SKU ('sku'): 1 values trimmed" in msg

    def test_clean_ids_produce_no_warning(self):
        assert "ids_normalised" not in _types(load_orders(ORDERS_CSV))

    def test_shopify_reports_trimming_but_not_email_case(self, tmp_path):
        # Shopify e-mails were always lower-cased silently ("Alice@Example.com" in the fixture).
        assert "ids_normalised" not in _types(load_orders(SHOPIFY_CSV))
        raw = pd.read_csv(SHOPIFY_CSV, dtype=str)
        raw.loc[raw["Name"] == "#1002", "Email"] = " Bob@Example.com"
        df = load_orders(_write(tmp_path, raw))
        assert df.loc[df["order_id"] == "#1002", "customer_id"].iloc[0] == "bob@example.com"
        msg = _warning(df, "ids_normalised")
        assert "customer id ('Email'): 1 values trimmed (e.g. ' Bob@Example.com' -> 'bob@example.com')" in msg


class TestOrderLevelDates:
    """Item 3: every line of an order carries the order's earliest timestamp."""

    def test_order_spanning_midnight_is_counted_once(self, tmp_path):
        text = (
            "order_id,order_date,customer_id,amount,product_name\nA1,2025-01-31 23:59:00,c1,100,Widget\n"
            "A1,2025-02-01 00:01:00,c1,50,Gadget\nA2,2025-02-10 10:00:00,c2,40,Widget\n"
        )
        df = load_orders(_write_text(tmp_path, text))
        a1 = df[df["order_id"] == "A1"]
        assert set(a1["order_date"]) == {pd.Timestamp("2025-01-31 23:59")}  # was split across January and February
        assert df.groupby(df["order_date"].dt.month)["order_id"].nunique().to_dict() == {1: 1, 2: 1}
        msg = _warning(df, "order_dates_unified")
        assert msg.startswith("1 orders have lines dated on different days (e.g. order 'A1': 2025-01-31 23:59 to ")

    def test_same_day_differences_are_unified_without_a_warning(self, tmp_path):
        text = "order_id,order_date,customer_id,amount\nA1,2025-01-31 10:00,c1,10\nA1,2025-01-31 10:02,c1,5\n"
        df = load_orders(_write_text(tmp_path, text))
        assert df["order_date"].nunique() == 1 and "order_dates_unified" not in _types(df)


class TestMissingIdsAndAmounts:
    """Item 4: rows without an order id or an amount are not kept silently; ids keep every digit."""

    def test_rows_without_order_id_are_dropped_with_their_revenue(self, tmp_path):
        text = "order_id,order_date,customer_id,amount\nA1,2025-01-05,a,100\nA2,2025-01-06,b,50\n,2025-01-07,c,500\n"
        df = load_orders(_write_text(tmp_path, text))
        assert list(df["order_id"]) == ["A1", "A2"] and df["amount"].sum() == 150.0
        assert _warning(df, "rows_dropped_missing_order_id").startswith(
            "Dropped 1 of 3 rows with no order id in 'order_id', revenue 500.00"
        )

    def test_mostly_missing_order_ids_stop_the_load(self, tmp_path):
        text = "order_id,order_date,customer_id,amount\nA1,2025-01-05,a,100\n,2025-01-06,b,50\n,2025-01-07,c,5\n"
        with pytest.raises(ValueError, match="2 of 3 rows have no order id"):
            load_orders(_write_text(tmp_path, text))

    def test_large_numeric_ids_survive_a_blank_cell(self, tmp_path):
        # One blank cell used to turn the column into floats: 9007199254740993 and ...992 became one order.
        text = (
            "order_id,order_date,customer_id,amount\n9007199254740993,2025-01-05,6543210987654321,100\n"
            "9007199254740992,2025-01-06,6543210987654322,50\n,2025-01-07,6543210987654323,30\n"
            "9007199254740995,2025-01-07,,30\n"
        )
        df = load_orders(_write_text(tmp_path, text))
        assert list(df["order_id"]) == ["9007199254740993", "9007199254740992", "9007199254740995"]
        assert list(df["customer_id"].iloc[:2]) == ["6543210987654321", "6543210987654322"]
        assert df.attrs["grain"] == "order"

    def test_leading_zeros_and_mixed_ids_are_kept(self, tmp_path):
        text = "order_id,order_date,customer_id,amount,sku\n00123,2025-01-05,007,10,0042\nA-9,2025-01-06,8,5,42\n"
        df = load_orders(_write_text(tmp_path, text))
        assert list(df["order_id"]) == ["00123", "A-9"]
        assert list(df["customer_id"]) == ["007", "8"] and list(df["sku"]) == ["0042", "42"]

    def test_blank_amount_is_not_a_zero_revenue_order(self, tmp_path):
        text = "order_id,order_date,customer_id,amount\n1,2025-01-05,a,20\n2,2025-01-06,b,\n3,2025-01-07,c,30\n"
        df = load_orders(_write_text(tmp_path, text))
        assert list(df["order_id"]) == ["1", "3"]  # was 3 orders, one with 0 revenue
        msg = _warning(df, "rows_dropped_missing_amount")
        assert msg.startswith("Dropped 1 of 3 rows with no usable amount in 'amount' (blank: 1)")
        assert "rather than as zero-revenue orders" in msg and "1 orders had no other rows" in msg

    def test_blank_line_amount_inside_an_order_keeps_the_order(self, tmp_path):
        text = "order_id,order_date,customer_id,amount\nA1,2025-01-05,a,20\nA1,2025-01-05,a,\n"
        df = load_orders(_write_text(tmp_path, text))
        assert list(df["order_id"]) == ["A1"]
        assert "Every affected order still has other rows" in _warning(df, "rows_dropped_missing_amount")

    def test_blank_quantity_when_amount_is_derived(self, tmp_path):
        text = "order_id,order_date,customer_id,quantity,unit_price\n1,2025-01-05,a,2,10\n2,2025-01-06,b,,500\n"
        df = load_orders(_write_text(tmp_path, text))
        assert list(df["order_id"]) == ["1"] and df["amount"].sum() == 20.0
        assert "(quantity blank: 1)" in _warning(df, "rows_dropped_missing_amount")

    def test_no_usable_amount_at_all_is_an_error(self, tmp_path):
        text = "order_id,order_date,customer_id,amount\n1,2025-01-05,a,\n2,2025-01-06,b,n/a\n"
        with pytest.raises(ValueError, match="No row has a usable amount"):
            load_orders(_write_text(tmp_path, text))


class TestColumnChoice:
    """Item 5: tax, shipping, fee ... columns are never revenue; the choice is ranked and reported."""

    def test_tax_amount_is_never_revenue(self, tmp_path):
        text = (
            "order_id,order_date,customer_id,Tax Amount,Net Amount\n"
            "1,2025-01-05,a,8.00,100.00\n2,2025-01-06,b,4.00,50.00\n"
        )
        df = load_orders(_write_text(tmp_path, text))
        assert df.attrs["amount_source"] == "Net Amount"  # was 'Tax Amount'
        assert df["amount"].sum() == 150.0

    def test_only_excluded_columns_means_no_amount(self, tmp_path):
        text = "order_id,order_date,customer_id,Tax Amount,Shipping Total\n1,2025-01-05,a,8.00,5.00\n"
        with pytest.raises(ValueError, match="missing required columns: \\['amount'\\]"):
            load_orders(_write_text(tmp_path, text))

    def test_ranking_net_subtotal_sales_total(self, tmp_path):
        frame = _generic(
            amount=None,
            Total=[110.0, 55.0, 27.5],
            **{
                "Gross Sales": [105.0, 52.0, 26.0],
                "Shipping Amount": [5.0, 3.0, 1.0],
                "Refund Amount": [0.0, 0.0, 0.0],
                "Net Sales": [100.0, 50.0, 25.0],
            },
        )
        df = load_orders(_write(tmp_path, frame))
        assert df.attrs["amount_source"] == "Net Sales" and df["amount"].sum() == 175.0
        msg = _warning(df, "amount_column_choice")
        assert "Revenue is taken from 'Net Sales' (net)" in msg and "'Gross Sales', 'Total'" in msg
        assert "Shipping" not in msg.split("Preference")[0] and "Refund" not in msg.split("Preference")[0]

    def test_ties_go_to_the_leftmost_column(self, tmp_path):
        frame = _generic(amount=None, **{"Grand Total": [1.0, 2.0, 3.0], "Order Total": [9.0, 9.0, 9.0]})
        assert load_orders(_write(tmp_path, frame)).attrs["amount_source"] == "Grand Total"

    def test_fuzzy_dates_skip_cancellation_and_refund_dates(self):
        df = pd.DataFrame(
            {
                "order_id": ["A1", "A2"],
                "customer_id": ["c1", "c2"],
                "amount": ["10", "20"],
                "Refund Date": ["2025-02-01", "2025-02-02"],
                "Order Placed": ["2025-01-01", "2025-01-02"],
            }
        )
        _df, mapped = _fuzzy_map_columns(df)
        assert mapped.get("Order Placed") == "order_date" and "Refund Date" not in mapped

    def test_fuzzy_quantity_skips_refunded_quantity(self):
        df = pd.DataFrame({"Refunded Quantity": ["1", "0"], "Quantity Ordered": ["2", "3"]})
        _df, mapped = _fuzzy_map_columns(df)
        assert "Refunded Quantity" not in mapped


SHOPIFY_DUP_HEADER = (
    "Name,Email,Financial Status,Currency,Subtotal,Shipping,Taxes,Total,Discount Amount,Created at,"
    "Lineitem quantity,Lineitem name,Lineitem price,Lineitem sku,Cancelled at,Refunded Amount\n"
)
SHOPIFY_DUP_ROWS = (
    "#1001,A@x.com,paid,USD,90.00,5.00,0,95.00,10.00,2025-01-31 23:30:00 -0500,2,Shirt,25.00,S1,,0\n"
    "#1001,,,,,,,,,2025-01-31 23:30:00 -0500,1,Tote,50.00,T1,,\n"
    "#1002,b@x.com,paid,USD,40.00,0,0,40.00,0,2025-02-01 09:00:00 -0500,1,Jacket,40.00,J1,,0\n"
)


class TestDuplicateRows:
    """Item 6: Shopify export artefacts are dropped; generic duplicates are kept and reported."""

    def test_shopify_duplicated_rows_are_dropped(self, tmp_path):
        once = load_orders(_write_text(tmp_path, SHOPIFY_DUP_HEADER + SHOPIFY_DUP_ROWS, "once.csv"))
        twice = load_orders(_write_text(tmp_path, SHOPIFY_DUP_HEADER + SHOPIFY_DUP_ROWS * 2, "twice.csv"))
        assert twice["amount"].sum() == once["amount"].sum() == 130.0
        assert twice["quantity"].sum() == once["quantity"].sum() == 4  # was doubled
        assert twice["discount"].sum() == once["discount"].sum() == 10.0  # was inflated
        assert _warning(twice, "duplicate_rows_dropped").startswith(
            "Dropped 3 rows that exactly repeat an earlier row of the export"
        )
        assert _warning(once, "duplicate_rows_dropped") is None

    def test_shopify_repeated_line_that_the_subtotal_includes_is_kept(self, tmp_path):
        # Same product on two lines of one order: Subtotal 59.90 = 9.98 + 24.96 + 24.96
        text = SHOPIFY_DUP_HEADER + (
            "#8,c@x.com,paid,USD,59.90,0,0,59.90,0,2025-01-18 21:00:00,2,P4.99,4.99,S4.99,,0\n"
            "#8,,,,,,,,,2025-01-18 21:00:00,1,P24.96,24.96,S24.96,,\n"
            "#8,,,,,,,,,2025-01-18 21:00:00,1,P24.96,24.96,S24.96,,\n"
        )
        df = load_orders(_write_text(tmp_path, text))
        assert len(df) == 3 and df["quantity"].sum() == 4 and df["amount"].sum() == pytest.approx(59.90)
        assert (df["discount"] == 0).all()
        assert "Kept 1 line-item rows" in _warning(df, "duplicate_rows_kept")
        assert _warning(df, "duplicate_rows_dropped") is None

    def test_generic_duplicates_are_kept_and_reported(self, tmp_path):
        text = "order_id,order_date,customer_id,amount\n1,2025-01-05,a,100\n2,2025-01-06,b,50\n2,2025-01-06,b,50\n"
        df = load_orders(_write_text(tmp_path, text))
        assert len(df) == 3 and df["amount"].sum() == 200.0
        msg = _warning(df, "duplicate_rows")
        assert msg.startswith("1 rows are exact copies of an earlier row (every column identical) in 1 orders")
        assert "revenue 50.00" in msg

    def test_rows_that_differ_in_any_column_are_not_duplicates(self, tmp_path):
        text = "order_id,order_date,customer_id,amount,sku\n2,2025-01-06,b,50,X\n2,2025-01-06,b,50,Y\n"
        assert "duplicate_rows" not in _types(load_orders(_write_text(tmp_path, text)))


class TestNumericDates:
    """Item 7: YYYYMMDD numbers are dates; nothing is read as epoch nanoseconds; implausible dates are caught."""

    def test_yyyymmdd_with_a_blank_cell(self, tmp_path):
        text = "order_id,order_date,customer_id,amount\n1,20250105,a,20\n2,20250206,b,40\n3,,c,30\n"
        df = load_orders(_write_text(tmp_path, text))
        assert _days(df) == ["2025-01-05", "2025-02-06"]  # was 1970-01-01 for both
        assert "Dropped 1 of 3 rows" in _warning(df, "rows_dropped_missing_date")

    def test_yyyymmdd_written_as_float(self, tmp_path):
        text = "order_id,order_date,customer_id,amount\n1,20250105.0,a,20\n2,20250206.0,b,40\n"
        assert _days(load_orders(_write_text(tmp_path, text))) == ["2025-01-05", "2025-02-06"]

    def test_parquet_float_yyyymmdd_and_epoch_numbers(self, tmp_path):
        pytest.importorskip("pyarrow")
        frame = _generic(order_date=[20250105.0, float("nan"), 20250206.0])
        frame.to_parquet(tmp_path / "f.parquet")
        assert _days(load_orders(str(tmp_path / "f.parquet"))) == ["2025-01-05", "2025-02-06"]
        _generic(order_date=[1736035200, 1736121600, 1736208000]).to_parquet(tmp_path / "e.parquet")
        with pytest.raises(ValueError, match="holds numbers .* not dates"):
            load_orders(str(tmp_path / "e.parquet"))

    def test_implausible_dates_are_dropped_and_reported(self, tmp_path):
        frame = _generic(order_date=["2025-01-05", "1970-01-01", "2025-01-07"])
        frame = pd.concat(
            [frame, _generic(order_id=["A4"], customer_id=["C4"], amount=[5.0], order_date=["2025-01-08"])]
        )
        df = load_orders(_write(tmp_path, frame))
        assert _days(df) == ["2025-01-05", "2025-01-07", "2025-01-08"]
        msg = _warning(df, "implausible_dates")
        assert msg.startswith("Dropped 1 of 4 rows dated outside 1990-01-01 to ")
        assert "'1970-01-01' read as 1970-01-01" in msg and "revenue 50.00" in msg

    def test_mostly_implausible_dates_stop_the_load(self, tmp_path):
        frame = _generic(order_date=["2025-01-05", "1970-01-01", "2205-03-01"])
        with pytest.raises(ValueError, match="probably misread"):
            load_orders(_write(tmp_path, frame))


SHOPIFY_UNDISCOUNTED = (
    "Name,Email,Financial Status,Currency,Subtotal,Shipping,Taxes,Total,Discount Amount,Created at,"
    "Lineitem quantity,Lineitem name,Lineitem price,Lineitem sku\n"
    "#1,a@x.com,paid,USD,34.97,0,0,34.97,0,2025-01-05 10:00:00,1,A,19.99,A\n"
    "#1,,,,,,,,,2025-01-05 10:00:00,1,B,9.99,B\n"
    "#1,,,,,,,,,2025-01-05 10:00:00,1,C,4.99,C\n"
    "#2,b@x.com,paid,USD,0.30,0,0,0.30,0,2025-01-06 10:00:00,1,D,0.10,D\n"
    "#2,,,,,,,,,2025-01-06 10:00:00,1,E,0.20,E\n"
    "#3,c@x.com,paid,USD,10.00,0,0,10.00,0,2025-01-07 10:00:00,1,F,10.00,F\n"
)


class TestAllocationResidue:
    """Item 8: splitting Subtotal leaves no float residue in discounts, and lines still sum to Subtotal."""

    def test_undiscounted_orders_have_exactly_zero_discount(self, tmp_path):
        df = load_orders(_write_text(tmp_path, SHOPIFY_UNDISCOUNTED))
        assert (df["discount"] == 0.0).all()  # was ~1e-17 on some lines, counted as a discounted order
        assert not (df.groupby("order_id")["discount"].sum() > 0).any()
        assert list(df["amount"]) == [19.99, 9.99, 4.99, 0.10, 0.20, 10.00]

    def test_discounted_lines_sum_exactly_to_subtotal(self):
        df = load_orders(SHOPIFY_CSV)
        per_order = df.groupby("order_id")["amount"].sum()
        for order, subtotal in KEPT_SUBTOTALS.items():
            assert round(per_order[order], 2) == subtotal
        assert ((df["amount"] * 100).round(6) % 1 == 0).all()  # whole cents


class TestAdjustments:
    """Item 9: refund/cancellation documents with their own id are flagged, not counted as orders."""

    def test_negative_documents_are_flagged(self, tmp_path):
        text = "order_id,order_date,customer_id,amount\n1001,2025-01-05,a,100\n1002,2025-01-06,b,100\n"
        text += "C1001,2025-01-08,a,-100\n0,2025-01-09,c,0\n"
        df = load_orders(_write_text(tmp_path, text))
        assert df["is_adjustment"].dtype == bool
        assert df.set_index("order_id")["is_adjustment"].to_dict() == {
            "1001": False,
            "1002": False,
            "C1001": True,
            "0": False,  # zero-amount orders are orders
        }
        msg = _warning(df, "adjustment_documents")
        assert msg.startswith("1 documents have a negative total (e.g. 'C1001'), together -100.00")
        assert _warning(df, "negative_amounts") is None

    def test_every_row_of_a_negative_document_is_flagged(self, tmp_path):
        text = "order_id,order_date,customer_id,amount\nC1,2025-01-08,a,-30\nC1,2025-01-08,a,10\n"
        text += "A1,2025-01-08,a,50\nA1,2025-01-08,a,-5\n"
        df = load_orders(_write_text(tmp_path, text))
        assert list(df["is_adjustment"]) == [True, True, False, False]
        assert "1 rows inside orders with a positive total have negative amounts totalling -5.00" in _warning(
            df, "negative_amounts"
        )

    def test_adjustments_are_not_counted_as_orders_without_customers(self, tmp_path):
        text = "order_id,order_date,customer_id,amount,discount\n1,2025-01-05,a,100,40\nC1,2025-01-06,,-80,0\n"
        df = load_orders(_write_text(tmp_path, text))
        assert list(df["is_adjustment"]) == [False, True]
        assert _warning(df, "missing_customer_id") is None

    def test_shopify_frames_carry_the_column(self):
        df = load_orders(SHOPIFY_CSV)
        assert "is_adjustment" in df.columns and not df["is_adjustment"].any()


class TestEmptyFiles:
    """Item 10: empty and header-only files raise a clear ValueError naming the file."""

    def test_header_only(self, tmp_path):
        path = _write_text(tmp_path, "order_id,order_date,customer_id,amount\n", "header.csv")
        with pytest.raises(ValueError, match="header.csv has no order rows: the file contains only a header line"):
            load_orders(path)

    def test_empty_file(self, tmp_path):
        path = _write_text(tmp_path, "", "empty.csv")
        with pytest.raises(ValueError, match="empty.csv has no order rows"):
            load_orders(path)

    def test_shopify_header_only(self, tmp_path):
        path = _write_text(tmp_path, SHOPIFY_DUP_HEADER, "shopify_header.csv")
        with pytest.raises(ValueError, match="has no order rows"):
            load_orders(path)


class TestNumberFormats:
    """Item 11: separators are decided per column, and any interpretation is reported."""

    @pytest.mark.parametrize(
        "values, expected, warning_type",
        [
            (["€1.234", "€2.500", "€999"], [1234.0, 2500.0, 999.0], "ambiguous_number_format"),
            (["1.234,50", "99,95", "12"], [1234.5, 99.95, 12.0], "decimal_comma_numbers"),
            (["1,234", "2,500", "12"], [1234.0, 2500.0, 12.0], "ambiguous_number_format"),
            (["1.234", "12.50", "7"], [1.234, 12.5, 7.0], None),  # '12.50' settles the decimal point
            (["1,234", "12.50", "7"], [1234.0, 12.5, 7.0], None),
            (["¥1,000", "¥2,000", "¥500"], [1000.0, 2000.0, 500.0], None),  # yen has no decimals
        ],
    )
    def test_column_level_reading(self, tmp_path, values, expected, warning_type):
        df = load_orders(_write(tmp_path, _generic(amount=values)))
        assert list(df["amount"]) == pytest.approx(expected)
        number_warnings = {"ambiguous_number_format", "decimal_comma_numbers", "mixed_number_formats"}
        found = [t for t in _types(df) if t in number_warnings]
        assert found == ([warning_type] if warning_type else [])

    def test_ambiguous_reading_is_stated(self, tmp_path):
        msg = _warning(
            load_orders(_write(tmp_path, _generic(amount=["€1.234", "€2.500", "€999"]))), "ambiguous_number_format"
        )
        assert "read with '.' as a thousands separator ('€1.234' = 1234)" in msg and "1,000 times too large" in msg

    def test_zero_decimal_currency_column_settles_dots(self, tmp_path):
        df = load_orders(_write(tmp_path, _generic(amount=["1.000", "2.500", "700"], currency=["JPY"] * 3)))
        assert list(df["amount"]) == [1000.0, 2500.0, 700.0] and _types(df) == []


class TestTimeZones:
    """Item 12: UTC timestamps are flagged; ``timezone`` converts before the local date is taken."""

    def _utc_parquet(self, tmp_path):
        pytest.importorskip("pyarrow")
        frame = _generic(order_date=["2025-01-31 23:30", "2025-02-01 02:00", "2025-02-10 12:00"])
        frame["order_date"] = pd.to_datetime(frame["order_date"]).dt.tz_localize("UTC")
        path = tmp_path / "utc.parquet"
        frame.to_parquet(path)
        return str(path)

    def test_utc_parquet_keeps_utc_clock_and_warns(self, tmp_path):
        df = load_orders(self._utc_parquet(tmp_path))
        assert df["order_date"].iloc[0] == pd.Timestamp("2025-01-31 23:30")
        msg = _warning(df, "timestamps_in_utc")
        assert msg.startswith("3 of 3 order timestamps in 'order_date' are in UTC") and "timezone=" in msg

    def test_timezone_converts_before_taking_the_date(self, tmp_path):
        path = self._utc_parquet(tmp_path)
        new_york = load_orders(path, timezone="America/New_York")
        assert _days(new_york) == ["2025-01-31", "2025-01-31", "2025-02-10"]
        tokyo = load_orders(path, timezone="Asia/Tokyo")
        assert _days(tokyo) == ["2025-02-01", "2025-02-01", "2025-02-10"]
        assert "converted to Asia/Tokyo" in _warning(tokyo, "timezone_converted")
        assert _warning(tokyo, "timestamps_in_utc") is None

    def test_text_offsets_are_converted_with_timezone(self, tmp_path):
        frame = _generic(order_date=["2025-01-31T23:30:00-05:00", "2025-03-15 00:20:00 -0400", "2025-02-28T23:59:59Z"])
        df = load_orders(_write(tmp_path, frame), timezone="Asia/Tokyo")
        assert list(df["order_date"]) == [
            pd.Timestamp("2025-02-01 13:30"),
            pd.Timestamp("2025-03-15 13:20"),
            pd.Timestamp("2025-03-01 08:59:59"),
        ]

    def test_naive_timestamps_are_left_alone_and_reported(self, tmp_path):
        df = load_orders(_write(tmp_path, _generic()), timezone="Europe/Berlin")
        assert _days(df) == ["2025-01-01", "2025-01-02", "2025-01-03"]
        assert "taken as already in store-local time" in _warning(df, "timezone_not_applied")

    def test_unknown_timezone_is_rejected(self, tmp_path):
        with pytest.raises(ValueError, match="Unknown time zone"):
            load_orders(_write(tmp_path, _generic()), timezone="Mars/Olympus")


class TestPerformanceShape:
    def test_large_line_item_file_stays_vectorised(self, tmp_path):
        import time

        n = 200_000
        rng = pd.Series(range(n))
        frame = pd.DataFrame(
            {
                "order_id": "O" + (rng // 2).astype(str),
                "order_date": (pd.Timestamp("2025-01-01") + pd.to_timedelta(rng % 500, unit="D")).astype(str),
                "customer_id": "c" + (rng % 5000).astype(str),
                "amount": ((rng % 97) + 0.5).astype(str),
            }
        )
        path = _write(tmp_path, frame)
        start = time.perf_counter()
        df = load_orders(path)
        elapsed = time.perf_counter() - start
        assert len(df) == n and df.attrs["grain"] == "line_item"
        assert elapsed < 15  # ~0.1 s on a laptop; a per-row Python loop would take far longer
