# Report format: REVIEW.md

The default shape of a full review, with a template for each part. A request
for a different length, audience, focus or format takes precedence, and a
store with little to report gets a shorter review.

A review covering all three windows runs to about 150 lines. The reader is a
store owner deciding what to do next, and a section that restates numbers
without a decision behind it makes the decisions harder to find.

The amounts in the examples are illustrative and written with a dollar sign.
In a real review, use the currency in `metadata.currency`.

## Executive summary

A blockquote of four to six lines that draws one conclusion across the
windows instead of walking through them in turn:

```
[The headline result and how the trend changes from 365d to 90d to 30d]
[What is working, with the number that shows it]
[What needs attention, with the number that shows it]
[The most important action and when to take it]
```

> Revenue reached $1.38M for the year (+25.7% on the prior year), but growth
> is slowing: the last 90 days grew 8% on the 90 days before, and the last 30
> days were flat (+0.3%). Returning customers carry the growth, while new
> customers bring in 42.3% of revenue at an order value 2.6 times lower. Test
> a first-order upsell this month to raise new-customer order value.

Then a scoreboard, with one column per window present in `periods`:

```
            30d pulse       90d momentum    365d structure
Revenue     $98K (flat)     $340K (+8%)     $1.38M (n/a)
Orders      412 (-3%)       1,280 (+5%)     5,784 (n/a)
AOV         $238 (flat)     $266 (+12%)     $239 (n/a)
Customers   287 (-5%)       812 (+3%)       2,765 (n/a)
365d change is n/a: the prior 365 days are only partly inside the data.
```

Each cell is the window's value and its change against the prior window of
the same length. Call a change within about one percent flat. When a window's
`comparison.available` is false its change fields are null: show `n/a` and
give the reason from `comparison.reason` in one line, as in the 365d column
above. A single change can also be null when the prior value was zero.

## Window sections

Each window in `periods` gets its own heading and KPI tree, because the three
windows answer different questions. A window is present when the data covers
it; its comparison is available only when the prior window of the same length
is covered too. The windows do not need equal space:

| Window | Default depth | Why |
|---|---|---|
| 30d pulse | KPI tree, a sentence or two, at most one finding | Thirty days are noisy. Use this section for a sharp change that needs a reaction now. |
| 90d momentum | KPI tree, drivers, up to two findings | Long enough to show a trend, short enough to act on. This is the analytical core. |
| 365d structure | KPI tree, drivers, up to three findings | Shows what the business is built on: customer mix, concentration, seasonality. |

Five to seven findings across the review is about as many as a reader can
hold. A single-window review (`REVIEW_{PERIOD}.md`) gets the full depth. If a
window has nothing worth a finding, say so in one sentence.

The windows are three views of one business. If 90d shows a break in a trend,
check whether 30d continues it. State a finding once, in the window where it
is clearest, and cite the other windows as supporting evidence.

### Skeleton

```
## [Window name]: [one-line headline that states the conclusion]

Revenue $X (vs prior [N] days: +X%)
|-- 🟢 New customer revenue $X (X% of total)
|   |-- New customers: X (+X%)
|   |-- New customer AOV: $X
|-- 🟡 Returning customer revenue $X (X% of total)
|   |-- Returning customers: X (+X%)
|   |-- Returning customer AOV: $X
|   |-- Repeat purchase rate: X% (365d only)
|-- No customer id $X (X% of total, X orders) (only when material)
|-- Post-order adjustments -$X (only when the window has adjustments)

**Drivers:** [one or two sentences, 90d and 365d]

### [Finding title]
```

The values come from the window's `summary` and `kpi_tree`. The engine gives
a change for revenue, orders, AOV, customers, new customers and returning
customers, and none for the segment revenues, the two segment AOVs or the
revenue with no customer id.

Orders with no customer id (`unknown_customer_revenue`, its share and
`unknown_customer_orders`) count toward revenue but are neither new nor
returning, so the new and returning lines add up to the root only with them.
When their share is material, as a rough guide a few percent of revenue or
more, show them as their own line without a marker, as in the skeleton;
otherwise leave the line out and give the amount in the data notes.

Adjustments (`summary.adjustments`, `kpi_tree.adjustments`) affect
revenue and can include refunds, returns, cancellations or edits. When a
window has adjustments, show their total as the last line, without a marker,
so the lines add up to the root. Use `metadata.adjustment_definition` to
describe the source of the adjustments. The percentages in brackets are shares of revenue before
adjustments (the three customer lines together), so they add up to 100% and
"of total" means of that sum; AOV is likewise revenue before adjustments
divided by orders. When `kpi_tree.revenue_share_reason` is set, the shares
are null: leave the percentages out and give the reason in one line.

Markers follow the health checks: 🟢 when every check mapped to the branch
passes, 🟡 when any is on watch, 🔴 when any fails. The mapping is in
[health-checks.md](health-checks.md). The root line carries no marker; the
checks on total revenue feed the headline and the findings. The checks are
evaluated once over the whole data range, so a branch has the same marker in
every window and only the numbers differ.

