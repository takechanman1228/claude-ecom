# Changelog

All notable changes to this project will be documented in this file.
The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/).

## [0.5.0] — 2026-12-06

- Added `ecom customers overview|cohorts|ltv|tiers|retention|second-order|lapsed`
  to the existing `ecom` skill. All commands accept an order file or a local
  Shopify cache. Cohorts and observed LTV support cuts by first-order discount
  or lead SKU. Lapsed lists are written to local CSVs, with aggregates on stdout.
- Cohort figures use equal follow-up and carry explicit maturity dates.
  Comparisons omit small, partial and first-seen-only cohorts. Customer
  behavior rates require at least 50% identified purchase revenue.
- Query adds `first_order_revenue`, `later_order_revenue` and
  `identified_revenue_share`. The existing new-versus-returning customer
  split still classifies all purchases in the window by customer.
- Query and review withhold the repeat purchase rate when less than half
  of purchase revenue is identified. Review's later-order revenue check now
  counts other orders placed on the first day. Its concentration check rounds
  the top decile customer count up and uses identified purchase revenue.
- Review's second-purchase check uses the median later-day gap among buyers
  who return within 365 days, for an acquisition window with full follow-up.
- Generic files can supply `is_adjustment` explicitly. Adjustment rows keep
  their recorded dates, including when they share a purchase order ID.
  Missing flags use the same negative-order-total inference as files
  without roles. Partly blank columns trigger a warning. Parquet flags
  can use numeric 0 and 1.
- Cohort value is withheld when identification is too low. Activity counts
  require a complete calendar period.
- Reviews also withhold the later-order revenue share below 50% identified
  purchase revenue and label first orders as first observed in the timing
  check when complete history is unconfirmed.
- Customer commands show loader error details and the Shopify order status
  warning from the cache.

## [0.4.1] — 2026-12-06

- Combined monthly revenue, order volume, and AOV into one monthly
  performance check with three component results. Removed converting SKU
  rate, price tier distribution, and the three RFM segment share checks.
  Their cutoffs did not establish whether a store was healthy.
- Added a synthetic order-line contract that pins the principal metrics
  and records pending definition changes as strict expected failures.
- Replaced generic benchmarks, calendars and action recipes with shorter
  references to engine definitions and the report format.
- ABC classification includes the product that crosses 80% of cumulative
  revenue in class A and the product that crosses 95% in class B.
- Removed estimated annual impact from reviews. The estimates applied fixed
  percentages of revenue to severity or assumed discount recovery without
  measuring it. Review JSON `version` is now `0.4.1`. Top issues list fail
  before watch, then by severity, then the largest directly observed amounts where available,
  then check ID. Revenue driver contributions remain available.

## [0.4.0] — 2026-12-06

- Added `ecom shopify connect`, `sync`, `status`, `check`, and `forget`.
  Connect through Shopify CLI, resume long exports, refresh changed orders
  in a private cache, and compare monthly Net sales and orders to Shopify.
- Both skills can use a connected Shopify store. Use `--store` with
  `ecom query` and `ecom review` to read its cache.
- Shopify cache analyses end on the last complete day before the sync in the store's time zone.

- Added `ecom shopify convert` to turn local Shopify bulk sales exports into
  Parquet. The command checks export completeness, reports exclusions, and
  can replace complete sets of changed orders in an existing file.
- Added purchase and post-order row roles. Revenue includes later refunds,
  returns and edits on their event dates. Orders, customers, AOV and units
  describe the original purchases. Product revenue includes post-order
  activity, and legacy adjustment documents still contribute to revenue only.
- The loader reads the revenue definition, currency, time zone and warnings
  from the schema metadata supplied by the converter.
- Shopify ledger warnings report cancelled orders, their remaining net sales,
  and orders with voided or expired payments. The bulk queries capture
  financial status without filtering out these orders.
- Lifecycle checks use a falling daily revenue slope to identify decline even
  when mean daily revenue is zero or negative. Products without a defensible
  stage on that base are counted separately.
- Files without `row_type` derive `is_adjustment` from negative order totals
  and warn when they supply their own `is_adjustment` column.
- Basket checks report `na` when there is one purchase row per order, including
  files with `row_type`. Missing-quantity warnings name the affected query or
  comparison range.

## [0.3.1] — 2026-12-06

Copy `skills/ecom` and `skills/ecom-review` side by side to use them on
their own. The Python engine comes with the `ecom` skill, so no
`claude-ecom` package is fetched from PyPI. The first run installs only
the libraries the engine needs. Later runs reuse the private environment
until the requirements file changes.

## [0.3.0] — 2026-12-06

Two skills (questions and full reviews), a new `ecom query` command,
corrected numbers, a much faster engine, and a launcher without a session
hook or `bin/`. The plugin is renamed to `ecommerce-skills`.

