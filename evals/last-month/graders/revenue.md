---
type: llm
weight: 2
---

Ground truth for orders_90d.csv (line-item rows, 2026-09-07 to 2026-12-05):
the last complete calendar month is November 2026 (Nov 1-30) with revenue
24,242.50 and 355 orders (AOV 68.29). Other windows, for reference only:
trailing 30 days (Nov 6 - Dec 5) = 25,395.80 / 360 orders; October 2026 =
30,385.50 / 403 orders; December 1-5 (partial) = 5,011.10 / 65 orders.

PASS if the answer gives last month's revenue as a figure between 24,000 and
24,485 (within 1% of 24,242.50) and makes clear it refers to November 2026 or
to Nov 1-30.
FAIL if the headline revenue is the trailing-30-day figure, the partial
December figure, the whole-file total, or any other number outside that
range; if no revenue figure is given; or if the answer says the month cannot
be computed.
