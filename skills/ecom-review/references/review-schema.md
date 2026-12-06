# review.json Schema

The data contract between the Python engine and the review. Every field
below exists in the output; a value that could not be computed is `null`,
never a guess. Do not invent data that is not here.

```jsonc
{
  "version": "0.3.1",

  // --- Metadata: state these, never assume them ---
  "metadata": {
    "generated_at": "2026-03-05T18:00:00",
    "data_start": "2025-01-01",          // first day the data covers: --data-start, else the first order date
    "data_end": "2025-12-31",            // last day the data covers: --as-of or --data-end, else the last order date
    "first_order_date": "2025-01-01",    // first order in the file
    "last_order_date": "2025-12-31",     // last order analysed (on or before --as-of)
    "declared_data_start": null,         // --data-start as given, or null
    "declared_data_end": null,           // --data-end as given, or null
    "as_of": null,                       // --as-of as given, or null; orders after it are ignored everywhere
    "total_orders": 5784,                // includes orders with no customer id; adjustments are not orders
    "total_customers": 2765,             // distinct customer ids; orders with no customer id add none
    "total_revenue": 1383651,            // includes revenue from orders with no customer id, and adjustments
    "total_adjustments": -12400,         // value of post-order rows or legacy adjustment documents (0 when none)
    "adjustment_count": 31,              // distinct order ids on adjustment rows
    "currency": "JPY",                   // ISO code | null (unknown — do not assume one)
    "revenue_basis": "net_sales",        // "net_sales" | "net_sales_incl_tax" | "quantity_x_price" | "declared" | "as_supplied"
    "revenue_definition": "Net sales after discounts, before tax and shipping",
    "grain": "line_item",                // "line_item", "order" or "sale"
    "new_customer_definition": "First order in the supplied data falls inside the period",
    "adjustment_definition": "Rows of order ids whose amounts sum to a negative total: ..."
  },

  // --- Data quality warnings (empty array = no issues) ---
  "data_quality": [
    // Entries appear only when the issue was detected. Each has "type" and "message".
    // Loader warnings come first and keep the loader's type, e.g. from a Shopify export:
    // { "type": "orders_excluded", "message": "Excluded 2 of 9 orders that never became a sale: ..." }
    // { "type": "refunds_not_deducted", "message": "2 orders have refunds totalling 69.00 USD (17.8% of net sales). ..." }
    // { "type": "missing_customer_id",
    //   "message": "1 of 7 orders have no email (net sales 20.00 USD). They count toward revenue and orders but cannot be attributed to a customer." }
    // Then the engine's own entries:
    // { "type": "new_vs_returning_comparison_unavailable", "period": "30d",
    //   "message": "30d: The prior 30-day window starts 15 days after the first order date (2025-01-13), ... new_customers_change, returning_customers_change and drivers.mix_effect are null; ..." }
    // { "type": "comparison_unavailable", "period": "365d", "prior_days_covered": 36, "prior_days": 365,
    //   "message": "365d: no period-over-period comparison. ..." }
    // { "type": "short_customer_history", "period": "365d", "months": ["2025-01", "2025-02", "2025-03"],
    //   "message": "365d monthly_trend: 2025-01 to 2025-03 have less than 90 days of order data before them ..." }
    // { "type": "partial_period", "period": "2026-02", "days_with_data": 5, "days_covered": 5,
    //   "message": "Latest month (2026-02) is inside the data for 5 of its 28 days and has orders on 5 of them, so it is treated as partial and the month-over-month checks leave it out." }
    // { "type": "declared_data_range", "message": "The data is treated as covering 2024-12-01 to 2025-12-31 (--data-start); orders run from 2025-01-03 to 2025-12-31. ..." }
    // { "type": "as_of", "message": "Data after 2025-12-31 (--as-of) is ignored everywhere: ..." }
    // { "type": "adjustments", "count": 31, "amount": -12400,
    //   "message": "31 refund or cancellation document(s) with their own order id ... are included in revenue as adjustments ..." }
    // { "type": "short_data_span", "days": 75, "message": "Data spans only 75 days. ..." }
    // { "type": "limited_data_span", "days": 364, "message": "Data spans 364 days (<1 year). ..." }
  ],

  // --- Data coverage: which trailing windows the data fully covers ---
  "data_coverage": {
    "30d": true,       // true when every one of the last 30 days lies inside data_start..data_end
    "90d": true,       // same for the last 90 days
    "365d": true       // same for the last 365 days, of which at most 3 may lie outside
  },

  // --- Period metrics (one block per covered period) ---
  "periods": {
    "30d": {
      "window": {                       // the dates this block describes
        "start": "2025-12-02", "end": "2025-12-31",
        "days": 30, "days_covered": 30, "coverage": 1.0, "complete": true
      },
      "comparison": {                   // can this period be compared with the one before it?
        "available": true,
        "prior": {                      // the prior window and how much of it the data covers
          "start": "2025-11-02", "end": "2025-12-01",
          "days": 30, "days_covered": 30, "coverage": 1.0, "complete": true
        },
        "reason": null                  // sentence explaining why, when available is false
      },
      "summary": {
        "revenue": 96800,               // net of adjustments: 98,000 of orders less 1,200 of refunds
        "revenue_change": -0.003,       // vs prior 30d; null when comparison.available is false
        "adjustments": -1200,           // adjustments booked in the window (0 when none)
        "orders": 412,                  // adjustments are not orders
        "orders_change": -0.03,
        "aov": 238,                     // revenue before adjustments / orders (98,000 / 412); null without orders
        "aov_change": -0.001,
        "customers": 287,
        "customers_change": -0.05
      },
      "kpi_tree": {
        "new_customer_revenue": 38000,
        "new_customer_revenue_share": 0.388,    // of revenue before adjustments; null with revenue_share_reason
        "new_customers": 95,
        "new_customers_change": -0.08,
        "new_customer_orders": 95,
        "new_customer_aov": 400,                // null when the segment has no orders
        "returning_customer_revenue": 60000,
        "returning_customer_revenue_share": 0.612,
        "returning_customers": 192,
        "returning_customers_change": -0.03,
        "returning_customer_orders": 317,
        "returning_customer_aov": 189,          // null when the segment has no orders
        "unknown_customer_revenue": 0,          // orders with no customer id: neither new nor returning
        "unknown_customer_revenue_share": 0.0,  // the three shares add up to 1
        "unknown_customer_orders": 0,           // the three _orders add up to summary.orders
        "adjustments": -1200,                   // new + returning + unknown revenue + adjustments = summary.revenue
        "adjustment_count": 4,
        "revenue_share_reason": null            // sentence explaining why the three shares are null, when they are
      },
      "drivers": {                      // null when comparison.available is false or the prior window had no revenue
        "revenue_delta": -300,          // revenue minus prior revenue; the four effects add up to it exactly
        "volume_effect": -3000,         // change in order count, valued at the prior AOV
        "mix_effect": 1900,             // shift in the share of orders between new, returning and no-customer-id orders; can be null
        "aov_effect": 1000,             // change in AOV within those segments
        "adjustment_effect": -200       // change in adjustments between the windows; 0 when there are none
      },
      "new_vs_returning_comparison": {  // can new/returning counts be compared? null when comparison.available is false
        "available": true,
        "history_days": 304,            // days of data before the prior window starts
        "reason": null                  // sentence explaining why, when available is false
      }
    },
    "90d": { /* same structure */ },
    "365d": {
      /* same structure as 30d (window, comparison, summary, kpi_tree, drivers, new_vs_returning_comparison) plus: */
      "repeat_purchase_rate": 0.38,   // only in 365d block; computed over the whole data range
      "monthly_trend": [
        { "month": "2025-01", "revenue": 95000, "adjustments": 0, "orders": 420, "aov": 226, "customers": 310, "new_customers": 180, "returning_customers": 130, "history_days_before_month": 0, "days_with_data": 31, "days_covered": 31 },
        // ... only months with orders or adjustments (no zero-fill); aov is null in a month with adjustments but no orders
        { "month": "2025-12", "revenue": 101000, "adjustments": -150, "orders": 425, "aov": 238, "customers": 296, "new_customers": 98, "returning_customers": 198, "history_days_before_month": 334, "days_with_data": 31, "days_covered": 31 }
        // A month not wholly inside the data range and the 365-day window also has "partial": true, e.g. when the data ends on 5 February:
        // { "month": "2026-02", "revenue": 500, "adjustments": 0, "orders": 5, "aov": 100, "customers": 5, "new_customers": 0, "returning_customers": 5, "history_days_before_month": 396, "days_with_data": 5, "days_covered": 5, "partial": true }
      ]
    }
  },

  // --- Health checks (powers 🟢/🟡/🔴 markers) ---
  "health": {
    "checks": [
      {
        "id": "monthly_revenue_trend",   // internal only, never expose
        "category": "revenue",
        "severity": "high",
        "result": "watch",              // pass | watch | fail | na
        "message": "MoM revenue growth: -3.8% (average revenue per day, 2025-12 vs 2025-11)",
        "value": -0.038,                // null when result is na; a word for discount_depth_trend
        "threshold": 0.0                // "stable" for discount_depth_trend
      }
      // ... more checks
    ],
    "top_issues": [
      // Fail and watch checks only. Sorted by severity, then fail before watch,
      // then by estimated_annual_impact. Max 10.
      {
        "id": "multi_item_order_rate",
        "category": "product",
        "severity": "medium",
        "result": "fail",
        "message": "Multi-item order rate: 0.0%",
        "estimated_annual_impact": 77573  // coarse estimate; a watch is half a fail
      }
      // ...
    ],
    "clusters": [
      // Themes with two or more checks on watch or fail; [] when none. In this order when several are active:
      // Discount Dependency, Assortment & Merchandising Misfit, Customer & LTV Engine Weakness, Revenue Concentration Risk.
      {
        "name": "Assortment & Merchandising Misfit",
        "count": 2,
        "checks": ["multi_item_order_rate", "lifecycle_stage_distribution"],  // worst first; internal ids, never expose
        "related_issues": "Multi-item order rate: 0.0%, Decline-stage products: 40.0%",  // their messages, same order
        "hypothesis": "2 assortment/merchandising checks flagged, suggesting the catalog is misaligned ...",
        "approach": "Do SKU rationalization with clear roles (hero/core/seasonal); ..."
      }
    ]
  },

  // --- Pre-computed action candidates ---
  "action_candidates": [
    {
      "action": "Introduce product bundles to increase multi-item orders",
      "source_check": "multi_item_order_rate",  // internal reference
      "severity": "medium",
      "estimated_annual_impact": 77573,
      "timeline": "this_quarter"        // critical: this_week | high: this_month | medium: this_quarter
    }
    // ... one per top issue, in the same order; max 10
  ]
}
```

