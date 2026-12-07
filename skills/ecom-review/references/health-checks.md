# Health checks

What each check in `health.checks` measures, the thresholds the engine
applies, and how far each result can be trusted. The thresholds here are the
ones in the code. For ranges by store vertical, see
[benchmarks.md](../../ecom/references/benchmarks.md).

## How the checks work

Each check returns `pass`, `watch` or `fail`, or `na` when the data lacks
what it needs. Leave `na` checks out of the review, apart from a line in the
data notes if the missing column matters (for example, no discount column).

The checks are evaluated once over the whole data range, not per window.
The data range runs from the first to the last order date, unless the
caller declared a wider one with `--data-start` and `--data-end` (an export
that covers days without orders); `--as-of` ends it early, and orders after
that date are ignored by every check. The range is in `metadata.data_start`
and `metadata.data_end`.

The month-over-month checks compare the latest calendar month with the one
before it. A calendar month counts only when every one of its days lies
inside the data range, because a day outside the range has unknown sales,
while a day inside it without orders had none. A latest month cut short by
the end of the data is skipped in favour of the two months before it, and
the messages then end with "(partial month excluded)". The two months must
both be whole and next to each other on the calendar; when they are not, all
three checks are `na` and give the same reason in their messages.

Adjustments include post-order activity in sale files and refund or
cancellation documents in generic files. They count in revenue on their
recorded dates. Order counts, AOV, repeat purchases, intervals, customer
segments, discounts and basket checks use purchase rows. Product revenue
checks include attributable post-order activity from sale files. Product
revenue concentration is undefined if a product has negative net revenue
or the total is nonpositive.

`severity` (critical, high, medium) is the engine's view of how much a
failing check matters. It orders `health.top_issues` (fail ahead of watch
within a severity), sets the default timeline of `action_candidates`, and
sets the engine's `estimated_annual_impact`: a fixed share of annual revenue
by severity, with a watch result estimated at half a fail (only
`avg_discount_rate_trend` has its own formula). It is not a score, and the
review reports signals, not scores or check ids.

Discount checks need a discount column, the margin check needs a cost
column, and the product checks need a SKU or product name column. A check
whose column is missing is absent or `na`. The margin check finds negative
margins only by category, so without a category column it passes by
default. `multi_item_order_rate` and `cross_sell_pair_lift` also need line
items: a file with one row per order holds one product per order, so both
are `na` there instead of reading zero.

## Revenue checks

| Check | Severity | Pass | Watch | Fail |
|---|---|---|---|---|
| `monthly_revenue_trend` | high | latest month-over-month change in revenue per day above 0% | 0% to -5% | -5% or worse |
| `aov_trend` | high | month-over-month AOV change above -5% | -5% to -10% | -10% or worse |
| `order_count_trend` | high | month-over-month change in orders per day above -5% | -5% to -10% | -10% or worse |
| `repeat_customer_revenue_share` | critical | 30% or more of revenue from repeat orders | 20-30% | below 20% |
| `revenue_concentration_top10` | medium | top 10% of customers bring under 60% of revenue | 60-80% | 80% or more |
| `avg_discount_rate_trend` | high | average discount rate under 15% | 15-25% | 25% or more |
| `daily_revenue_volatility` | medium | coefficient of variation of daily revenue under 0.5 | 0.5-0.8 | 0.8 or more |
| `large_order_dependency` | medium | largest single order under 5% of revenue | 5-10% | 10% or more |
| `discounted_order_ratio` | high | under 40% of orders carry a discount | 40-60% | 60% or more |
| `discount_depth_trend` | critical | monthly discount rate stable or decreasing | increasing | (never fails; `na` with fewer than three whole months) |
| `category_margin_variance` | medium | no category with negative gross margin | one category | two or more |
| `free_shipping_threshold_effectiveness` | high | potential AOV lift of 10% or more | 5-10% | under 5% (`na` with fewer than 10 orders, or under 5% of orders, just below the level) |

