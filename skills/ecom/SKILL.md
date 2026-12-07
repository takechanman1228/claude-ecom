---
name: ecom
description: >-
  Answer questions about an online store's sales, customers and products from
  its order data: revenue, orders, average order value, new vs returning
  customers, repeat purchase, discounts, top products, and how any of these
  changed over time. Use when the user asks things like "how was last month?",
  "why did revenue drop?", "how is retention?" or "what are our best sellers?"
  about a store's order export (Shopify or any order CSV or Parquet) or a
  connected store data source. Also use to connect, sync, or check a Shopify
  store. Do not use to explain ecommerce terms when no
  store data is involved, or for ad-platform and web-analytics reporting. For
  a full written business review or store health report, use ecom-review.
license: MIT
compatibility: Needs a shell and Python 3.10+ (or uv) to run the bundled engine on local order files.
allowed-tools:
  - Read
  - Grep
  - Glob
  - Bash(${CLAUDE_SKILL_DIR}/scripts/ecom *)
---

# Ecommerce analysis

Answer the user's question about their store with the smallest computation
that settles it. The bundled engine does the arithmetic. You choose what to
compute, check that the numbers mean what the question assumes, and explain
what they show.

## Stay in scope

- Use this skill for questions that order data can answer: sales, orders,
  average order value, customers, repeat purchase, discounts, products, and
  how they moved.
- A full written review ("business review", "store health check", a
  REVIEW.md) belongs to ecom-review.
- A question about a concept with no store data behind it ("what is AOV?")
  needs no computation. Answer it directly.

## Find the data

- Use the file or source the user named. Otherwise look for order exports in
  the working directory (CSV or Parquet). If several plausible files exist,
  ask which one.
- For Shopify questions, run `scripts/ecom shopify status`, then
  `scripts/ecom shopify sync --store <domain>` and `scripts/ecom query --store <domain>`.
  State the sync time. For connecting, resuming or checking Shopify data, or
  for another source, follow [references/data-sources.md](references/data-sources.md).
- An order file has one row per order or per line item, with an order id, an
  order date, a customer id or email, and an amount. Column names are matched
  automatically and Shopify order exports are recognised.

## Run the smallest useful computation

The engine is `scripts/ecom` in this skill's directory. Call it by its full
path, so that it runs from whatever directory the data is in. It prints one
JSON document to stdout. The first run installs the bundled engine's libraries
in a private Python environment and can take up to a minute.

```bash
scripts/ecom query orders.csv --period last-month
scripts/ecom query orders.csv --period 90d --by product --top 10
scripts/ecom query orders.csv --period 2026-Q3 --by customer_type
scripts/ecom query orders.csv --start 2026-01-01 --end 2026-03-31 --compare yoy --by month
scripts/ecom query orders.csv --period 90d --metrics customers,repeat_customers,repeat_rate
```

- `--period` takes `last-month`, `this-month`, `last-quarter`, `this-year`,
  `last-year`, a calendar period (`2026-03`, `2026-Q1`, `2026`), a trailing
  window (`7d`, `30d`, `90d`, `365d`) or `all`. `--start` and `--end` give an
  exact range.
- Relative periods use the last date in a file or the last complete day before
  the Shopify sync in the store's time zone. Repeat the range from the output.
- `--compare` is `prior` (the preceding period, the default), `yoy` (the
  same range a year earlier) or `none`. A period still in progress
  (`this-month`) is compared with the same number of days at the start of the
  previous one.
- `--by` breaks the result down by `day`, `week`, `month`, `product`,
  `category` or `customer_type` (new vs returning). For non-time breakdowns,
  `--sort delta` ranks rows by the size of their revenue change when the
  comparison is available. Day, week and month rows stay in calendar order.
- `--metrics` chooses the figures. The default set covers revenue, orders,
  average order value and customers; repeat purchase, units and discounts
  are returned only when named (or with `--metrics all`).
- `scripts/ecom query --help` lists every metric and option.
  `scripts/ecom validate orders.csv` shows how the columns were mapped; use it
  when a load fails or a number looks wrong.

Start with the one call that answers the question. Add a breakdown only when
the first result raises a question the user would want answered: a drop in
revenue, for example, leads to `--by customer_type`, then `--by product` or
`--by month`.

If the question needs something the engine does not compute, write a short
script over the file and say that you did. Do not estimate a number you could
compute.

## Accuracy guardrails

- **Shopify sync.** Revenue is Shopify Net sales in the store's time zone.
  Returns and edits count when Shopify records them. Orders and average order
  value use purchases. With limited history, report the cutoff and qualify
  older totals and new vs returning customer figures.

- **Comparisons.** When `comparison.available` is false, the earlier window
  is not fully inside the data. Give the period's own figures and say that the
  comparison cannot be made and why. A partially covered window is unknown,
  not low, so it never becomes a growth rate. Two calendar months of
  different length also carry `comparison.per_day_change`; use it when a
  total moved only because one month is shorter.
- **Coverage.** The data is taken to run from its first to its last order
  date. Read the range coverage and warnings in the output. If the requested
  period runs past either date, say which days are missing. When the user
  confirms that the export covers those days and the store simply had no
  orders then, pass `--data-start` or `--data-end` so they count as days of
  zero sales. Do not pass them on a guess.
- **Refunds and cancellations.** Refund or cancellation documents with their
  own order id count in revenue but not as orders, customers or units; the
  `adjustments` figure shows their total. Mention it when it is material, and
  check the load warnings for how refunds were treated in this file.
- **Dates.** If a load warning says the dates could be read day-first or
  month-first, ask which the file uses and pass `--date-format`. When
  timestamps are in UTC and the user gives the store's time zone, pass
  `--timezone`.
- **Revenue definition and currency.** State both from the output's `data`
  block, for example "net sales after discounts, before tax and shipping, in
  JPY". State when the definition is "as supplied" or the currency is unknown.
  For a mixed-currency file, use the error's per-currency figures to explain
  why a currency must be selected. Use `--only-currency CODE` to analyse a
  single currency. When the user tells you the currency or
  what the amount includes, pass it with `--currency` or
  `--revenue-definition` so the output carries it.
- **Grain.** Line-item files have several rows per order. Orders, average
  order value and repeat purchase are order-level figures. Take them from the
  engine, never from row counts.
- **Rates.** Compute a rate from the summed numerator and denominator over
  the whole range. Do not average daily or monthly rates.
- **New vs returning.** A customer is new when their first order in the
  supplied data falls inside the period. In a short export, long-standing
  customers look new, so flag this when the data starts recently.
- **Repeat and retention.** Compare cohorts only over equal observation time.
  Recent customers have had less time to come back.
- **Measurement vs cause.** The decomposition (orders and order value, new vs
  returning, product mix) is measured. Why it happened (a campaign, a
  stockout, seasonality) is a hypothesis unless the data shows it. Label it as
  one.

## Answer with evidence

Lead with the answer to what was asked, in the user's language. Then give the
period, the revenue definition and currency, and the few numbers behind the
conclusion. If a gap in the data affects the conclusion, state it next to the
claim it affects. Suggest a next step only when the numbers point to one.

Keep the answer conversational: no report file and no fixed sections, unless
the user asks for them.

## Hand-offs

- A full narrative review written to a file: ecom-review.
- "Is this number good?": compare against
  [references/benchmarks.md](references/benchmarks.md) and say that the
  benchmarks are rough industry ranges.