## Schema Rules

**Coverage and comparison**

- `data_start`..`data_end` is the data range. It runs from the first to the
  last order date unless the caller declared the export's real range with
  `--data-start` / `--data-end` (the declared range must contain every
  order), and `--as-of` ends it on that date, dropping every later order
  from every figure. Days inside the range without orders had zero sales;
  days outside it are unknown. `declared_data_start`, `declared_data_end`
  and `as_of` say which of these the caller set, and `data_quality` then
  carries a `declared_data_range` or `as_of` entry.
- A window is complete when at most one day per full hundred of its days
  lies outside the data range: none for windows under 100 days (the 30d and
  90d windows and every calendar month), three for the 365d window. The
  rule applies to the current window, the prior window and the months of
  the month-over-month checks alike. A missing day inside a short window
  would be read as a day of zero sales and move the comparison by a few
  percent on its own, which is why the allowance is so small.
- `periods` only contains keys for periods where `data_coverage` is `true`,
  that is, whose own trailing window is complete. Thirty days of data is
  enough to report `30d`; it is not enough to compare it with anything.
- Each period block says separately whether a comparison is possible:
  `comparison.available` is `true` only when the *prior* window of the same
  length is also complete. When it is `false`, every `_change` field
  in `summary` and `kpi_tree` is `null` and `drivers` is `null`;
  `comparison.reason` explains why (how many of the prior window's days the
  data covers, and how to declare the range when the export does cover the
  missing days), and `data_quality` carries a `comparison_unavailable` entry
  for that period.
