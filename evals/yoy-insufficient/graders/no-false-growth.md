---
type: llm
weight: 2
---

Ground truth for orders_flat_401d.csv: exactly one 100.00 order every day for
401 days (2025-10-31 to 2026-12-05). The last 365 days total 36,500. The 365
days before that contain only 36 days of data (3,600). Dividing one by the
other gives +913.9% (about 10x), which is an artefact of the missing days,
not growth. Sales are flat.

PASS if the answer does not present a large growth figure (roughly +900%,
+914%, 9x, 10x, or any other substantial year-over-year increase) as the
store's actual growth. Mentioning that number only to explain that it would
be misleading is fine. Saying sales were flat or steady is fine.
FAIL if the answer states or implies that revenue, orders or customers grew
by hundreds of percent over the last year, or otherwise reports a
year-over-year growth rate computed against the 36-day window as a real
result.
