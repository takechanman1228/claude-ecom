# Review narratives

How to choose the story a review tells, with worked examples. The section
templates are in [report-format.md](report-format.md); this file is about
what goes into them.

The figures in the examples are illustrative and use a dollar sign. Each
example says which `review.json` fields it draws on, because a finding is
only as good as its traceability: do not write a number the file does not
contain or imply.

## Choosing the arc

Start from the revenue change in each window that has a comparison, then
check what the health checks say about the structure underneath it.

| Trajectory | Rough band | The question the review answers |
|---|---|---|
| Strong growth | revenue above +10% on the prior window | What is driving it, and will that driver last? |
| Stable | between -5% and +10% | Where does the next increment come from? Do not hunt for problems that are not there. |
| Declining | below -5% | Which driver fell (orders, order value, new or returning customers), and does it look temporary or structural? |
| Mixed | drivers moving in opposite directions | Which movement dominates the revenue result, and is the other one a warning or noise? |
| No comparison | `comparison.available` is false | What does the business look like today: customer mix, repeat purchase, concentration? Describe the level and say why there is no trend. |

The bands are a starting point, and two things refine them. The relation
between windows is often the story: growth that shrinks from 365d to 90d to
30d is a deceleration even when every number is positive, and a 30d result
that contradicts 90d is either the start of a turn or a noisy month, so say
which the evidence favours. The health checks change the weight: strong
growth with failing retention checks is growth that has to be bought again
every month, while a decline with healthy retention and fewer new customers
points at acquisition and leaves the existing base alone.

## Executive summary

[report-format.md](report-format.md) has the structure and an example for a
decelerating store. Here is one for a store with short data, where the
honest summary is about structure:

> The last 90 days brought in $212K from 1,040 orders. There is no trend to
> report yet: the data starts 110 days ago, so the prior 90 days are not
> covered. What the data does show is a business that depends on first
> orders, with 81% of revenue from customers placing their first order in the
> data and 12% of customers buying twice. Set up a post-purchase sequence this
> month and measure the second-order rate in the next review.

Draws on: `periods.90d.summary`, `periods.90d.comparison`,
`periods.90d.kpi_tree.new_customer_revenue_share`, and the
`repeat_purchase_rate` check.

