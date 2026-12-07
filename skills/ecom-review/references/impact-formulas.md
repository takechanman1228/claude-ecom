# Revenue impact formulas

How to put a number on what fixing an issue could be worth, and how far that
number can be trusted. Use it when an action in the plan needs a size, and to
interpret `estimated_annual_impact` in `review.json`.

The worked examples use a store with 10M of annual revenue and are written
with a dollar sign for readability. Scale them to the store's own revenue and
use the currency in `metadata`.

## What the engine's estimate is

`estimated_annual_impact` on each entry of `health.top_issues` and
`action_candidates` is a coarse placeholder, not a model of the store:

| Check | How the engine estimates it |
|---|---|
| `avg_discount_rate_trend` | annual revenue x (discount rate - 12%) x 0.5, when the rate is above 12% |
| every other check | a fixed share of annual revenue by severity: 3% for critical, 1.5% for high, 0.5% for medium; a watch counts for half of a fail |

Annual revenue is the total in the data scaled to one year: total revenue
(including any post-order or legacy adjustments) times 365 divided by the days
of the data range, `metadata.data_start` to `metadata.data_end` with both
counted. That range is the first to the last order date unless the caller
declared it or set `--as-of`. Data covering less than a year is scaled up
and data covering more is scaled down, so a two-year file is not sized on
two years of revenue. Because of the fixed shares, two unrelated checks of
the same severity get the identical figure. The estimate is good for ordering
issues and for saying "in the low tens of thousands a year"; it is not a
forecast. When you quote it, say it is an estimate and round it. When an
action deserves a better number, build one with the formulas below and state
the assumptions.

## Inputs the order data does not contain

