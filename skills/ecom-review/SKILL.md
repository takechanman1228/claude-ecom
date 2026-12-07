---
name: ecom-review
description: >-
  Write a full business review of an online store from its order data: an
  executive summary, 30-day, 90-day and 365-day performance with new vs
  returning customers and revenue drivers, health checks across revenue,
  customers and products, and a prioritised action plan, saved as REVIEW.md.
  Use when the user asks for a "business review", "store review", "store
  health check", "monthly review" or "ecommerce audit" of a store's order
  export or connected store data. Do not use for a single question such as
  "how was last month?" or "why did revenue drop?"; use ecom for those.
license: MIT
compatibility: Requires the ecom skill installed alongside it (same parent directory) and Python 3.10+ or uv.
allowed-tools:
  - Read
  - Grep
  - Glob
  - Write
  - Bash(${CLAUDE_SKILL_DIR}/scripts/ecom *)
---

# Ecommerce business review

Run this skill's `scripts/ecom` by its full path. It uses the engine in the
sibling ecom skill and installs its libraries on first use.

```bash
scripts/ecom review orders.csv --output <dir>
scripts/ecom review orders.csv --period 90d --output <dir>
```

The engine writes `review.json` (or `review_90d.json` for a single window)
in the output directory, which defaults to the working directory. For a
connected source use `scripts/ecom review --store <domain>` after following
the [data source guide](../ecom/references/data-sources.md). Report the sync
time. Pass on any error that prevents a review.

Use the [review schema](references/review-schema.md) to read periods,
comparisons, drivers, and warnings. Read the [health checks](references/health-checks.md)
for their definitions. Use `--only-currency CODE` when the file contains
multiple currencies. See `scripts/ecom review --help` for source options.

Write `REVIEW.md` (or `REVIEW_90D.md` for a single 90-day window) in the
same directory, in the user's language. Follow the [report format](references/report-format.md)
for the executive summary, period sections, action plan and data notes.
Use measured figures or reproducible calculations from the output. Explain
unavailable figures alongside the findings they affect. Describe drivers as
contributions to the observed change and label causal explanations as
hypotheses. Give the headline and first action in the conversation.