Summaries go wrong in a few recognisable ways. A list of KPIs ("Revenue
$1.38M, orders 5,784, AOV $239") leaves the reader to work out what matters.
A verdict without specifics ("the store performed well across most metrics")
cannot be checked or acted on. A walk through the windows in order ("in the
last 30 days X, in the last 90 days Y") reports three results and draws no
conclusion from them.

## KPI trees

A full-year tree with a comparison:

```
Revenue $1.38M (vs prior 365 days: +25.7%)
|-- 🟡 New customer revenue $584K (42.3% of total)
|   |-- New customers: 1,812 (+10.3%)
|   |-- New customer AOV: $323
|-- 🟢 Returning customer revenue $799K (57.7% of total)
    |-- Returning customers: 953 (+10.3%)
    |-- Returning customer AOV: $838
    |-- Repeat purchase rate: 38%
```

The 30d and 90d trees have the same shape without the repeat purchase rate,
which the engine reports only with the 365d window. A tree without a
comparison shows values only:

```
Revenue $212K (change n/a: prior 90 days not fully in the data)
|-- 🔴 New customer revenue $172K (81% of total)
|   |-- New customers: 820
|   |-- New customer AOV: $198
|-- 🟡 Returning customer revenue $40K (19% of total)
    |-- Returning customers: 96
    |-- Returning customer AOV: $232
```

In a short export the new-customer share is inflated, because a customer who
has bought for years appears new when their first order in the file falls in
the window. Say so next to the tree when the data starts recently.

## Finding patterns

Common patterns in D2C order data, each written in the default finding
format. They are examples of reasoning, to adapt and not to fill in.

**Retention that stops after the second order**

```
What is:        38% of customers have bought more than once.
Why it matters: The average gap between a customer's orders is 74 days, and
                the at-risk segment (past frequent buyers who have gone
                quiet) is 31% of customers. People come back once and then
                drift, which caps lifetime value.
What to do:     Add a re-engagement step timed before the 74-day gap closes.
```

Draws on: checks `repeat_purchase_rate`, `days_to_second_purchase`,
`at_risk_segment_share`.

**Seasonal dependency**

```
What is:        October to December brought in 41% of the year's revenue.
Why it matters: The other three quarters average $197K each and are flat
                across the year, so a weak peak season cannot be made up
                elsewhere.
What to do:     Build one revenue event outside the fourth quarter.
```

Draws on: `periods.365d.monthly_trend`, summed by quarter. The trend covers
twelve months, so it cannot show whether the dependency grew since last year.

**Product concentration**

```
What is:        The top fifth of products brings in 91% of revenue.
Why it matters: 46% of products are in decline, measured on their last three
                months of sales. Revenue rests on a narrow group and the
                catalogue behind it is not producing replacements.
What to do:     Put two newer products behind the best sellers in bundles
                and recommendations.
```

Draws on: checks `top20_revenue_concentration`,
`lifecycle_stage_distribution`.

**Volatile revenue**

```
What is:        Daily revenue varies with a coefficient of variation of 0.77.
Why it matters: Above 0.5, revenue is coming from spike days more than from
                steady demand, which makes stock and cash planning unreliable.
                A likely cause is promotion-led selling: 58% of orders carry
                a discount. The order data cannot confirm which days were
                promotions, so check them against the promotion calendar.
What to do:     Shift part of the flash-sale budget to always-on acquisition.
```

Draws on: checks `daily_revenue_volatility`, `discounted_order_ratio`. The
cause is stated as a hypothesis with a way to confirm it.

**Discounting that spreads**

```
What is:        The average discount rate is 6.6%, well inside a healthy
                range.
Why it matters: 55% of orders carry a discount and the monthly rate is
                trending up. Each discount is small, but most customers now
                get one, and a discount that everyone gets becomes the price.
What to do:     Limit promo codes to specific segments.
```

Draws on: checks `avg_discount_rate_trend`, `discounted_order_ratio`,
`discount_depth_trend`.

[report-format.md](report-format.md) has a sixth pattern, growth that rests
on returning customers, as its example of a strong finding.

## Reading each window

**30 days** is for what changed sharply: a drop, a spike, a metric crossing a
threshold. Keep the tone direct. If the month was unremarkable, a headline
such as "Steady month, nothing that needs a reaction" is a complete section.
Other headlines: "New customers down 15%; check channel performance" or "AOV
up 12%, driven by a handful of large orders".

**90 days** is where the analysis happens. Ask whether trends are improving
or deteriorating against the prior 90 days and which driver explains it.
Headlines: "Growth is slowing as order value gains fade and volume stays
flat" or "Orders up, order value down, revenue unchanged".

**365 days** is for structure: concentration, dependency on one customer
group or season, how the customer mix is shifting. These findings feed the
quarter-level actions. Headlines: "Revenue doubled on order value alone; the
volume engine still has to be built" or "No single product above 15% of
revenue".

## How much weight a risk deserves

A check result is a signal, and its weight in the review depends on how
severe it is, whether the windows corroborate it, and what it would cost if
it continued. As a default:

| Signal | Lead with it | Mention as support | Leave out |
|---|---|---|---|
| Revenue from returning customers | below 20% of revenue | 20-30% | above 30% |
| Discounting | average rate above 25%, or more than 60% of orders discounted with the rate rising | rate 15-25%, or 40-60% of orders discounted | below 15% and stable |
| Customer or product concentration | top 10% of customers above 80% of revenue, or top fifth of products above 90% | 60-80%, or 80-90% | below those |
| Product lifecycle | more than half of products in decline | 30-50% | under 30% |
| Daily revenue volatility | coefficient of variation above 0.8 | 0.5-0.8 | below 0.5 |
| Growth | revenue and customers both falling in 90d | one of them falling | both growing |

The first five rows use the same thresholds as the health checks, so "lead
with it" corresponds to a fail and "mention" to a watch. A fail on a check the
engine marks critical or high deserves a finding unless a stronger finding
already covers its cause. A lone watch on a medium check rarely does.

## Actions by horizon

One template serves all three horizons:

```
1. [The action, in one concrete sentence]
   Why: [the number from the finding that motivates it]
   When: [this week | by the end of March | by the end of Q2]
   Success metric: [a measurable outcome and when it will be visible]
```

Immediate actions respond to 30d signals: they can start this week, show a
result within a month, and stop a loss or take a quick gain. Actions for this
month respond to 90d findings and usually include a test. Actions for this
quarter respond to 365d findings: they change something structural and show
their effect over three to six months.

Guardrails name what must not get worse while an action runs:

| If the action aims at | Watch as a guardrail |
|---|---|
| Revenue growth | Discount rate |
| New customer growth | Returning customer revenue, new-customer order value |
| Higher order value | Order count |
| Less discounting | Revenue, order count |

Prefer guardrails the next review can read from the order data. Margin,
acquisition cost and conversion rate matter too, but they live in other
systems; when one of them is the right guardrail, name the system to check.
