# Health checks

The engine evaluates up to 16 checks once over the supplied data range.
Use each check's `result`, `message`, and `threshold` from `health.checks`
(for `monthly_performance_trend` the thresholds are under `components`).
The engine is the source of the thresholds. A check may be absent when an
optional input is missing. An `na` result carries its reason.

| ID | Measure and scope |
| --- | --- |
| `monthly_performance_trend` | Month-over-month changes in daily revenue, daily order count, and AOV over the same two complete calendar months. The aggregate result is the worst available component. A zero base makes that component unavailable. A fully covered month with no orders has zero orders and no AOV. |
| `repeat_customer_revenue_share` | Share of identified purchase revenue from orders other than each customer's first observed order in the supplied data. This differs from the period KPI tree's customer-level revenue split. Requires at least half of purchase revenue to have a customer ID. A zero share alongside a high repeat rate triggers a data-quality watch. |
| `revenue_concentration_top10` | Revenue from the largest tenth of customers as a share of revenue with a customer ID, with a minimum of one customer. |
| `avg_discount_rate_trend` | Total discounts divided by pre-discount purchase revenue across the data range. |
| `daily_revenue_volatility` | Coefficient of variation of daily purchase revenue on days with orders. |
| `large_order_dependency` | Largest order's share of purchase revenue. The check also gives that order's amount before adjustments. |
| `discounted_order_ratio` | Share of orders with discount above half the observed price precision, after summing discounts within each order. |
| `discount_depth_trend` | Direction of the fitted trend in monthly discount rates across fully covered months with sales. The message gives the months used or the reason the trend is unavailable. |
| `category_margin_variance` | Count of categories with negative gross margin using the supplied cost. Requires cost data. Without categories the check currently passes. |
| `free_shipping_threshold_effectiveness` | Average gap to a proposed threshold among orders just below it, expressed relative to AOV. The message gives the proposed threshold, sample size and share. The check measures a gap and has no input for the shipping policy or observed response. |
| `repeat_purchase_rate` | Share of identified customers with at least two distinct purchases across the full data range. Also shown in the 365d block. Requires at least half of purchase revenue to have a customer ID. Recent customers have had less time to repeat. |
| `days_to_second_purchase` | Median calendar days to the first later-day purchase among 365-day returners. The acquisition window is the prior 365 days with full follow-up. With unconfirmed history, the gap starts at the first observed purchase. |
| `top20_revenue_concentration` | Share of product revenue from the highest-revenue fifth of products, with a minimum of one product. A nonpositive base or a negative product balance makes the share unavailable. |
| `multi_item_order_rate` | Share of purchase orders containing multiple distinct products. |
| `cross_sell_pair_lift` | Count of sufficiently frequent product pairs above the reported lift threshold. Lift compares observed co-purchase frequency to the frequency expected if the products were bought independently. |
| `lifecycle_stage_distribution` | Share of staged products classed as declining by the slope of daily revenue across their most recent fully covered months with sales. Months without sales are skipped. With nonpositive mean daily revenue, a falling slope gives decline and other slopes yield no stage. |

Basket checks need multiple **purchase** rows per order in the file. Post-order
events can contribute to product revenue when they carry a product key.
For definitions of the dates, adjustment roles and customer segments, see
the [review schema](review-schema.md).

When applying check markers, use the monthly performance result on the
revenue overview, repeat revenue and repeat purchase checks on the returning
branch, discount checks on discounts, and product checks on product mix.
Leave the unidentified-customer branch unscored.
