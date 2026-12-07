---
name: ecom
description: >-
  Answer questions about an online store's sales, customers and products from
  its order data: revenue, orders, average order value, new vs returning
  customers, repeat purchase, retention, cohorts, observed LTV, lapsed customers,
  discounts, top products, and how any of these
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

Use the named source or identify the order export (CSV or Parquet). For a
connected Shopify store, use the [data source guide](references/data-sources.md)
to find and sync the cache. Use ecom-review for a full written business review.

Run this skill’s `scripts/ecom` by its full path. The launcher installs the
engine’s libraries on first use and prints query results as one JSON document.

```bash
scripts/ecom query orders.csv --period last-month
scripts/ecom query orders.csv --period 90d --metrics customers,repeat_customers,repeat_rate
scripts/ecom query orders.csv --start 2026-01-01 --end 2026-03-31 --compare yoy --by customer_type
```

For retention, acquisition cohorts, observed LTV, spend tiers, time to a
second purchase, or lapsed customers, use `scripts/ecom customers`. Read the
[customer analytics guide](references/customers.md) for command selection,
coverage flags, and the local lapsed CSV.

```bash
scripts/ecom customers retention orders.csv --period 90d --compare yoy
scripts/ecom customers ltv orders.csv --by month --horizons 30,90,365
scripts/ecom customers second-order orders.csv --horizon 90 --acquired 90
```

Relative periods anchor to the last date in the file or the last complete
day in the Shopify cache. `--compare prior` uses the preceding window by
default. `this-month` compares the same number of elapsed days. Use
`scripts/ecom query --help` for supported periods and metrics or
`scripts/ecom validate orders.csv` to inspect column mapping.

- `--by` supplies a breakdown such as `customer_type` or `product`. For non-time breakdowns,
  `--sort delta` ranks rows by revenue change when comparable. Day, week and month rows stay in calendar order.
- Give the period, currency, revenue definition and relevant warnings from
  the output. For `comparison.available: false`, give the current figures and
  the stated reason. Use `comparison.per_day_change` for unequal calendar months.
- Report the stated coverage. Pass `--data-start`, `--data-end`, `--currency`
  or `--revenue-definition` only when the user confirms the fact, never on a
  guess or to make an unavailable comparison appear.
- Use `--only-currency CODE` for a mixed-currency export. Pass `--currency`,
  `--revenue-definition`, `--date-format` and `--timezone` when the basis is
  known. Ask about an ambiguous date format before interpreting the dates.
- New customers first appear in the supplied history during the selected
  window. Compare repeat rates over equal observation windows. For a short
  export, say how many days it covers: recent customers have had less time to
  repeat, and earlier customers look new. Read the loader warnings for
  refunds and cancellations.

Answer in the conversation in the user's language. Give the figures that
answer the question, with each relevant coverage or measurement gap beside
the claim it affects. If a calculation requires a script beyond the engine,
state its definition. Label proposed explanations as hypotheses.
