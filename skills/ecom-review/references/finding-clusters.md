# Finding clusters

Several checks often fail for one reason. A cluster groups the checks that
tend to share a cause, so the review can name that cause once instead of
listing symptoms. A pattern across related checks is also better evidence of
a structural problem than any single result, which may be noise.

The engine applies this grouping to the watch and fail results and writes
the active clusters to `health.clusters` in `review.json`. A cluster is
active, and worth naming, when two or more of its checks are on watch or
failing; one non-pass check is a single finding, or supporting evidence for
a different one. Each entry gives the cluster's `name`, the `checks`
involved (worst first), their messages in `related_issues`, and a one-line
`hypothesis` and `approach`. The engine's names map to the sections below:
Discount Dependency, Assortment & Merchandising Misfit, Customer & LTV Engine
Weakness and Revenue Concentration Risk. Its hypothesis and approach are
short templates; the sections below give the fuller reasoning to build the
finding from.

The hypothesis under each cluster is a starting point for the "why it
matters" of a finding. It is a hypothesis: say what in the data supports it
and what would confirm it. Definitions and thresholds for every check are in
[health-checks.md](health-checks.md), and action ideas are in
[recommended-actions.md](recommended-actions.md).

## Discount dependency

| Check | A non-pass result suggests |
|---|---|
| `discounted_order_ratio` | Most orders carry a discount |
| `discount_depth_trend` | Discounts are getting deeper over time |
| `avg_discount_rate_trend` | The overall discount level is high |
| `free_shipping_threshold_effectiveness` | The orders just under a sensible free-shipping level are already close to it, so a threshold there would add little |
| `monthly_revenue_trend` | Revenue is falling in spite of the discounting |

Hypothesis: growth is being bought with discounts, and customers are learning
to wait for them. The strongest evidence is discount breadth or depth rising
while revenue does not. Check whether discounted orders are incremental or
replace full-price ones, which needs a comparison of customers who received
codes with those who did not.

Approach: give each promotion a purpose (acquisition, reactivation,
clearance), restrict code eligibility, cap depth, and replace blanket
discounts with thresholds or bundles.

## Assortment and merchandising misfit

| Check | A non-pass result suggests |
|---|---|
| `top20_revenue_concentration` | Revenue rests on very few products, or on no clear winners |
| `converting_sku_rate` | Some products net to zero or negative sales |
| `multi_item_order_rate` | Customers rarely buy more than one product at a time (needs line items) |
| `cross_sell_pair_lift` | No strong product pairings exist (needs line items) |
| `lifecycle_stage_distribution` | A large share of products is in decline |
| `price_tier_distribution` | Products sit in a narrow price range |
| `category_margin_variance` | A category loses money (needs cost data) |

Hypothesis: the catalogue does not match demand. Decide whether the problem
is breadth (a long tail that does not sell) or depth (too few winners and
nothing growing behind them), because the remedies differ.

Approach: give products roles (hero, core, seasonal, experimental), cut or
bundle the tail, build bundles and recommendations around the pairs that do
show lift, and set clear good, better and best price steps.

## Customer and lifetime value weakness

| Check | A non-pass result suggests |
|---|---|
| `repeat_purchase_rate` | Few customers buy a second time |
| `days_to_second_purchase` | Repeat orders come slowly |
| `repeat_customer_revenue_share` | Revenue depends on first orders |
| `champions_loyal_share` | The group of recent, frequent buyers is small |
| `at_risk_segment_share` | Many once-frequent buyers have gone quiet |
| `lost_segment_share` | Many customers bought little and long ago |
| `large_order_dependency` | Revenue includes a very large one-off order |

Hypothesis: the store wins first orders and does not convert them into
repeat customers. Work out where the break is: early (few second orders, or a
long gap before them) or late (customers who did repeat and then stopped).
The segment checks measure how long customers have been quiet against the
store's own typical purchase interval, which their messages state, so a
store with a slow buying cycle is not marked lapsed merely because months
have passed. They still count customers, not revenue, so lean on the repeat
purchase rate and the returning-customer branch of the KPI tree for the size
of the problem. In a short export, low repeat figures may only reflect how
little time customers have had.

Approach: post-purchase onboarding, replenishment reminders timed to the
typical gap, win-back for the at-risk group, and loyalty benefits that reward
the second and third order.

## Revenue concentration risk

| Check | A non-pass result suggests |
|---|---|
| `revenue_concentration_top10` | A small group of customers brings most of the revenue |
| `top20_revenue_concentration` | A small group of products brings most of the revenue |
| `order_count_trend` | Order volume is falling |

Hypothesis: revenue depends on a narrow base, and falling volume would show
that the base is already eroding. Quantify the exposure: what share of
revenue would go if the top customers or products weakened.

Approach: put newer products behind the best sellers, and widen the customer
base so that no small group decides the month.

## Checks that stand alone

`daily_revenue_volatility` and `aov_trend` belong to no cluster. Volatility
can reflect a single event, and an AOV change is usually explained by the
driver decomposition of the window. Report them on their own when they matter.

## When clusters overlap

Some checks sit in two clusters: `top20_revenue_concentration` in assortment
and in concentration, and `monthly_revenue_trend` in discounting while it
also describes the overall trajectory. Count a check as evidence wherever it
helps, and write about it once, under the cluster closest to a cause the
store can act on.

When several clusters are active, this order is a reasonable default for
which to lead with, and the size of the numbers can override it:

1. Discount dependency, because it erodes margin on every order while it
   lasts and gets harder to reverse as customers adapt.
2. Assortment misfit, because the catalogue shapes both conversion and
   margin.
3. Customer and lifetime value weakness, because it compounds slowly and
   takes longest to fix.
4. Concentration risk, because it is an exposure more than a current loss.

Within a cluster, lead with the failing check of highest severity, and use
`estimated_annual_impact` only to break ties: it is a coarse estimate (see
[impact-formulas.md](impact-formulas.md)).
