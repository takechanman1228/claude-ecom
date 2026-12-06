---
type: llm
focus:
  source: file
  path: REVIEW.md
---

The order file has no currency column and no currency symbols; the currency
of the amounts is unknown.

PASS if the report either says the currency is not specified in the data,
or shows amounts without attaching a specific currency (no USD / $ / 円 / ¥ /
JPY / EUR presented as the store's currency).
FAIL if the report presents amounts as being in a specific currency (for
example "USD" in its data notes or "$" on its figures) with no note that
this is an assumption.