### Plugin renamed to `ecommerce-skills`
Current Claude Code rejects third-party plugin names that start with
`claude-`. The plugin and its marketplace are now `ecommerce-skills`:
install with `/plugin install ecommerce-skills --marketplace
takechanman1228/claude-ecom` (Claude Code 2.1.275+) or
`/plugin marketplace add takechanman1228/claude-ecom` then
`/plugin install ecommerce-skills@ecommerce-skills`. The skills are
`/ecommerce-skills:ecom` and `/ecommerce-skills:ecom-review`. The GitHub
repository, the PyPI package `claude-ecom`, the `claude_ecom` import, the
`ecom` command, `~/.local/share/claude-ecom` and `CLAUDE_ECOM_HOME` keep
their names.

Upgrading from 0.2.x (the exact steps may need adjusting): run
`/plugin uninstall claude-ecom@claude-ecom`, then
`/plugin marketplace update claude-ecom` or remove and re-add the
marketplace, then install `ecommerce-skills@ecommerce-skills`.

### Numbers that differ from 0.2.0
Running 0.3.0 on the same file can give different results. These changes
are deliberate:
- **Shopify revenue.** Order exports now use `Subtotal` allocated across
  line items (net sales after discounts, before tax and shipping) instead of
  `Total`, which includes tax and shipping. Cancelled, voided and expired
  orders are excluded and reported. Refunds are reported but not deducted.
- **Shopify dates and customers.** Order dates stay on the store's local
  calendar day; 0.2.0 converted them to UTC, which moved late-evening orders
  into the next day or month. Emails are lower-cased, so one customer is not
  counted twice because of letter case.
- **Coverage rule.** A trailing window (30d / 90d / 365d) is included when
  the data covers the window itself (30 / 90 / 365 days), not 45 / 120 / 400
  days. A change against the prior window is reported only when that window
  is inside the data: every day for windows under 100 days, and all but one
  day per hundred for longer ones (three for 365 days). Otherwise the change
  fields and drivers are null and the output says why. In 0.2.0, 401 days of
  flat sales produced +913.9% year-over-year growth because the prior
  365-day window held 36 days of data. The data is taken to run from its
  first to its last order date; `--data-start` / `--data-end` declare a
  wider range, and days inside it without orders count as zero sales.
- **Month-over-month checks** skip a partial latest month, compare the last
  two complete months, and compare revenue and orders as averages per day,
  so a 28-day February is not a decline against a 31-day January. A complete
  month without any orders is a fall to zero, not a month to skip.
- **Periods still in progress** (`this-month`, `this-quarter`, `this-year`)
  are compared with the same number of days at the start of the previous
  period. When that period is shorter, no change is reported.
- **Refund and cancellation documents.** In generic files, an order id whose
  amounts sum to a negative total (for example `C1001` in Online Retail II)
  still counts in revenue but is no longer an order: it is left out of
  order, customer, new and returning, repeat, unit and product figures, and
  reported as `adjustments`. Revenue shares are taken of revenue before
  adjustments, so they stay between 0 and 1.
- **Generic files are read more strictly.**
  - Day-first or month-first is decided for the whole date column, not per
    value; an undecidable column is read month-first with a warning, and
    `--date-format` states it.
  - Order ids, customer ids and SKUs are read as text and trimmed, and
    emails are lower-cased, so `Alice@Example.com` and `alice@example.com`
    are one customer and long numeric ids are not merged.
  - Rows without an order id or without a usable amount are dropped with a
    warning that gives the rows and revenue involved; they were kept as
    orders, the latter with zero revenue.
  - Every line of an order takes the order's earliest timestamp, so an
    order is not counted in two periods.
  - A column named for tax, shipping, fees, refunds or discounts is never
    taken as the revenue column.
  - Amounts written with a decimal comma or thousands dot are read by one
    rule per column, with a warning.
  - Dates given as numbers such as 20250113 are read as dates; they could
    land in 1970.
  - A discount column written with minus signs is read as amounts given
    away (with a warning); it produced negative discount rates.
- **Shopify exports:** exact duplicate rows are dropped with a warning, and
  an order without a discount has a discount of exactly zero (allocation
  left a float residue that counted it as discounted).
- **Customer segments (RFM).** Recency is scored against the store's typical
  interval between purchases and frequency from the order count, so
  customers with the same history get the same score and a one-time buyer
  is never a Champion or Loyal. The three segment checks are "na" when
  fewer than 10 customers have ordered on two different days.
- **Product lifecycle and discount trend** use whole calendar months only
  (lifecycle compares revenue per day); an unfinished month made every
  product look like it was declining.
- **Order grain on line-item files.** Average purchase interval,
  discounted-order ratio and multi-item order rate were computed per row and
  are now computed per order (a multi-item order has two or more distinct
  products). Cross-sell analysis no longer drops numeric SKUs.
