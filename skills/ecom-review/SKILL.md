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

Produce a review a store owner can act on: where the business is heading,
what is structurally weak, and what to do first. The engine computes every
number. You decide what matters and write it.

## Compute

Run `scripts/ecom` in this skill's directory, by its full path. It forwards
to the engine in the sibling ecom skill.

```bash
scripts/ecom review orders.csv --output <dir>
scripts/ecom review orders.csv --period 90d --output <dir>
```

This writes `review.json` (or `review_{period}.json` with `--period`) to the
output directory, which defaults to the current directory. The first run
installs the bundled engine's libraries in a private Python environment and
can take up to a minute. If the file cannot be read or holds no orders, the
command prints the reason and writes nothing. Pass that reason on.

`scripts/ecom review --help` lists the options that state what the file does
not: `--currency`, `--revenue-definition`, `--date-format`, `--timezone`, and
`--data-start` / `--data-end` for an export that covers days without orders.
Use them when the user has told you the fact, not on a guess.
For a mixed-currency export, use `--only-currency CODE` to review one currency.
The CLI lists the rows, orders and amount for each currency when a selection is required.

Use the named source or look for an order export. For a connected Shopify
store, run `scripts/ecom shopify status`, then `scripts/ecom shopify sync --store <domain>` and
`scripts/ecom review --store <domain>`. Give the sync time and follow the
[data source guide](../ecom/references/data-sources.md) for connection or sync issues.
Review the whole data range unless the user asked for one window.

## Read the result

- `metadata` gives the data range, the currency and the revenue definition.
- `periods` holds the trailing windows the data fully covers (30d, 90d,
  365d). Each has `summary`, `kpi_tree` (new vs returning, plus refunds and
  cancellations when the file has them), `drivers` (order volume, order
  value, mix, adjustments) and `comparison`. The 365d window adds
  `monthly_trend` and `repeat_purchase_rate`.
- Fields ending in `_change` are proportions against the prior window
  (0.08 means +8%). When `comparison.available` is false, the prior window is
  not fully inside the data, and the change fields and drivers are null.
- `health.checks` are pass / watch / fail signals across revenue, customers
  and products, or `na` when the data cannot support a verdict.
  `health.top_issues` is the failing subset, sorted by impact.
- `action_candidates` are the engine's suggestions. Treat them as raw
  material to refine in business language, not as text to copy.
- `data_quality` lists warnings such as a partial latest month.

The full schema is in [references/review-schema.md](references/review-schema.md).

## Write the review

The default shape is below, with templates in
[references/report-format.md](references/report-format.md). It is a default,
not a contract: when the user asks for a different length, audience, focus or
format, follow the request.

1. **Executive summary.** The story in a few lines, then a scoreboard.
2. **One section per available window.** 30 days for the current pulse, 90
   days for momentum, 365 days for structure. Each has the KPI tree with
   🟢 / 🟡 / 🔴 markers, the drivers, and the findings that matter there.
3. **Action plan.** A few actions grouped by time horizon, each with a
   success metric, followed by the metrics that must not get worse.
4. **Data notes.** The range, currency, revenue definition and gaps.

Use judgment on the content:

- Choose findings by evidence and business impact. A short review of a
  healthy store is a good review. Do not manufacture problems or surprises to
  fill a section.
- For each finding, say what the data shows, why it matters for this
  business, and what to do about it. An action with a number or a deadline
  is more useful than a direction.
- State a finding once, in the window where it is clearest. Connect related
  signals into one cause instead of listing them separately.

Load these as the review needs them:

| File | Use it for |
|---|---|
| [report-format.md](references/report-format.md) | Section templates and the KPI tree layout |
| [review-narratives.md](references/review-narratives.md) | Choosing the story arc, with worked examples |
| [finding-clusters.md](references/finding-clusters.md) | Grouping related checks into one theme |
| [recommended-actions.md](references/recommended-actions.md) | Turning watch and fail checks into actions |
| [impact-formulas.md](references/impact-formulas.md) | Estimating the revenue impact of a fix |
| [health-checks.md](references/health-checks.md) | What a check measures and its thresholds |
| [../ecom/references/benchmarks.md](../ecom/references/benchmarks.md) | Comparing a KPI with industry ranges |

## Accuracy guardrails

- **Traceable numbers.** Every figure comes from `review.json` or from a
  calculation on its values that you can state. Do not quote figures from a
  source you have not read. Recommending that the user check another system
  is fine.
- **Comparisons.** When a window has no valid comparison, give its absolute
  figures and say why there is no trend. Never extrapolate one from a partial
  window.
- **Data gaps.** A warning in `data_quality` that affects a conclusion goes
  next to that conclusion, and again in the data notes. A partial month is not
  a month-over-month signal.
- **Currency and revenue definition.** Take both from `metadata`. If either
  is unknown, say so.
- **Measurement vs cause.** The driver decomposition is measured. The reason
  behind it is a hypothesis unless the data shows it. Label it as one.
- **Signals, not scores.** Report pass / watch / fail. Do not invent
  composite scores or grades, and leave internal check ids out of the text.

## Deliver

Write `REVIEW.md` (or `REVIEW_{PERIOD}.md` for a single window) to the output
directory, in the user's language throughout. Then give a short summary in
the conversation: the headline, the most important finding and the first
action.
