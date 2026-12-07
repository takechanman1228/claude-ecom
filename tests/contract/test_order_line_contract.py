"""Public order-data examples using the CSV loader and the engine's reporting entry points."""

import csv
import json
from pathlib import Path

import pandas as pd
import pytest
from click.testing import CliRunner

from claude_ecom.cli import cli
from claude_ecom.loader import load_orders
from claude_ecom.product import abc_analysis
from claude_ecom.query import QueryError, run_query
from claude_ecom.review_engine import build_review_data

HERE = Path(__file__).parent
ORDER_LINES = HERE / "order_lines.csv"
EXPECTED = json.loads((HERE / "expected.json").read_text(encoding="utf-8"))
CURRENT = EXPECTED["current"]
PREFERRED = EXPECTED["preferred"]
STORE_ZONE = "America/New_York"


@pytest.fixture(scope="module")
def orders():
    return load_orders(str(ORDER_LINES), only_currency="USD", timezone=STORE_ZONE)


@pytest.fixture(scope="module")
def checks(orders):
    return {check["id"]: check for check in build_review_data(orders)["health"]["checks"]}


@pytest.mark.parametrize(("period", "key"), [("2025-01", "january"), ("2025-02", "february")])
def test_monthly_order_metrics(orders, period, key):
    expected = CURRENT[key]
    output = run_query(orders, period=period, compare="none", metrics=list(expected))
    assert output["metrics"] == expected


def test_product_abc(orders):
    january = orders[orders["order_date"].dt.to_period("M") == pd.Period("2025-01")]
    abc = abc_analysis(january).set_index("sku")
    assert abc["revenue"].to_dict() == CURRENT["january_abc_sku_revenue"]
    assert abc["abc_rank"].to_dict() == CURRENT["january_abc_classes"]


def test_store_local_date_and_currency_exclusion(orders):
    late_dates = orders.loc[orders["order_id"] == "late", "order_date"]
    assert late_dates.dt.date.astype(str).unique().tolist() == [CURRENT["late_purchase_local_date"]]
    selection = next(warning for warning in orders.attrs["load_warnings"] if warning["type"] == "currency_filtered")
    assert selection["excluded"] == [CURRENT["foreign_currency_exclusion"]]


def test_mixed_currencies_require_selection():
    result = CliRunner().invoke(cli, ["query", str(ORDER_LINES), "--timezone", STORE_ZONE, "--period", "all"])
    assert result.exit_code == 2
    error = json.loads(result.stdout)["error"]
    assert error["type"] == "mixed_currency"
    by_currency = {
        item["currency"]: {key: item[key] for key in ("amount", "orders", "rows")} for item in error["currencies"]
    }
    assert by_currency == CURRENT["mixed_currency"]["currencies"]


@pytest.mark.xfail(
    strict=True, raises=QueryError, reason="A declared store currency still requires explicit selection."
)
def test_declared_currency_automatically_excludes_foreign_rows():
    expected = PREFERRED["currency_selection"]
    orders = load_orders(str(ORDER_LINES), currency="USD", timezone=STORE_ZONE)
    output = run_query(orders, period="2025-01", metrics="revenue", compare="none")
    assert output["metrics"]["revenue"] == expected["january_revenue"]
    selection = next(warning for warning in orders.attrs["load_warnings"] if warning["type"] == "currency_filtered")
    assert selection["excluded"] == expected["excluded"]


@pytest.mark.xfail(
    strict=True, raises=AssertionError, reason="Generic order lines use order_date even with processed_at."
)
def test_prefer_purchase_processing_date(orders):
    expected = PREFERRED["purchase_date"]
    purchase = orders.loc[orders["order_id"] == expected["order_id"], "order_date"].item()
    assert purchase.date().isoformat() == expected["date"]


@pytest.mark.xfail(
    strict=True, raises=AssertionError, reason="Legacy lines with the same order ID collapse to one date."
)
def test_legacy_partial_refund_keeps_its_date(tmp_path):
    expected = PREFERRED["legacy_refund"]
    path = tmp_path / "legacy.csv"
    with (
        ORDER_LINES.open(newline="", encoding="utf-8") as source,
        path.open("w", newline="", encoding="utf-8") as target,
    ):
        rows = csv.DictReader(source)
        writer = csv.DictWriter(target, fieldnames=[name for name in rows.fieldnames if name != "row_type"])
        writer.writeheader()
        for row in rows:
            if row["row_type"] == "post_order" and row["order_id"] != expected["order_id"]:
                continue
            del row["row_type"]
            writer.writerow(row)
    orders = load_orders(str(path), only_currency="USD", timezone=STORE_ZONE)
    result = run_query(orders, period="2025-02", metrics="adjustments", compare="none")
    assert result["metrics"]["adjustments"] == expected["february_adjustments"]


@pytest.mark.xfail(strict=True, raises=AssertionError, reason="The query exposes a customer-level split only.")
def test_first_order_revenue_has_its_own_metric(orders):
    expected = {name: value for name, value in PREFERRED["first_order_split"].items() if name != "definition"}
    result = run_query(orders, period="2025-01", metrics="all", compare="none")
    assert {name: result["metrics"].get(name) for name in expected} == expected


@pytest.mark.xfail(
    strict=True, raises=AssertionError, reason="Repeat rate is reported even with low identified revenue."
)
def test_low_identification_withholds_repeat_rate(orders):
    result = run_query(orders, period="2025-02", metrics="repeat_rate", compare="none")
    assert result["metrics"]["repeat_rate"] == PREFERRED["low_identity_coverage"]["february_repeat_rate"]
    assert any("customer" in warning["message"].lower() for warning in result["warnings"])


@pytest.mark.xfail(
    strict=True, raises=AssertionError, reason="Second-order timing includes buyers with short follow-up."
)
def test_second_purchase_timing_requires_mature_buyers(checks):
    expected = PREFERRED["mature_second_purchase"]
    actual = checks["days_to_second_purchase"]
    assert (actual["result"], actual["value"]) == (expected["result"], expected["value"])


@pytest.mark.xfail(strict=True, raises=AssertionError, reason="The top customer decile rounds down instead of up.")
def test_customer_concentration_rounds_the_decile_up(checks):
    assert checks["revenue_concentration_top10"]["value"] == pytest.approx(
        PREFERRED["customer_concentration"]["top_customer_revenue_share"]
    )


@pytest.mark.xfail(strict=True, raises=AssertionError, reason="The basket check has no minimum overall sample size.")
def test_small_basket_sample_withholds_cross_sell_check(checks):
    expected = PREFERRED["small_basket_sample"]
    actual = checks["cross_sell_pair_lift"]
    assert (actual["result"], actual["value"]) == (expected["result"], expected["value"])