- **Currency** is read from the data and reported as unknown when absent;
  0.2.0 wrote USD into review.json for every file.
- **Revenue drivers.** The change in revenue is split into a volume effect,
  an AOV effect within customer segments, a mix effect from the shift in
  the share of orders between new, returning and unidentified customers, and
  the change in adjustments. The four sum to the revenue change. In 0.2.0
  the mix effect was always zero.
- **Orders without a customer id** stay in revenue and orders but are no
  longer counted as returning customers. They are reported as their own
  line (`unknown_customer_revenue`, `unknown_customer_orders`).
- **Days to second purchase** is the mean number of calendar days from a
  customer's first order to their second. 0.2.0 fed this check the gap
  between all consecutive orders.
- **Impact estimates** use revenue scaled to 365 days for data of any
  length (0.2.0 used total revenue for files longer than a year), and a
  watch result counts for half of a fail (0.2.0 gave both the same figure).
- **Checks that cannot be evaluated report "na" instead of failing:** the
  free-shipping check when too few orders sit below the suggested level,
  the multi-item and cross-sell checks on files with one row per order,
  month-over-month checks against a month with no revenue, and the
  lifecycle and discount-trend checks without enough whole months.
- **New and returning customer changes** are null when the data holds no
  history before the comparison window, since every customer in that window
  would look new.

### Third-review fixes

- Mixed-currency input requires `--only-currency CODE` in query and review.
  The error and `validate` report the same per-currency rows, orders and
  amounts. Filtered output lists source rows left out by currency.
- Money uses the currency's minor unit, including three-decimal currencies
  such as KWD and zero-decimal currencies such as JPY. Shopify line allocations
  distribute whole minor units by largest remainder with deterministic ties.
- Historical Shopify analyses warn about later cancellations or dated
  refunds and identify refunds of unknown timing. They use export-time status.
- A blank Shopify Subtotal falls back to Total less Shipping and Taxes when
  all three are usable. Orders whose net sales cannot be derived are dropped
  with a warning.
- Query and review share the customer-history rule. Query leaves changes in
  new and returning customer figures and breakdown rows null when comparison
  history is too short. Revenue and order changes remain available.
- Every order line uses the order's first non-missing customer ID. Orders
  with conflicting IDs produce a warning.
- Literal values such as `NA` and `NULL` survive in SKUs and descriptions. IDs,
  dates and numbers interpret explicit missing-value tokens where applicable.
- The skills describe the combined AOV effect and clarify that sorting by
  change applies to non-time breakdowns.

### Added
- `ecom-review` skill: writes the full business review (`REVIEW.md`). The
  `ecom` skill now answers individual questions ("how was last month?",
  "why did revenue drop?") in the conversation, with the smallest
  computation that settles them.
- `ecom query`: any date range or calendar period, chosen metrics, an
  optional breakdown (day, week, month, product, category, new vs returning,
  or any column), and a comparison with the prior period or the same period
  a year earlier, printed as one JSON document on stdout. "Last month" no
  longer needs 400 days of data.
- `skills/ecom/references/data-sources.md`: working from a connected store
  source (Shopify through its own CLI, a SQL warehouse) instead of a CSV
  export. These routes have not been tested against live accounts.
- The revenue definition, currency, grain (order or line item) and load
  warnings (excluded orders, refunds, missing customers, unreadable values)
  are carried into review.json `metadata` / `data_quality` and into
  `ecom query` output.
- `--currency` and `--revenue-definition` on `ecom query` and `ecom review`
  declare what the file does not state; a currency in the file takes
  precedence and a conflict is reported. `--date-format` and `--timezone`
  (also on `ecom validate`) state how dates are written and the store's time
  zone; `--data-start` / `--data-end` state the days the export covers;
  `--as-of` ignores every order after a date.
- Timestamps that arrive in UTC are flagged, since the order date may differ
  from the store's local day; `--timezone` converts them.
- Exact duplicate rows in a generic file are reported with their count and
  revenue (they are kept, since two identical lines can be legitimate).
- `ecom validate` also shows how the file will be loaded: format, grain,
  row and order counts, date range, currency, revenue definition and load
  warnings.
- Codex support: `codex plugin marketplace add takechanman1228/claude-ecom`
  then `codex plugin add ecommerce-skills@ecommerce-skills` (tested from a
  local path, not yet from GitHub), or copy the two skill folders into
  `~/.agents/skills/` or `.agents/skills/`. Each skill has
  `agents/openai.yaml` UI metadata; `.agents/skills/` in this repo links to
  the skills.
- `evals/`: an eval suite for `claude plugin eval`.
- Tests for performance (`tests/test_perf.py`), the launcher and version
  sync (`tests/test_launcher.py`); CI runs shellcheck on the launcher and a
  real install with uv and with pip.