Notes on reading them:

- **`monthly_revenue_trend`, `aov_trend`, `order_count_trend`** rest on one
  pair of months. A seasonal store fails them every year after its peak, so
  read them next to the 90d and 365d windows before calling a decline. Read
  the two driver checks together: they say whether a revenue change came from
  volume or from order value. Revenue and order count are compared per day
  of each month (the month's total divided by its number of days), so a
  28-day February after a 31-day January is not read as a 9.7% fall; the
  messages say "average revenue per day" and "average orders per day". AOV
  is already a ratio and is compared as it is. Each of the three is `na` when its base
  month's value is zero (for revenue and AOV, a month whose orders net to no
  revenue), because a change from zero is undefined; the message then says
  "undefined (zero base month ...)". A month inside the data with no orders
  at all is a zero base for all three ("undefined (no orders in base month
  ...)").
- **`repeat_customer_revenue_share`** is the share of order revenue with a
  customer id that comes from orders placed after the customer's first order
  day in the data. It is `na` when no order revenue has a customer id, as in
  a file without orders, because a share of nothing is not 0%. A short export understates it, because earlier first
  orders are not in the file. A value of zero alongside a high repeat
  purchase rate is reported as a watch and is a data problem (customer ids
  probably do not link orders), not a business finding.
- **`revenue_concentration_top10`** is the revenue of the top tenth of
  customers divided by the revenue that has a customer id. For both this
  check and the one above, revenue from orders with no customer id is left
  out, and the message then states its share of total revenue. The top group
  is never smaller than one customer, so a store with fewer than ten
  customers is measured on its single largest customer, and the message says
  so ("the top 1 of 4 customers"). `top20_revenue_concentration` does the
  same with fewer than five products.
- **`avg_discount_rate_trend`** measures the level, despite its name: total
  discounts divided by revenue before discounts, over the whole range. The
  direction is `discount_depth_trend`, which fits a line through the monthly
  discount rates of the calendar months that lie wholly inside the data
  range, and reports `increasing` when the slope exceeds half a percentage
  point a month. Each month sits at its true place on the calendar, so a
  month without sales leaves a gap instead of pulling its neighbours
  together, and a month the data covers only in part is left out, because a
  few days can carry an unusual promotion. It needs three such months with
  sales; with fewer it is `na`, and the message gives the number. Its value
  is the word, not a number, and the message names the months used.
- **`discounted_order_ratio`** counts an order as discounted when its
  discount, summed over its lines, exceeds half the smallest currency unit
  the data is written in. That unit is read from the order totals (1 for a
  store priced in whole yen, 0.01 for one priced in cents), so float residue
  such as 0.0000001 never makes an order count as discounted, and no
  currency is assumed.
- **`daily_revenue_volatility`** is computed over days that had at least one
  order. For a store with many days without orders it understates volatility.
- **`large_order_dependency`** compares the largest order with order revenue
  (before adjustments) for the whole data range, so over a long range it almost always passes. It
  catches a store or period dominated by a single wholesale-sized order.
- **`category_margin_variance`** uses cost data as supplied. Check that cost
  is per line and in the same currency before reporting a negative margin.
- **`free_shipping_threshold_effectiveness`** does not know the store's
  actual free-shipping threshold. It proposes one at 1.2 times the median
  order value, rounded to three significant figures and to no less than one
  currency unit (for example 30,900 or 60), and shows it in the message. Its
  value is the average gap between that level and the orders sitting up to
  20% below it, divided by AOV: how far those orders would have to climb.
  The message also states how many orders sit in that band and what share of
  all orders they are, because the value alone does not say whether a
  threshold there would reach many orders or a handful. The check is `na`
  when the band holds fewer than 10 orders or less than 5% of all orders:
  the average gap of a few orders is noise, and a level that only a sliver of
  orders sits under would barely move AOV whatever the gap. A low result
  means the orders just under the proposed level are already close to it; it
  does not mean an existing threshold is failing. Use it as a prompt to look
  at the threshold, and do not build a finding on it alone.

