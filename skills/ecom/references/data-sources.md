# Working from connected store data

Read this when the user asks about their store, there is no order file to
work from, and a store data source is connected in this session (Shopify
through its own CLI or connector, a SQL warehouse). The aim is to answer
without asking for a fresh export, at the same standard of accuracy the
engine gives on a file.

Tool names, field names and query syntax differ between connectors and change
between versions. This file tells you how to discover them. Use the names the
tool returns, and if a field you need is not there, say so instead of
substituting a similar one.

## Choose the source

- Use the source the user named. Otherwise use the store's system of record,
  the platform where orders are placed.
- A store, a payment processor, an accounting system and a marketplace often
  hold the same sales. Report one of them, or each separately. Adding them
  together counts sales twice.
- If several stores or accounts match and the user did not ask for all of
  them, ask which one.

## Decide whether the question needs order rows

**The connection's own aggregation is enough** when the answer is a total, a
ranking or a trend the source can compute in one small read: revenue, orders,
average order value, units, refunds, top products, sales by day, week or
month. Ask for the aggregate over the period and the comparison period,
request only the fields and accounts the question needs, and check whether
the result was truncated or paginated before calling it complete.

**Order rows are needed** when the answer depends on who bought before: new
vs returning customers, repeat purchase, time between orders, cohorts, items
bought together, or a full business review (ecom-review). A source's own
"returning customer" figure can stand in only when you can see how it is
defined. Otherwise put the order lines in a local file and run the engine.

## Keep order rows out of the conversation