The formulas below need figures such as customer lifetime value, acquisition
cost, gross margin and price elasticity. `review.json` has none of them. A
review can still size an opportunity, in one of two ways: use a figure the
user has supplied, or use a stated assumption ("assuming a returning customer
places three orders a year at the current returning AOV") and show the
arithmetic. An impact figure without its assumptions reads as a measurement,
which it is not.

The benchmark figures in this file come from the industry sources named
under each section. They have not been checked against this store and they
vary widely by category, so present them as rough outside ranges.

## Quick reference

| Check | Formula | Typical improvement | Example at 10M revenue |
|---|---|---|---|
| `repeat_purchase_rate` | new customers x improvement in points / 100 x (repeat LTV - one-time LTV) | +3 to 5 points | about $160K a year per point |
| `repeat_customer_revenue_share` | revenue x shift in points / 100 x acquisition cost rate | +3 to 5 points | about $25K a year per point |
| `avg_discount_rate_trend` | discounted revenue x reduction in points / 100 | -1 to 2 points | about $40K a year per point |
| `large_order_dependency` | no formula; the exposure is the order's share of revenue | | |

The examples are worked through in the sections below.

Realistic order of work when several apply: discount reduction is the
fastest to act on and shows immediately; repeat purchase has the largest
effect and takes one to three months to show; repeat revenue share follows
from it over two to six months.

## Repeat purchase rate

The value of moving more first-time buyers to a second order.

```
uplift per point = new customers x 0.01 x (LTV of repeat buyer - LTV of one-time buyer)
```

Example, per point of improvement: 50,000 new customers a year, one-time LTV
$215, repeat LTV $538 (2.5 times), gives 50,000 x 0.01 x ($538 - $215) =
$161,500 a year. The effect compounds, because customers who buy twice are
more likely to buy a third time.

A version that uses only quantities a store usually knows:

```
uplift = new customers x repeat rate x relative lift x (orders per repeat customer - 1) x returning AOV
```

With 60,000 new customers, a 25% repeat rate, a 5% relative lift, three
orders per repeat customer and a returning AOV of $110, the uplift is about
$165K a year. Be explicit about whether an improvement is relative (5% of
25%) or absolute (5 points): the two differ by a factor of four here.

Relative lifetime value by number of purchases, from DTC benchmark data:

| Purchases | Relative LTV | Share who go on to buy again |
|---|---|---|
| 1 | 1.0x | about 19% |
| 2 | 2.5x | about 39% |
| 3 | 3.8x | 50% or more |
| 5 or more | 7.3x | high |

Repeat customer rate and repeat revenue share by category:

| Category | Repeat customer rate | Repeat revenue share |
|---|---|---|
| Ecommerce overall | 15-30% | 25-45% |
| Consumables (top performers) | 39-44% | 62-67% |
| Health and supplements | 29% | 45-55% |
| Beauty and cosmetics | 26% | 35-45% |
| Fashion and apparel | 15-26% | 13-25% |
| Home and furniture | 15% | 12-18% |
| Pet supplies | 30% or more | 45-55% |
| Grocery and food delivery | 30-40% or more | 50-65% |
| Durables and high-ticket | 11-17% | 12-18% |

Typical improvements: a post-purchase email sequence adds 3 to 5 points of
repeat rate, personalised recommendations 2 to 4, a loyalty or VIP programme
5 to 10, and subscription or auto-replenishment 10 to 15 for consumables.

Sources: BS&Co repeat purchase and LTV benchmarks (156K-162K DTC customers,
2026); Rivo VIP customer statistics; Geckoboard repeat customer rate KPI;
Bain & Company retention research.

## Repeat revenue share

The value of a larger share of revenue coming from returning customers, which
is steadier and costs less to win.

```
saving per point = revenue x 0.01 x acquisition cost as a share of new-customer revenue
```

Example: at 10M revenue and an acquisition cost of 25% of new-customer
revenue, each point shifted from new to repeat revenue saves about $25,000 a
year in acquisition spend. This treats total revenue as constant, which is a
simplification.

Repeat revenue share runs at 25-45% for ecommerce overall, 55-67% for
consumables, 13-25% for fashion, 12-18% for durables and 65-80% for
subscription businesses. In consumables, repeat customers bring about one and
a half times their share of revenue (44% of customers, 67% of revenue); in
fashion and durables the ratio is close to one. Retention work therefore pays
back fastest in consumable categories.

Typical improvements over twelve months: lifecycle email 3 to 5 points, a
loyalty programme 5 to 10, a subscription model for consumables 15 to 25.

Sources: BS&Co repeat purchase benchmarks (2026); Finaloop ecommerce profit
benchmarks (2024-2025); Rivo VIP customer statistics.

## Discount rate

The margin recovered by discounting less. The discount rate is total
discounts divided by revenue before discounts.

```
margin recovered per point = discounted revenue x 0.01
```

Example: with $12M of revenue before discounts, of which $4M is sold at a
discount, each point off the average discount recovers $40,000 a year.

This assumes volume holds. With price elasticity, part of the gain is lost
to fewer orders:

```
new price    = list price x (1 - discount + reduction)
new quantity = quantity x (1 + elasticity x relative price change)
change in gross profit = (new price - unit cost) x new quantity - (old price - unit cost) x old quantity
```

At a list price of $125, a 20% discount, a unit cost of $55, 100,000 orders,
a one-point reduction and an elasticity of -1.5, gross profit rises by about
$38K while revenue falls by about $65K. Elasticity is the unknown that
decides the result, so recommend testing a reduction before sizing it.

What a discount costs in profit depends on the margin:

| Gross margin | 10% discount gives away | 20% discount | 30% discount |
|---|---|---|---|
| 30% | 33% of profit | 67% of profit | all of it |
| 40% | 25% | 50% | 75% |
| 50% | 20% | 40% | 60% |
| 60% | 17% | 33% | 50% |

Discount depth in context: 5-10% is light (loyalty perks, first-order
incentives), 10-20% is standard promotion, 20-30% is heavy (clearance,
price competition), and above 30% is end-of-life or peak-event pricing.

Typical improvements: tiered spend thresholds in place of flat discounts
take 2 to 3 points off depth, fewer sale events 1 to 2, and a gift with
purchase can hold conversion without a discount.

Sources: Opensend average discount rate statistics (2025); SalesSo
discounting statistics (2025); Finaloop ecommerce profit benchmarks.

## How the metrics connect

Improving one metric moves others. A higher repeat purchase rate raises the
repeat revenue share, which lowers blended acquisition cost and steadies
revenue. Less discounting recovers margin directly and, over time, supports
full-price buying. When two actions in a plan sit on the same chain, do not
add their impacts together.