When the comparison is unavailable, write the values without changes and put
`(change n/a)` on the root line. Do not estimate a trend from a partly covered
prior window: days outside the data are unknown, not zero. If the reason
says the export may cover the missing days, say that the comparison becomes
available when the user confirms the export's first day (`--data-start`),
rather than assuming those days had no sales.

The new and returning customer changes can be unavailable on their own, while
revenue, orders, AOV and customers still have theirs. When
`new_vs_returning_comparison.available` is false, the data starts too soon
before the prior window to tell new from returning customers there: keep the
root line's change, put `(change n/a)` on the two customer-count lines, and
give the reason in one line.

The drivers sentence says where the revenue change (`revenue_delta`) came
from: the number of orders (`volume_effect`), a shift in the share of orders
between new customers, returning customers and orders with no customer id
(`mix_effect`), or what customers spend per order within those groups
(`aov_effect`), or a change in refunds and cancellations booked
(`adjustment_effect`, zero when the data has none; mention it only when it is
material). The four add up to the change exactly. A negative mix effect
alongside a positive AOV effect means that shifts in the share of orders
lowered revenue, while the order-weighted changes in segment AOVs lifted it
overall. Check the individual segment AOVs before attributing a rise or fall
to any one group. When `mix_effect` is null the data starts too soon
before the prior window to tell new from returning customers there; the AOV
effect then covers the whole change in order value, so describe it as such
and do not attribute it to the customer mix. `drivers` is null when the
comparison is unavailable, and the sentence is then left out.

### Findings

A finding has three parts. These headings are the default way to show them:

```
### [Finding title]

**What is:** [the fact, with its number]

**Why it matters:** [what this means for this business, with the evidence]

**What to do:** [the direction, in one sentence]
```

"What is" is a measured fact. "Why it matters" carries the reasoning: a
second number that puts the first in context, a dependency it reveals, or
what happens if it continues. When the explanation is a cause the order data
cannot show (a campaign, a stockout, a competitor), present it as a hypothesis
and say what would confirm it. "What to do" gives the direction only; the
deadline and success metric live in the action plan so they are stated once.

A finding earns its place through evidence and business impact. A weak one
usually fails in the second or third part:

```
Stronger
What is:        Revenue for the year grew 25.7%.
Why it matters: Returning customers carry the growth: 10% more of them
                bought, at an order value 2.6 times that of new customers.
                New customers still bring 42.3% of revenue, so growth stalls
                if the existing base slows its purchasing.
What to do:     Raise new-customer order value with a first-order upsell.

Weaker
What is:        Revenue grew 25.7%.
Why it matters: Rapid growth must be validated.
What to do:     Consider improving acquisition.
```

The weaker version gives no evidence for its concern and no action anyone
could start on. Verbs such as "consider", "explore" or "optimise" usually
mean the action has not been decided yet.

Where a trend and a health check describe the same thing, put them in one
finding. [finding-clusters.md](finding-clusters.md) lists the checks that tend
to share a cause.

## Action plan

One list for the whole review, grouped by horizon (immediate, this month,
this quarter). Each item states what to do in one concrete sentence, why (the
number that motivates it), when (a date) and the success metric that will show
it worked. Prefer a success metric the next review can measure from the order
data. [review-narratives.md](review-narratives.md) has a template per horizon.

Five items is a sensible ceiling: a longer list leaves the reader to do the
prioritising the review was meant to do. `action_candidates` in `review.json`
is the starting material. Its `timeline` is derived from check severity alone,
so move an action to another horizon when the windows suggest otherwise.

End with guardrails: two or three metrics that are not being improved but
must not get worse while the actions run. An action that lifts one metric
commonly costs another, for example a promotion that raises orders and lowers
margin.

> **Guardrails:** AOV stays above $X | Repeat purchase rate stays above X% |
> Discount rate stays under X%

## Data notes

Two to five lines that let the reader judge how far to trust the review:

- The data range and the number of orders.
- The currency and the revenue definition, both from `metadata`. If the
  currency is null or mixed, or `revenue_basis` is `as_supplied` (the amount
  column was used as given, so tax and shipping may be included), say so.
- Which windows are included, which are missing and why, and which
  comparisons were unavailable, including new and returning customer changes
  that were unavailable on their own.
- Any `data_quality` warning, such as a partial latest month.
- Revenue from orders with no customer id (`missing_customer_id`), with its
  amount, when the KPI tree does not show it as its own line.
- When the data starts recently: a customer counts as new when their first
  order in the supplied data falls in the window, so long-standing customers
  can look new.

A gap that affects a specific conclusion is also stated briefly next to that
conclusion, so a reader who skips the notes is not misled. Write the whole
review, including these notes, in one language.