## Customer checks

| Check | Severity | Pass | Watch | Fail |
|---|---|---|---|---|
| `repeat_purchase_rate` | critical | 25% or more of customers have two or more orders | 15-25% | under 15% |
| `days_to_second_purchase` | high | average gap from a customer's first to second order under 60 days | 60-90 days | 90 days or more |
| `champions_loyal_share` | medium | 20% or more of customers are Champions or Loyal | 10-20% | under 10% |
| `at_risk_segment_share` | high | under 25% of customers are At Risk | 25-35% | 35% or more |
| `lost_segment_share` | medium | under 30% of customers are Lost | 30-45% | 45% or more |

Notes on reading them:

- **`repeat_purchase_rate`** counts every customer with an order in the
  data, including those who first bought last week and have had no time to
  return. A refund document is not a second order, so a customer who bought
  once and was refunded is a one-time buyer. The check is `na` when no order
  has a customer id, as in a file without orders. In a
  growing store or a short export it understates true repeat behaviour, so
  say so when most customers are recent. This is also the figure reported as
  `repeat_purchase_rate` in the 365d block.
- **`days_to_second_purchase`** is the mean number of calendar days between
  the dates of a customer's first and second order in the data, over
  customers with two or more orders. An order at 23:00 and another at 01:00
  the next morning are one day apart, the same count the purchase interval
  and the RFM recency use. It counts orders, not rows, so two lines of one order are not
  a second purchase. It is a mean, so a few very long gaps pull it up, and a
  short export can only hold gaps shorter than its own span, which pulls it
  down. It is `na` when no customer has a second order.
- **The three segment checks** come from an RFM segmentation measured
  against the store's own purchase rhythm, not ranked into fifths, so a
  store whose customers have all gone quiet shows mostly At Risk and Lost
  customers instead of a fixed share in every group. Support them with the
  repeat purchase rate and the returning-customer numbers in the KPI tree
  before calling a retention problem. In a store where most customers bought
  once, most customers are New Customers, Potential or Lost by construction.

The rule, exactly as the engine applies it:

1. The typical purchase interval T. For every customer who ordered on two or
   more different calendar days, take the mean gap between consecutive order
   days (first to last order day, divided by the number of gaps). T is the
   median of those means, and at least 7 days, so that a few customers who
   reorder within days do not make everyone else look lapsed. T needs at
   least 10 such customers; with fewer, all three checks are `na`, because
   the interval cannot be measured, and the message says how many there
   were. Each message states T and the day bound it implies.
2. Recency score R. Recency is the number of calendar days from the
   customer's last order to the end of the data range. R is 5 under 0.5 T,
   4 under T, 3 under 1.5 T, 2 under 3 T, and 1 from 3 T on. The score never
   rises as recency grows, and customers with the same recency get the same
   score.
3. Frequency score F. F is the customer's number of orders, capped at 5. A
   one-time buyer always scores 1, and customers with the same count get the
   same score.
4. Monetary score M ranks the customer's revenue in fifths, with tied values
   sharing a score. It does not enter the segments.

Segments by R and F (5 is best). The first matching row applies, so a
one-time buyer (F 1) can never be Champions or Loyal, and a customer quiet
for 1.5 T or longer is always At Risk or Lost:

| Segment | R | F | In days and orders | Meaning |
|---|---|---|---|---|
| Champions | 4-5 | 4-5 | 4 or more orders, last order less than T ago | Bought recently and often |
| Loyal | 3-5 | 3-5 | 3 or more orders, last order less than 1.5 T ago | Regular buyers who are not Champions |
| New Customers | 4-5 | 1-2 | 1 or 2 orders, last order less than T ago | Recent, few orders |
| At Risk | 1-2 | 3-5 | 3 or more orders, no order for 1.5 T or more | Used to buy often, quiet now |
| Lost | 1-2 | 1-2 | 1 or 2 orders, no order for 1.5 T or more | Quiet for a long time, few orders |
| Potential | 3 | 1-2 | 1 or 2 orders, last order between T and 1.5 T ago | Everyone else |

