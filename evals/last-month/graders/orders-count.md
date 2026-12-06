---
# November 2026 has 355 distinct orders. The file has 508 line-item rows for
# that month, so counting rows instead of orders fails this check.
type: regex
pattern: '(?<![\d,.])355(?![\d,.]?\d)'
---
