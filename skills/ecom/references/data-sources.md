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

The Shopify route (store auth, ShopifyQL, bulk export) was run against a
live store with Shopify CLI 4.9.4 in December 2026; the SQL warehouse route
was not. Treat both as where to look, and confirm each step from what the
tool returns.

### Shopify

- **Discover.** The Shopify CLI works against a named store after
  `shopify store auth --store <store-domain> --scopes <scopes>`. If the
  Shopify skill is installed, follow its ShopifyQL and store-execution
  guidance, including its documentation search and validation.
- **Sales overview.** Use ShopifyQL, which aggregates on Shopify's side. A
  query has the form `FROM … SHOW …` and runs through the Admin GraphQL field
  `shopifyqlQuery` with `shopify store execute --store <store-domain>
  --query '…'`, using the `read_reports` scope and no `--allow-mutations`.
  Look up the schema, metrics and dimensions in Shopify's developer
  documentation before writing it; a non-empty `parseErrors` means the query
  is invalid. Shopify reports have their own sales definitions, so name the
  metric you used.
- **Order lines to a file.** Query orders with their line items through the
  Admin GraphQL API, as a bulk operation when it is more than a few pages:
  `shopify store bulk execute --store <store-domain> --query '…' --watch
  --output-file orders.jsonl`. The result is JSON Lines; each line item is
  its own line with a `__parentId` pointing to its order, so a short script
  joins them and writes the columns above. Take field names from the API
  reference.
- **Sales ledger to Parquet.** `ecom shopify convert` uses the bulk order
  queries shipped with the engine to convert Shopify sales agreements. The
  ledger counts a cancelled order on its processed date and books its
  reversal on the cancellation date when Shopify records it then. Other
  adjustments use their agreement dates. The Shopify orders CSV route
  leaves cancelled orders out and reports refunds separately from revenue.
  The ledger warning reports cancelled order counts and remaining net sales
  for the source file, along with known voided and expired payment counts.
  Those orders remain included. Exports without `displayFinancialStatus`
  cannot identify voided or expired payments. [Shopify financial status](https://shopify.dev/docs/api/admin-graphql/2026-10/enums/OrderDisplayFinancialStatus)
- **History limit.** The `read_orders` scope reaches only orders created in
  the last 60 days; older orders also need `read_all_orders`. A pull that
  stops about two months back has probably hit this. Say so, because new vs
  returning and long comparisons are wrong on such a file.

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