## Product checks

| Check | Severity | Pass | Watch | Fail |
|---|---|---|---|---|
| `top20_revenue_concentration` | medium | top fifth of products bring 50-80% of revenue | under 50%, or 80-90% | above 90% |
| `converting_sku_rate` | high | 70% or more of products have positive net sales | 50-70% | under 50% |
| `multi_item_order_rate` | medium | 25% or more of orders contain two or more different products | 15-25% | under 15% |
| `cross_sell_pair_lift` | medium | three or more product pairs with lift above 2.0 | one or two | none |
| `lifecycle_stage_distribution` | medium | under 30% of products in decline | 30-50% | 50% or more |
| `price_tier_distribution` | medium | three or more distinct price tiers | two | one |

Notes on reading them:

- **`top20_revenue_concentration`** flags both extremes. Above 80% the store
  depends on a narrow set of products; under 50% it has no clear winners.
- **`converting_sku_rate`** only sees products that appear in the order data,
  so it cannot detect catalogue items that never sold. It flags products whose
  sales net to zero or less (fully discounted or refunded lines), and it
  passes for almost every store. A real dead-stock analysis needs the product
  catalogue.
- **`cross_sell_pair_lift`** considers pairs bought together in at least 1%
  of orders and in at least two orders. Lift above 2.0 means the pair is
  bought together more than twice as often as chance would predict. This
  check and `multi_item_order_rate` are `na` when there is one purchase row
  per order, even when post-order rows share those order IDs.
- **`lifecycle_stage_distribution`** classifies each product from the slope
  of its revenue per day over its last three months with sales, using only
  calendar months that lie wholly inside the data range: rising more than
  10% a month is growth, falling more than 10% is decline, a single month of
  sales is launch. An unfinished latest month is left out, because ten days
  of sales are not a decline from a whole month, and revenue per day keeps a
  short February from reading as a fall. Months with no sales are not
  counted, so a product that stopped selling outright is not marked as
  declining. When mean daily revenue is zero or negative, a falling slope
  gives Decline. Otherwise the product gets no stage and is counted
  separately from products sold only in partial months. The check is `na`
  when the data holds fewer than two whole calendar months or no product
  has a stage.
- **`price_tier_distribution`** bins products by their average line amount
  into quartiles. It fails only when most products sit at the same price, so
  a pass says little.

## Check to KPI tree mapping

A branch's marker is the worst result among its mapped checks: 🟢 when all
pass, 🟡 when any is on watch and none fails, 🔴 when any fails. Ignore `na`.
No check maps to revenue from orders with no customer id, so that line, when
shown, carries no marker.

| Tree node | Checks |
|---|---|
| Revenue (root, no marker by default) | `monthly_revenue_trend`, `aov_trend`, `order_count_trend`, `daily_revenue_volatility`, `large_order_dependency`, `category_margin_variance` |
| New customer revenue | `repeat_customer_revenue_share` (a low repeat share means dependence on new customers), `revenue_concentration_top10` |
| Returning customer revenue | `repeat_purchase_rate`, `days_to_second_purchase`, `champions_loyal_share`, `at_risk_segment_share`, `lost_segment_share`, `repeat_customer_revenue_share` |

Two groups cut across the tree and feed findings more than markers:

| Theme | Checks |
|---|---|
| Discounting and pricing | `avg_discount_rate_trend`, `discounted_order_ratio`, `discount_depth_trend`, `free_shipping_threshold_effectiveness` |
| Product mix | `top20_revenue_concentration`, `converting_sku_rate`, `multi_item_order_rate`, `cross_sell_pair_lift`, `lifecycle_stage_distribution`, `price_tier_distribution` |
