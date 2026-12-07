# Review JSON

`version` identifies the generating engine. Version `0.4.1` removes
estimated annual impact and replaces the three monthly checks with
`monthly_performance_trend`.

| Top-level field | Content |
| --- | --- |
| `metadata` | Data dates, source, currency, grain, definitions, and totals for the supplied range |
| `data_quality` | Loader and review warnings with `type` and `message` |
| `data_coverage` | Booleans for the 30d, 90d and 365d trailing windows |
| `periods` | One block per requested and covered window |
| `health` | Checks, ranked issues and groups of related flagged checks |
| `action_candidates` | Suggested actions in issue order, with `source_check`, `severity` and `timeline` |

## Source and coverage

- `metadata.data_start` and `data_end` are inclusive. They default to
  observed dates. `--data-start` and `--data-end` declare coverage, and
  `--as-of` excludes later activity. A covered day without rows contributes
  zero sales. A day outside coverage is unknown. Sale files distinguish
  first and last purchase dates from the range of dated activity.
- A window is complete if at most one day per full hundred days falls
  outside coverage. The 30d and 90d windows and every calendar month
  require full coverage. The 365d window allows three days outside it.
- `metadata.currency` is the observed or declared currency, or null.
  Amounts and drivers use the currency's minor unit (two decimals by
  default). A mixed file needs `--only-currency CODE`. The review records
  excluded currencies and row counts in `currency_filtered`.
- Use `revenue_definition` to name the sum. The `revenue_basis` identifies
  supplied amounts, quantity times price, a declared basis, or the
  loader's net sales basis. Report any unknown tax, shipping and refund
  treatment. Use `grain` to distinguish orders, line items and sale rows.

## Period blocks

- `window` gives the dates, days and coverage. `comparison.prior` describes
  the preceding window of the same length. If `comparison.available` is
  false, all change fields and `drivers` are null. Use `comparison.reason`.
  Changes are ratios. A zero prior value with a nonzero current value gives
  a null change, while zero to zero gives zero.
- `summary` gives revenue including adjustments, purchase orders, AOV and
  customers. Orders count distinct purchase IDs. AOV is purchase revenue
  divided by orders and is null without orders. Customers count distinct
  identified buyers.
- `kpi_tree` splits purchase revenue, orders and AOV into new, returning and
  unknown customer groups. The first observed purchase determines the
  customer group for all their orders in the window. Orders without an ID
  belong to unknown and add no customers. Each segment's AOV is null
  without orders. Segment revenue plus adjustments equals summary revenue.
  The three revenue shares use purchase revenue as the denominator and are
  null with `revenue_share_reason` if the base is nonpositive or a segment
  balance is negative.
- `new_vs_returning_comparison` requires a full window of history before the
  prior period. When unavailable, new and returning customer count changes
  and `mix_effect` are null. The block is null if the prior comparison is
  unavailable altogether.
- `drivers.revenue_delta` is current minus prior revenue. Its contributions
  are `volume_effect` (order change at prior AOV), `mix_effect` (shift in
  order share between customer groups valued at their prior AOV), `aov_effect`
  (within-group AOV changes weighted by current order counts), and
  `adjustment_effect` (change in booked adjustments). A newly present group
  uses its current AOV for mix. When mix is unavailable, the AOV term holds
  the whole order value change. Drivers are null if prior purchase revenue
  or order count cannot support a baseline.
- The 365d block adds `repeat_purchase_rate` over the full supplied range
  and `monthly_trend` within the window. Trend rows cover months with
  purchases or adjustments. `days_with_data` counts distinct dates with
  rows. `days_covered` counts days inside the data range and window. A
  cut-off month has `partial: true`. Compare complete months per day.
  `history_days_before_month` and `short_customer_history` qualify each
  month's new customer counts.

## Adjustments

A sales file marks original lines as `purchase` and later refunds,
returns or edits as `post_order` in `row_type`. Rows can share an order ID
and retain their own event dates. Legacy files derive adjustments from
negative order totals and ignore a supplied `is_adjustment` column.
Adjustments contribute to revenue on their recorded dates. They contribute
to product revenue only when supplied as post-order rows with a product
key. Orders, customer metrics, AOV, quantities and baskets use purchases.

Shopify order CSVs reflect status at export time. Cancelled orders are
excluded and reported refunds are undated and undeducted from revenue.
`shopify_historical_status` documents cancellations or refunds after
`--as-of` and refunds without known dates. The sales cache instead keeps
original purchases and books later activity when recorded.

## Health and warnings

- `health.checks` includes `id`, `category`, `severity`, `result` and
  `message`. Scalar checks add `value` and `threshold`. The monthly check
  provides these and a result and message per component under `components`
  (`revenue_per_day`, `orders_per_day`, `aov`). It uses the latest adjacent
  complete calendar months and skips a partial latest month.
- `health.top_issues` lists up to ten, sorted by fail before watch, then
  severity, then descending observed amount when available, then check ID.
  An issue from a check with components names its worst one in `component`. A measured
  currency figure is labelled by `amount_definition` beside
  `measured_amount`. Checks without a measured amount omit both fields.
- `health.clusters` groups themes with two or more flagged checks. Each
  gives a name, member count, check IDs and messages, and suggested
  interpretation and approach. Read the underlying check messages before
  making a finding.
- `data_quality` keeps loader warnings and adds review context such as
  unavailable comparisons, partial periods, poor customer history,
  adjustments and short coverage. Put material gaps beside the figures
  they affect. An empty input produces a CLI error and no review file.