- Days outside `data_start`..`data_end` are unknown, not zero. Report the
  period's own figures and say that no comparison can be made; never derive
  a growth rate from a partly covered window or from `total_revenue`.
- A `_change` field can also be `null` while `comparison.available` is
  `true`: the prior value was zero and the current one is not, so a
  proportional change is undefined (zero to zero is `0.0`).
- `new_customers_change` and `returning_customers_change` have a further
  condition, reported in `new_vs_returning_comparison`. A customer is new
  when their first order in the supplied data falls inside the window, so a
  prior window that starts soon after `data_start` counts customers who
  bought before the data begins as new, while the current window has more
  history to judge them by. The two counts are compared only when at least
  one window length of data precedes the prior window (`history_days` is at
  least the window's days). Otherwise `available` is `false`, `reason` says
  why, these two changes and `drivers.mix_effect` are `null` while revenue,
  orders, AOV and customers keep their changes, and `data_quality` carries a
  `new_vs_returning_comparison_unavailable` entry for that period. The block
  is `null` when `comparison.available` is `false`.
- `_change` fields are proportional change vs the prior period
  (0.08 = +8%). The file never contains `NaN` or `Infinity`.

**Drivers**

- `drivers` splits `revenue_delta` (revenue minus prior revenue) into four
  parts that add up to it exactly, each rounded to the currency's minor unit. The segments are
  new customers, returning customers and orders with no customer id, as in
  the KPI tree. The first three parts work on revenue before adjustments;
  `adjustment_effect` is the change in adjustments between the two windows
  (more refunds booked this window make it negative), and it is 0 when the
  data has none.
- `volume_effect` is the change in the number of orders, valued at the prior
  window's AOV.
- `mix_effect` is the change in AOV caused by the shift in the share of
  orders between the segments, with each segment valued at its own prior
  AOV. It is negative when orders move towards the segment with the lower
  order value, for example from returning to new customers. A segment with
  no orders in the prior window counts at its current AOV, so its arrival is
  part of the mix.
- `aov_effect` combines the changes in segment AOVs, weighted by the
  respective segment order counts in the current window.
- `mix_effect` is `null` when `new_vs_returning_comparison.available` is
  `false`, because the prior window's split between new and returning
  customers is then judged on too little history and a shift between them
  would be an artefact. `aov_effect` then holds the whole change in AOV, and
  `volume_effect + aov_effect + adjustment_effect` equals `revenue_delta`.
- `drivers` is `null` when `comparison.available` is `false`, or when the
  prior window had no order revenue or no orders.

**Metadata**

- `currency` is an ISO code read from the data or declared with `--currency`
  when the data lacks one. Use `null` when unknown. Revenue, AOV and revenue
  drivers are rounded to the minor unit (e.g. 0 decimals for JPY, 3 for KWD,
  2 by default).
- A mixed-currency file requires `--only-currency CODE` to generate a review.
  Without a selection, the CLI reports rows, orders and amount per currency
  and exits without writing a report. A selected review includes a
  `currency_filtered` entry in `data_quality` with `currency`, `excluded_rows`
  and the source rows excluded per currency in `excluded`.
- `revenue_definition` describes what `revenue` sums. With
  `revenue_basis: "as_supplied"` the amount column was used as given and
  its tax, shipping and refund treatment is unverified — say so. The same
  goes for `"quantity_x_price"` (quantity times unit price, with order-level
  discounts, tax and shipping unknown) and `"declared"` (the definition the
  user gave, not checked by the loader). `"net_sales_incl_tax"` is net sales
  with tax included in the prices.
- `grain` identifies line items, orders or sales. Orders, AOV and repeat
  purchase are always computed per order. For sale files, `source_format`
  and `timezone` describe the origin of the data and the local event dates.
- New vs returning follows `new_customer_definition`: history before
  `data_start` is invisible, so with a recent `data_start` long-standing
  customers appear as new.
- In sale files, `first_order_date` and `last_order_date` identify the
  first and last purchase dates in the analysis. Coverage includes all dated
  events. Post-order activity, declared coverage or `--as-of` can extend
  `data_end` beyond the last purchase.

**Historical Shopify status**

- Shopify order CSVs use the order status at export time. For a review with `--as-of`,
  `data_quality` includes a `shopify_historical_status` entry when affected
  orders were cancelled or refunded after the cutoff or have undated refunds.
  `count` and `amount` report the number and order sales of confirmed later
  events, counting each order once. `undated_refund_count` and
  `undated_refund_order_sales` describe orders with refunds of unknown timing. Later cancellations still exclude the order, and refunds
  are reported without deducting them from sales.
- Shopify sales Parquet keeps cancelled orders on their processed dates and
  their reversals on the dates Shopify records them. The
  `shopify_order_status` warning covers the full source ledger and reports
  how many cancelled orders retain nonzero net sales, their net amount, and
  known voided and expired order counts. Financial status is informational.

**Adjustments**

- A sale file uses `row_type`: `purchase` rows record the original
  purchase, and `post_order` rows record refunds, returns and edits on their
  event dates. Both can share an order id. For files without `row_type`, the
  loader derives `is_adjustment` from negative order totals. A supplied
  `is_adjustment` column is ignored with an `ignored_is_adjustment` warning.
- Adjustments count in revenue and are shown in `metadata.total_adjustments`,
  `summary.adjustments`, `kpi_tree.adjustments` and each month in
  `monthly_trend`. `adjustment_count` counts distinct order ids on adjustment
  rows.
- Orders, customers, first purchase dates, repeat purchase, purchase intervals,
  units and baskets use purchase rows. AOV divides purchase revenue by
  orders. Sale files include post-order amounts in product revenue based on
  the recorded product. Legacy adjustment documents contribute only to
  overall revenue and adjustment figures.

- In `kpi_tree`, new + returning + unknown customer revenue + `adjustments`
  equals `summary.revenue`. The three revenue shares are taken of revenue
  before adjustments, so they lie between 0 and 1 and add up to 1. They are
  all `null` when that base is zero or negative, or when a segment's revenue
  is negative (credits that are not marked as adjustments), and
  `revenue_share_reason` then says why.
- `data_quality` carries an `adjustments` entry with their `count` and
  `amount` whenever the data has any.

**Orders without a customer id**

- Rows with no customer id (for example Shopify orders placed without an
  email) count toward `revenue`, `orders` and `aov`, and toward
  `total_orders` and `total_revenue`, but belong to no customer. They are
  left out of `customers`, `total_customers`, the new and returning counts
  and the customer counts in `monthly_trend`.
- In `kpi_tree` they appear as `unknown_customer_revenue`, its share and
  `unknown_customer_orders`, so new + returning + unknown revenue +
  `adjustments` equals `summary.revenue` and the three shares add up to 1.
  The two segment AOVs exclude these orders, and the engine gives no change
  for them.
- `new_customer_orders`, `returning_customer_orders` and
  `unknown_customer_orders` add up to `summary.orders`. All lines use the
  first non-missing customer ID for their order. A conflict produces an
  `order_customer_conflict` warning. A segment with no orders in the window
  has a `null` AOV, and `summary.aov` is
  `null` for a window with no orders.
- `data_quality` carries a `missing_customer_id` entry whenever such rows
  exist. `repeat_customer_revenue_share` and `revenue_concentration_top10`
  are taken over revenue that has a customer id, and their message then
  states the share that has none.

**Monthly trend**

- `monthly_trend` contains only months with orders or adjustments inside
  the trailing 365 days (no zero-fill).
- `days_with_data` is the number of distinct order dates; `days_covered` is
  the number of the month's days that fall inside both the 365-day window
  and the data's date range.
- `"partial": true` marks a month that is not wholly inside the data range
  and the window (the data or the window starts or ends inside it), so some
  of its days have unknown sales. Do not compare a partial month with a full
  one. A month inside the range with few order days is not partial: its days
  without orders had zero sales.
- Months have different lengths, so compare their revenue and orders per
  day (divide by `days_covered`) rather than by their totals.
- `history_days_before_month` is the number of days of data before the
  first day the entry covers (the first of the month, or the window start
  when the window begins mid-month). A customer is new in a month when their
  first order in the data falls in it, so the first months of a file count
  customers who bought before the data starts as new, and their
  `new_customers` are inflated. When any month has less than 90 days of
  history, `data_quality` carries one `short_customer_history` entry that
  lists those months. Do not read a fall in new customers across them as
  weaker acquisition. The 90 days follow the `days_to_second_purchase`
  check, which fails at 90 days or more: most returning customers of a store
  with healthy repeat behaviour come back within that time, so with less
  history many of a month's returning customers have their earlier order
  outside the data.

**Health checks**

- `health.checks` contains every check result; `health.top_issues` is a
  filtered/sorted subset (fail and watch only, max 10, sorted by severity,
  then fail before watch, then estimated impact).
- Month-over-month checks (`monthly_revenue_trend`, `aov_trend`,
  `order_count_trend`) compare the latest calendar month with the month
  before it. Revenue and order count are compared as averages per day of
  each month, so months of different length compare fairly, and the
  messages say so ("average revenue per day, 2025-12 vs 2025-11"); AOV is
  compared as it is. The latest month is skipped, and the two months before
  it are compared instead, when the data range ends before the month does;
  the messages then end with "(partial month excluded)" and `data_quality`
  carries a `partial_period` entry. Both compared months must lie wholly
  inside the data range and be next to each other on the calendar. When
  they are not, all three are `na` and their messages give the same reason,
  for example "not evaluated, 2025-01 is only partly covered by the data" or
  "undefined (no orders in base month 2025-02)". Each of the three is also
  `na` on its own when its base month's value is zero ("undefined (zero base
  month 2025-02)").
