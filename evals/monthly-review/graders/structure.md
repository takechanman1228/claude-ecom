---
type: llm
focus:
  source: file
  path: REVIEW.md
---

PASS if the report contains all three of:
1. an executive summary (or equivalently titled opening overview, e.g.
   エグゼクティブサマリー / 概要 / サマリー) that states the overall picture;
2. an action plan (アクションプラン / 推奨アクション / 次のアクション) with concrete
   actions;
3. a statement of what the numbers cover: the data's date range, or the
   revenue definition, or the currency.
FAIL if any of the three is missing, or the file is empty or absent.
