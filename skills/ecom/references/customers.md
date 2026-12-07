# Customer analytics

Use `scripts/ecom customers COMMAND FILE` or pass `--store DOMAIN` for the
local Shopify cache. Each command prints one JSON document. Read `data`,
`customers`, `definitions`, and `warnings` before interpreting the result.

| Command | Use it for |
|---|---|
| `overview` | Window repeat, purchase revenue concentration, tiers, retention and a second-purchase summary. |
| `cohorts` | Calendar activity by acquisition month, quarter or year. Use `--measure returned` for cumulative later-day purchases by age. |
| `ltv` | Observed revenue per acquired buyer, mean and median, at fixed ages. Includes first-order value and a comparison when eligible cohorts share a horizon. |
| `tiers` | Top, Core and Light spend groups, based on the current window's 95th and 75th percentiles. The prior window uses the same lines and reports movement into each tier, negative balance, or no purchase. |
| `retention` | Who bought in both windows (kept), only in the prior window (lost), or arrived in the current window (new or returned). Current customers equal kept + new + returned. |
| `second-order` | Cumulative later-day return rate and timing. Use `--horizon` for follow-up and `--acquired` for the preceding acquisition window. Both default to 365 days. |
| `lapsed` | Prior Top/Core buyers with no current purchase, or current Top/Core buyers overdue relative to their observed purchase cadence. Pass `--output FILE.csv`. Share the aggregate JSON and the file path. The CSV contains customer identifiers. |

## Follow-up, identification and history

- A cohort's fixed-day values include ages 0 through horizon minus one,
  counting the first purchase day as zero. A `null` cell with a `matures_on`
  date is not yet observable. A zero is a measured result.
  Compare like horizons. `second-order` measures later-day
  gaps through the named day, inclusive. Its returner median describes
  buyers who returned within the horizon.
- `first_seen_only` means the file may start after some customers made their
  first purchase. Say “first observed” when describing them. Earlier
  customers can also inflate retention's new count. Pass
  `--complete-history` only when the user confirms the file covers every
  purchase from launch. A full-history Shopify cache declares its own
  coverage and ends on the last complete day before sync.
- Compare only rows where `comparable` is true. This excludes small,
  partial, first-seen-only and low-identification cohorts.
  `--min-customers` defaults to 30.
  `ltv` also pools eligible individual buyers by horizon when acquisition
  history is complete. Each pooled horizon can have a different denominator.
- Guests contribute purchase revenue to the identification check. The engine
  leaves their orders unassigned. When less than half of purchase revenue
  has a customer ID, customer rates are unavailable for that data. When
  this applies to a cohort's acquisition period, its first-order value
  and fixed-age mean and median values are also unavailable.
- Purchase activity comes from purchases alone. Refunds and other adjustments
  affect amounts on their recorded dates. Repeat within a selected period
  counts distinct purchase orders, including same-day orders. Returning within
  a cohort horizon and second-purchase timing require a later purchase day.

## Interpretation

`--by-first discount_used|sku` splits cohort rows by the first purchase's
discount or lead SKU. The lead SKU has the largest amount in that order,
with ties broken by SKU. A difference across groups describes an association.
Observed LTV is sales to date at the stated age. It provides no forecast or
profit estimate. Lapse flags describe observed gaps in purchases and provide
no churn probability. A change between cohorts may reflect seasonality or a
change in who bought.