Thousands of rows read into the conversation are slow, costly, and unreliable
to add up. Write them to a file with a tool or a short script, then run the
engine on the file (`scripts/ecom` in the ecom skill's directory):

```bash
scripts/ecom query orders_export.csv --period last-month --by customer_type
```

If the only tool available returns rows into the conversation, use it for
small pulls only. For anything larger, ask for an export.

Size the pull from the question:

- Cover the period asked about plus its comparison window: the same number of
  days again before the start, or the same range one year earlier.
- New vs returning needs history from before the period, because a customer
  is "new" only relative to the orders in the file. Pull as far back as the
  source allows and tell the user where the history starts.
- A full review compares the last 365 days with the 365 before them, so
  yearly change needs about two years of orders. With less, the shorter
  windows still work and the yearly comparison is reported as unavailable.

## The order-line file the engine reads

A CSV or Parquet file with one row per line item (preferred) or one row per
order. Common
column names are matched automatically; these are the canonical ones.

| Column | Required | Meaning |
|---|---|---|
| `order_id` | yes | Identifies the order; repeats on every line of that order |
| `order_date` | yes | When the order was placed, in the store's local time |
| `customer_id` | yes | A stable customer id or email |
| `amount` | yes | Net sales for the row: after discounts, before tax and shipping |
| `quantity` | no | Units on the line |
| `sku`, `product_name`, `category` | no | Needed for product and category breakdowns |
| `discount` | no | Discount amount on the row |
| `currency` | no | ISO currency code; without it the currency is reported as unknown |

`amount` belongs to its row. In a line-item file it is the line's net amount,
not the order total repeated on each line, which would multiply every
multi-item order. If the source can only give an amount that includes tax or
shipping, load it and say in the answer that revenue is on that basis.

Shopify's own orders CSV export is recognised as it is. Run
`scripts/ecom validate <file>` to see how the columns were mapped.
In a sale file, a missing purchase quantity makes units and items per order
unknown in the affected range. The query warning names the requested or
comparison range where this occurs.

## Guardrails for connector numbers

The guardrails in SKILL.md apply to numbers a connector computed as much as
to the engine's. These are the ones connectors get wrong most often:

- **Name the revenue figure.** Gross, net and total sales differ by
  discounts, returns, tax and shipping. Use the source's own name for the
  figure and say what it includes. The engine reports net sales after
  discounts and before tax and shipping, so do not put a platform's "total
  sales" next to an engine figure without saying how they differ.
- **Refunds and cancellations.** Say whether they are netted out, reported
  separately, or missing. Do not call a gross figure net.
- **Currency.** State it, and keep currencies apart unless the user gives a
  conversion rule.
- **Date field and time zone.** Find out which date the source filters on
  (created, processed, paid) and in which time zone. A month in UTC is not
  the store's month.
- **Freshness and partial periods.** Note when the data was last refreshed.
  Today and the current week and month are incomplete; do not set them
  against complete periods.
- **Grain.** Many order datasets have one row per line item or activity.
  Count distinct orders, and never sum an order-level amount across line
  rows.

## Source notes

### Shopify

The engine uses Shopify CLI to refresh a private local order cache. Only
aggregates and diagnostic information go into the conversation.

- **First connection.** Get the store's `myshopify.com` domain. Tell the user
  that Shopify opens the default browser, then run
  `scripts/ecom shopify connect --store <domain>`. The user approves access
  to orders, customers and reports in a browser profile signed in to that store.
  If Shopify CLI prints a manual authorization URL, pass it to the user
  while connect is waiting. If the shell cannot open a browser and supplies
  no URL, have the user run the command in their own terminal on the machine
  that will run the sync.
- **Refresh.** Run `scripts/ecom shopify status` to find CLI sessions and
  cached stores. Run `scripts/ecom shopify sync --store <domain>` to refresh
  a cache older than six hours. The first export can take several minutes.
  When the result says `running`, tell the user and rerun the same command
  later. It resumes that export. Use `scripts/ecom query --store <domain>`
  or `scripts/ecom review --store <domain>` and report the sync time, the last
  complete day covered, and any warnings. Analysis through the cache excludes
  the sync day and later dates in the store's time zone. If several stores
  match, ask which one to use.
- **History.** A `history_limited` warning means Shopify restricted the
  export to orders created in the preceding 60 days. The cache can accumulate
  history across syncs, but later adjustments to older orders can be missing.
  After a gap of 59 days or more, a full refresh drops older cached history to
  keep coverage contiguous. State the history cutoff and qualify new vs
  returning customer figures and long comparisons.
- **Check totals.** Run `scripts/ecom shopify check --store <domain>
  --month YYYY-MM` to compare Net sales and orders with Shopify's sales
  report. It defaults to the last closed month in the store's time zone.
  If sync is unavailable, ShopifyQL via `shopifyqlQuery` can still answer
  aggregate sales questions when report access is available.
- **CSV alternative.** Ask for Shopify's orders CSV when a direct connection
  is unavailable. The CSV route reports refunds separately and excludes
  cancelled orders. The direct route books purchases on their processed dates
  and later returns, refunds and edits on the dates Shopify records them.
  Check the direct route's warnings for cancelled orders that retain sales and
  for orders with voided or expired payments.

| Error | What to tell the user |
|---|---|
| `missing_node`, `node_too_old` | Install Node 22.12 or later and put it on PATH. |
| `missing_cli`, `cli_too_old` | Install Shopify CLI 4.9.4 or later with `npm install -g @shopify/cli@latest`. |
| `not_authenticated`, `auth_timeout` | Run connect again and approve in a browser profile signed in to the store. |
| `missing_scope` | Name the access Shopify refused and ask the store owner to grant it. |
| `access_denied`, `customer_data_unavailable` | Ask the owner to grant access to the data or connect with an account that has it. |
| `bulk_failed`, `download_incomplete` | Follow the retry instructions in the error and state the age of any existing cache you use. |
| `offline` | Use an existing cache if available and state its sync time. |
| `no_cache` | Run sync to populate the cache. |

### SQL warehouse

- **Discover.** List schemas and tables with the query tool and read column
  names and a few sample rows first. When more than one table looks like the
  order table, ask which one.
- **Sales overview.** Aggregate in SQL with distinct order counts, the period
  and its comparison in one query.
- **Order lines to a file.** Select the columns above for the range needed
  and write the result to a CSV with the warehouse client's own export.

### Other connectors

Only first-party routes are described here: the platform's own CLI, API or
connector. A source without one is not covered yet; ask for an export file
instead (see below). This skill does not depend on any third-party connector
service.

## When nothing is connected

Ask for an order export and say which one. For Shopify it is the orders CSV
export (Orders, then Export, with a date range). For other platforms, an
order or order-line export with the required columns above is enough. Ask
for the longest range that is easy to export, since a longer history makes
comparisons and new vs returning reliable.
