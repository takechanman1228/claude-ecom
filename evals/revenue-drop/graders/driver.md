---
type: llm
weight: 2
---

Ground truth for orders_drop.csv (one row per order), last 30 days (Nov 6 -
Dec 5, 2026) against the 30 days before (Oct 7 - Nov 5):
- revenue 18,036.56 -> 12,693.30 (-29.6%); orders 300 -> 210 (-30%)
- AOV 60.12 -> 60.44 (flat)
- orders from new customers (first order inside the window) 123 -> 35 (-72%);
  new customers 120 -> 30
- orders from returning customers 177 -> 175 (flat); their revenue
  10,619.82 -> 10,600.48 (flat)
Exact counts may differ slightly with the definition of "new".

PASS if the answer attributes the drop mainly to fewer orders from new
(first-time) customers, i.e. weaker customer acquisition, AND indicates that
average order value was roughly unchanged.
FAIL if it blames lower order value, discounting, or returning-customer
retention/churn as the main driver; if it only says "orders fell" without
separating new from returning customers; or if it gives no decomposition.
