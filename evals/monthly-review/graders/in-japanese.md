---
# The request was in Japanese; the report body contains hiragana.
type: regex
pattern: '[\u3040-\u309F]'
target:
  source: file
  path: REVIEW.md
---
