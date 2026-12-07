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

The monthly performance check compares the latest calendar month with the one
before it. A calendar month counts only when every one of its days lies
inside the data range, because a day outside the range has unknown sales,
while a day inside it without orders had none. A latest month cut short by
the end of the data is skipped in favour of the two months before it, and
the messages then end with "(partial month excluded)". The two months must
both be whole and next to each other on the calendar; when they are not, all
three components are `na` and give the same reason in their messages.

Adjustments include post-order activity in sale files and refund or
cancellation documents in generic files. They count in revenue on their
recorded dates. Order counts, AOV, repeat purchases, intervals, customer
segments, discounts and basket checks use purchase rows. Product revenue
checks include attributable post-order activity from sale files. Product
revenue concentration is undefined if a product has negative net revenue
or the total is nonpositive.

`severity` sets the suggested action timeline. Top issues sort by result
(fail before watch), then by observed amount and check ID.

Discount checks need a discount column, the margin check needs a cost
column, and the product checks need a SKU or product name column. A check
whose column is missing is absent or `na`. The margin check finds negative
margins only by category, so without a category column it passes by
default. `multi_item_order_rate` and `cross_sell_pair_lift` also need line
items: a file with one row per order holds one product per order, so both
are `na` there instead of reading zero.

## Check inventory

| Area | Checks |
| --- | --- |
| Revenue | `monthly_performance_trend`, `repeat_customer_revenue_share`, `revenue_concentration_top10`, `avg_discount_rate_trend`, `daily_revenue_volatility`, `large_order_dependency`, `discounted_order_ratio`, `discount_depth_trend`, `category_margin_variance`, `free_shipping_threshold_effectiveness` |
| Customer | `repeat_purchase_rate`, `days_to_second_purchase` |
| Product | `top20_revenue_concentration`, `multi_item_order_rate`, `cross_sell_pair_lift`, `lifecycle_stage_distribution` |