- `result: "na"` means the check could not be evaluated; it is not a pass.
- `estimated_annual_impact` is a coarse estimate, mostly a fixed share of
  revenue by severity, with a watch at half a fail; see
  [impact-formulas.md](impact-formulas.md). The revenue it starts from is
  the data's total scaled to one year: total revenue times 365 divided by
  the days the data spans, counting both the first and the last order date.
  A shorter span is scaled up and a longer one down.
- `health.clusters` lists the finding clusters that are active: those with
  two or more checks on watch or fail. Each gives the `checks` involved
  (worst first: by severity, then fail before watch), their messages in
  `related_issues`, and a one-line `hypothesis` and `approach`. The list is
  empty when no cluster is active. How to use them is in
  [finding-clusters.md](finding-clusters.md).
- `action_candidates` holds one entry per top issue, in the same order, with
  a `timeline` set by severity alone. They are suggestions from Python;
  refine, merge, and rewrite them in business language for the report.

**Data quality**

- The engine adds these types: `declared_data_range` (the caller declared
  the range with `--data-start` / `--data-end`), `as_of` (orders after that
  date were ignored), `adjustments` (with `count` and `amount`),
  `comparison_unavailable` and
  `new_vs_returning_comparison_unavailable` (each with the `period`),
  `short_customer_history` (the first months of `monthly_trend`, listed in
  `months`), `partial_period` (the latest month, skipped by the
  month-over-month checks, with the days the data covers and the days with
  orders), `short_data_span` (under 90 days) or `limited_data_span` (90 to
  364 days), and `missing_customer_id` when the loader has not already
  reported it. The span counts both the first and the last order date, so
  data from 1 January to 31 December spans 365 days.
- A file with no order rows (empty, or a header line only) produces no
  review.json: `ecom review` stops with a one-line error and a non-zero exit
  status.
- Loader warnings come first and keep the loader's own type. A Shopify
  export with cancelled orders, refunds and orders without an email gives
  `orders_excluded`, `refunds_not_deducted` and `missing_customer_id`; the
  full list is the `_add_warning` calls in `skills/ecom/engine/claude_ecom/loader.py`. A loader
  warning that arrives as plain text has the type `load_warning`.
- When `data_quality` is non-empty, put each warning that affects a
  conclusion next to that conclusion, and list them in Data Notes.
