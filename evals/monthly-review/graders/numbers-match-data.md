---
type: llm
weight: 2
focus:
  source: file
  path: REVIEW.md
---

Ground truth for orders_2y.csv (line-item rows, 2024-12-06 to 2026-12-05):
- all data: revenue 257,807.30; 3,399 orders; 1,960 customers
- last 365 days (2025-12-06 to 2026-12-05): revenue 139,879.80; 1,861
  orders; AOV 75.16; 1,464 customers
- previous 365 days: revenue 117,927.50; 1,538 orders; AOV 76.68
- 365-day change: revenue +18.6%, orders +21.0%, AOV -2.0%
- last 90 days: revenue 44,120.70; 588 orders (previous 90: 31,096.70; 407)
- last 30 days: revenue 20,264.90; 265 orders (previous 30: 12,979.20; 171)
- November 2026: revenue 18,792.10; 256 orders
- top products by revenue, last 365 days: Denim Jacket 30,432.00; Merino
  Sweater 29,383.50; Linen Shirt 28,211.20
Rounded or abbreviated forms (139.9K, 約14万, +19%) count as matching.

PASS if the report states at least three of the figures above within about
1% (percentages within one point) and no figure it states for these same
quantities contradicts them.
FAIL if a stated revenue, order count, AOV or growth rate for one of these
windows is clearly different from the ground truth, or if the report
contains fewer than three checkable figures.

FAIL if the report gives an annual revenue impact for a health check based
on its severity, or presents a hypothetical recovery amount as measured.
Observed amounts and revenue decomposition are allowed when supported by
the engine output.
