---
type: llm
weight: 2
---

Ground truth for orders_90d.csv: 337 customers, of whom 208 placed two or
more orders, a repeat purchase rate of 61.7%. The file covers 90 days
(2026-09-07 to 2026-12-05), 1,100 orders.

PASS if the answer states a repeat purchase rate between 60.7% and 62.7%
(or the equivalent counts, 208 of 337 customers) for the whole file.
FAIL if the rate given as the headline is outside that range, is computed
from line-item rows rather than orders, or no rate is given.
