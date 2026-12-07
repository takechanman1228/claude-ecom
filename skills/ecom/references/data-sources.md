# Order data sources

Use the source the user named. Query source aggregates for totals only
when their dates and definitions fit. For new vs returning customers,
repeat purchase, baskets, and a review, export order lines with history
before the period. Ask for an order export if no connected source can
supply the data. Pass a local file path to the engine.

A store, a payment processor, an accounting system and a marketplace often
record the same sales: report one of them or each separately, never their
sum. Write rows from a connector to a file and run the engine on it; read
order rows into the conversation only for small pulls.

| CSV or Parquet column | Meaning |
| --- | --- |
| `order_id`, `order_date` | Order identifier and dated activity. The ID repeats across lines. |
| `customer_id` | Stable identifier or email, blank for unidentified buyers. |
| `amount` | Amount of this row after discounts. In a line-item file it is the line's amount, not the order total repeated on every line. State the basis if it includes tax or shipping. |
| `quantity`, `discount`, `cost` | Per-line inputs for units, discounts and margins. Missing purchase quantity in sale files can make unit figures unavailable. |
| `sku`, `product_name`, `category` | Keys for product and category breakdowns. |
| `currency` | ISO code. A mixed file requires `--only-currency CODE`. |
| `row_type` | Optional sales-file role. `purchase` and `post_order` distinguish originals from later adjustments. |

Dates with offsets retain their wall-clock date unless `--timezone`
converts them to the store zone. Use `scripts/ecom validate <file>` to
inspect column mapping. The loader recognizes Shopify order CSVs directly.

## Shopify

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