### Changed
- Skills follow the open Agent Skills standard: frontmatter limited to
  `name`, `description`, `license`, `compatibility` and `allowed-tools`.
  Trigger phrases moved from `when_to_use` into `description`;
  `argument-hint` dropped.
- References split between the two skills and rewritten. The review's
  report shape is a default that follows the user's request for length,
  audience, focus or format, not a fixed contract. Both skills state a data
  gap next to the conclusion it affects.
- The launcher moved from `bin/ecom` to `skills/ecom/scripts/ecom` (with a
  forwarding `skills/ecom-review/scripts/ecom`). It installs the backend on
  first use instead of at session start, into `~/.local/share/claude-ecom/`
  (override with `CLAUDE_ECOM_HOME`), using uv when available and otherwise
  `python3 -m venv` + pip. Install output goes to `install.log`; stdout
  carries only engine output. Skills call the launcher by path, so the
  plugin no longer puts `ecom` on PATH. Installing the Python package
  from a checkout provides the `ecom` command.
- Speed: per-customer Python loops replaced with vectorised pandas. Full
  review on synthetic data (M-series Mac): 200k rows from 59 s to about 1 s,
  1M rows from 145 s to about 4 s (about 7 s on pandas 2). `ecom query`
  answers on a 1M-row file in 1 to 2 s including load.
- `ecom review` writes its progress messages to stderr.

### Fixed
- Parquet input (`.parquet`, `.pq`) now loads; it was read as CSV. The
  launcher's environment includes `pyarrow`. For direct CLI use, run
  `pip install ".[parquet]"` from a checkout.
- `claude_ecom.__version__` reported 0.1.3 in 0.2.0. All version strings
  agreed in the 0.3.0 release. A test checks that the package and plugin
  versions agree.
- review.json and `ecom query` output never contain Infinity or NaN
  (unavailable values are null).
- The suggested free-shipping level is rounded to three significant
  figures; rounding to the nearest 100 made it zero for dollar-scale stores.
- The data span counts both end dates (a file from 1 January to 30 December
  covers 364 days, not 363).
- The finding clusters the skill reads about are now written to review.json
  (`health.clusters`).
- An empty or header-only file, or one in which no usable order remains
  (every order cancelled, for example), ends with a message and a non-zero
  exit status (`ecom query` returns a JSON error) instead of a traceback,
  failed checks or an all-zero review.json.

### Removed
- SessionStart hook (`hooks/hooks.json`) and `bin/ecom`. Per Claude Code's
  plugin reference, claude.ai and Cowork do not install a plugin that has a
  `bin/` directory.
- `skills/ecom/references/focused-query.md`; `ecom query` does its job.

## [0.2.0] — 2026-06-11

Plugin-first distribution and skill refactor.

### Changed
- The Claude Code plugin is now the primary install path
  (`/plugin marketplace add takechanman1228/claude-ecom` then
  `/plugin install claude-ecom@claude-ecom`)
- New self-bootstrapping launcher `bin/ecom` (on PATH while the plugin is
  enabled): installs the Python backend into a persistent venv at
  `~/.local/share/claude-ecom/` that survives plugin updates, and
  reinstalls automatically when the plugin version changes (fixes stale
  venvs after updates)
- SKILL.md slimmed from 564 to ~190 lines per current skill guidelines
  (<500 lines); details split into three new on-demand references:
  `review-schema.md`, `report-format.md`, `focused-query.md`
- Skill frontmatter modernized: trigger phrases moved to `when_to_use`,
  `allowed-tools` narrowed to `Bash(ecom *)`, stale `version` field
  dropped (plugin.json is the single version source)
- Dollar amounts followed by digits removed from SKILL.md body (they
  collide with positional-argument substitution in current Claude Code)
- CI validates the plugin with `claude plugin validate --strict`
  (replaces validate-skills.sh)

### Removed
- Legacy curl installer: `install.sh`, `install.ps1`, `uninstall.sh`,
  `uninstall.ps1` — see the README migration note for removing
  `~/.claude/skills/ecom`
- `validate-skills.sh` and `scripts/setup.sh`

## [0.1.0] — 2026-03-06

Initial release.

- Single `ecom review` command for full-store health review
- Multi-period architecture: 30d / 90d / 365d trailing windows with automatic data coverage detection
- ~30 health checks across Revenue (40%), Customer (30%), Product (30%)
- Each check returns pass / watch / fail
- KPI tree with growth drivers (AOV / volume / mix effects)
- review.json output with top issues and action candidates
- Claude Code skill (`/ecom review`) with full review and focused query modes
- Shopify CSV and generic CSV format support with fuzzy column mapping
- Install script for bash and PowerShell
