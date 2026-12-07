

<p align="center">
  <img src="assets/banner.png" alt="Claude Ecom" width="100%">
</p>

# claude-ecom

Ask questions about your store's order data, or turn it into a full business review — KPI decomposition, prioritized findings, and concrete next actions.

<p align="center">
  <img src="assets/claude_ecom_demo.gif" alt="claude-ecom demo" width="100%">
</p>

---

## Who This Is For

- Data Analysts / Marketers who write monthly business reviews from scratch every time
- D2C brand owners, retail managers, or ecommerce managers without an analyst on staff
- Anyone who knows revenue dropped but can't explain why

## Quick Start

The plugin is published as `ecommerce-skills`. Install it in Claude Code (2.1.275 or later):

```
/plugin install ecommerce-skills --marketplace takechanman1228/claude-ecom
```

On older versions:

```
/plugin marketplace add takechanman1228/claude-ecom
/plugin install ecommerce-skills@ecommerce-skills
```

Connect a Shopify store or put an orders CSV in the project and ask about it. The first question that uses the bundled engine installs its Python libraries into a private environment (`~/.local/share/claude-ecom/`, or `CLAUDE_ECOM_HOME` if set). This can take up to a minute. The plugin requires Claude Code (or Codex, see below) and Python 3.10+ or [uv](https://docs.astral.sh/uv/). The launcher uses uv when available.

## Usage

### Ask a question

Ask in plain language, or start with `/ecommerce-skills:ecom`:

- "How was last month?"
- "Why did revenue drop in October?"
- "What are our best sellers this quarter, and what moved most?"
- "How is repeat purchase over the last 90 days?"

The `ecom` skill runs the one computation that answers the question and replies in the conversation, with the period, the revenue definition, the currency, and any gap in the data next to the conclusion it affects. No report file is written.

### Customer questions

| Ask | What comes back |
|---|---|
| “How are our customers doing?” | Purchasing customers, repeat rate, spend concentration, tiers, and available retention and second-purchase measures. |
| “How many January buyers returned, and what were they worth after 90 days?” | Purchases by cohort, later-day repeat rates, and observed revenue per buyer at the same customer age. |
| “How many prior buyers did we keep?” | Kept, new, returned and lost customers, with the dates and identification coverage for both windows. |
| “When do customers buy again?” | A cumulative repeat curve and return-time percentiles from buyers with equal follow-up. |
| “Who moved up a tier or stopped buying?” | A tier transition matrix or a local CSV for lapsed high-spend buyers. |

Use `ecom customers --help` for the commands. Each accepts an orders file or
`--store` for a local Shopify cache. See the
[customer analytics guide](skills/ecom/references/customers.md) for definitions
and coverage rules.

### Connect Shopify

Install Node 22.12+ and Shopify CLI 4.9.4+ (`npm install -g @shopify/cli@latest`).
Ask the `ecom` skill to connect your Shopify store and give it your
`myshopify.com` domain. Approve read access in your browser. The first sync
can take several minutes and resumes on the next call if it's still running.

Then ask questions such as “How did last month's Net sales compare with the
previous month?”, “Which products sold most this quarter?” or “Do last
month's sales and order counts match Shopify's report?”

For the standalone engine, install with `pip install ".[parquet]"` and run:

```bash
ecom shopify connect --store example-store.myshopify.com
ecom shopify sync --store example-store.myshopify.com
ecom query --store example-store.myshopify.com --period last-month
ecom review --store example-store.myshopify.com
ecom shopify check --store example-store.myshopify.com
```

Shopify CLI keeps the authorization. The engine stores order data locally
under `~/.local/share/claude-ecom/shopify/` (or under `CLAUDE_ECOM_HOME`).
`ecom shopify status` shows sessions and cache dates. Use
`ecom shopify forget --store example-store.myshopify.com` to remove the
local order cache. Shopify's CLI authorization remains available.

### Full business review

Ask for "a business review of orders.csv", or run `/ecommerce-skills:ecom-review`. The `ecom-review` skill writes `REVIEW.md`. An excerpt:

```
# Business Review
> Revenue reached $9.37M for the year, essentially flat YoY (-1.7%), despite strong
> short-term momentum — the last 90 days surged 84% and November posted +28.5%,
> both driven by Q4 seasonal demand rather than structural growth. The flat annual...

           30d Pulse       90d Momentum     365d Structure
Revenue    $1.47M (+ 28%)  $3.73M (+ 84%)   $9.37M (= -2%)
Orders     3,499 (+ 26%)   8,814 (+ 60%)    24,812 (- 11%)
AOV        $419 (+ 2%)     $424 (+ 15%)     $378 (+ 10%)
Customers  1,676 (+ 11%)   2,918 (+ 51%)    4,296 (= flat)
```

By default: executive summary → one section per 30d / 90d / 365d window, with KPI trees (new vs returning customers) and 🔴/🟡/🟢 signals → findings with "what / why / what to do" → action plan with success metrics → data notes. Ask for a different length, audience, focus or format and the review follows the request.
[See a full example output →](examples/online-retail-ii/REVIEW.md)

### CLI only (no agent)

The compute engine works on its own and prints the numbers without the narrative. Run these commands from a checkout:

```bash
pip install .
ecom query orders.csv --period last-month                 # one period vs the prior one, as JSON
ecom query orders.csv --period 2026-Q3 --compare yoy --by product
ecom review orders.csv                                    # writes review.json (30d / 90d / 365d)
ecom validate orders.csv                                  # shows how the file will be read
```

`ecom query` takes any date range (`--start` / `--end`) or period (`last-month`, `2026-03`, `2026-Q1`, `90d`, ...), a list of metrics, an optional breakdown (`--by day|week|month|product|category|customer_type|<column>`) and a comparison (`--compare prior|yoy|none`). Run `ecom query --help` for every metric and option.

`ecom validate` prints the column mapping, the grain (order or line item), the date range, the currency, the revenue definition and any load warnings. When the file does not state a fact, state it yourself; `ecom query` and `ecom review` take the same options:

| Option | States |
|---|---|
| `--currency JPY` | the currency of the amounts |
| `--revenue-definition "Net sales after discounts, before tax and shipping"` | what the amount column includes |
| `--date-format dayfirst` (or `monthfirst`, or a strptime pattern) | how dates such as `05/01/2025` are written |
| `--timezone America/New_York` | the store's time zone, for timestamps that carry a UTC offset |
| `--data-start 2025-01-01`, `--data-end 2025-12-31` | the days the export covers, when it is wider than the first and last order |
| `--as-of 2025-11-30` | a cut-off: later orders are ignored everywhere |

`--date-format` and `--timezone` also work on `ecom validate`.

## Input

Any e-commerce/retail orders CSV works, with one row per order or per line item. Parquet files (`.parquet`, `.pq`) work too: the plugin's private environment includes pyarrow, and you can add it to the CLI with `pip install ".[parquet]"` from a checkout.

Required columns: order ID, order date, customer ID or email, revenue (after discounts, before tax/shipping).
Optional (enables deeper analysis): quantity, SKU or product name, category, discount amount, currency. In many cases, column names don't need to match exactly.

Shopify order exports are recognised as they are: revenue is net sales (Subtotal, after discounts, before tax and shipping), cancelled, voided and expired orders are excluded, and refunds are reported but not deducted. The currency is read from the data; without a currency column it is reported as unknown unless you state it, never assumed.

In other files, a refund or cancellation recorded as its own document with a negative total (for example `C1001`) counts in revenue but is not an order: it is left out of order, customer, repeat and product figures and reported as `adjustments`.

**Connected data sources.** The Shopify ledger uses Shopify Net sales,
including returns and edits on the dates Shopify records them. The underlying
Shopify CLI export and conversion were verified against a live store's
ShopifyQL sales reports. For other connected sources, see the
[data source guide](skills/ecom/references/data-sources.md).

## How It Works

```
Orders CSV → Python engine → ecom query (JSON)  → agent → answer in the conversation
                           → ecom review (review.json) → agent → REVIEW.md
```

Python computes every KPI and runs up to 16 health checks. The agent decides what to compute, reads the structured output and writes the explanation; it uses measured figures and states why a figure is unavailable. Top issues list failures before watches, then sort by observed amount and check ID.

A change against an earlier period is reported only when that period is inside the data: every day for periods under 100 days, and all but one day per hundred for longer ones (three days for a 365-day window). Otherwise the change is left out and the output says why, instead of turning missing days into a growth rate. Files cover their first through last order dates by default. Use `--data-start` and `--data-end` when a file also covers days with zero orders. With `--store`, query periods use the store's local calendar and report any days missing from the cache.

## Codex

The skills follow the open [Agent Skills](https://agentskills.io) format, so they also work in Codex:

```bash
codex plugin marketplace add takechanman1228/claude-ecom
codex plugin add ecommerce-skills@ecommerce-skills
```

Or copy (or symlink) `skills/ecom` and `skills/ecom-review` side by side into `~/.agents/skills/` or a repository's `.agents/skills/`. The two folders include the engine and launcher. The plugin route has been tested from a local checkout, not yet from GitHub.

## Upgrading

- **From 0.2.x:** the plugin was renamed from `claude-ecom` to `ecommerce-skills`. Run `/plugin uninstall claude-ecom@claude-ecom`, then `/plugin marketplace remove claude-ecom`, then the install line above (the exact steps may need adjusting for your Claude Code version). Numbers on Shopify exports, comparison windows and some order-level checks differ from 0.2.0 (see [CHANGELOG](CHANGELOG.md)). The plugin no longer puts `ecom` on your PATH; run `pip install .` from a checkout to install the CLI.
- **From 0.1.x (curl installer):** that copy in `~/.claude/skills/ecom` conflicts with the plugin. Remove it with `rm -rf ~/.claude/skills/ecom`.

## Example

Tested on [Online Retail II](https://archive.ics.uci.edu/dataset/502/online+retail+ii) (UCI, CC BY 4.0) — a real UK retailer with ~1M transactions over 2 years.

[See the full report →](examples/online-retail-ii/REVIEW.md) | [Try it yourself →](examples/online-retail-ii/)

## Development

See [CONTRIBUTING.md](CONTRIBUTING.md) for tests, the eval suite (`evals/`) and live plugin testing.

## Roadmap

- [ ] Shopify API integration (skip CSV export)
- [ ] Weekly digest mode
- [ ] Multi-store comparison

## Acknowledgements

Inspired by [claude-ads](https://github.com/AgriciDaniel/claude-ads) by [@AgriciDaniel](https://github.com/AgriciDaniel).

## License

MIT
