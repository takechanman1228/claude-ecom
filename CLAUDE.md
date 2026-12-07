# CLAUDE.md

## Project: claude-ecom

Ecommerce data analytics toolkit: a Python engine that computes KPIs from
order data, and two agent skills that tell an AI agent how to use it.

Names: the repo, Python package, data dir and env var are `claude-ecom`
(`claude_ecom` import, `ecom` command, `CLAUDE_ECOM_HOME`); the plugin and
its marketplace are `ecommerce-skills` (Claude Code rejects third-party
plugin names starting with `claude-`).

## Architecture: Hybrid (Python Compute + LLM Interpretation)

```
Order data (CSV / Parquet, or a local Shopify sync cache)
    |
    v
Python engine (skills/ecom/engine/claude_ecom/)  <-- Deterministic: loading, KPIs, comparisons, checks
    |   ecom query  -> one JSON document on stdout (one question)
    |   ecom customers -> customer analytics JSON and optional local lapsed CSV
    |   ecom review -> review.json / review_{period}.json (full review)
    v
Agent skills (skills/)        <-- LLM: picks what to compute, interprets the output
    |   ecom        -> answer in the conversation, no file
    |   ecom-review -> REVIEW.md / REVIEW_{PERIOD}.md
```

**Key principle:** Python computes the numbers. The agent interprets them and
never estimates a number the engine can compute.

## Structure

```
skills/               # Agent Skills standard; frontmatter: name, description,
                      #   license, compatibility, allowed-tools only
  ecom/               # Questions about a store, answered inline
    SKILL.md
    references/       # data-sources.md, customers.md
    scripts/ecom      # Launcher: installs dependencies, then runs the bundled engine
    engine/
      requirements.txt  # Launcher dependencies, including pyarrow
      claude_ecom/          # Bundled Python package (pip install -e .)
        cli.py              # Click CLI: ecom query | customers | review | validate | shopify
        shopify.py          # Convert Shopify's sales ledger to Parquet
        shopify_cli.py      # Run Shopify CLI and interpret its JSON
        shopify_sync.py     # Sync and check the local Shopify cache
        shopify_queries/    # Bundled Admin API queries
        query.py            # ecom query: periods, metrics, breakdowns, comparisons
        customers.py        # Purchase history, identification, repeat and retention
        customer_cohorts.py # Acquisition cohorts and observed value
        customer_tiers.py   # Spend tiers, movement and lapse
        customer_report.py  # Coverage and JSON formatting for customer commands
        loader.py           # CSV/Parquet loading; Shopify normalisation; currency,
                            #   revenue definition, grain, warnings on DataFrame.attrs
        periods.py          # Trailing windows, window coverage (complete-window rule)
        review_engine.py    # Period-based review builder (30d/90d/365d) + checks
        report.py           # review.json writer (strict JSON, no NaN/Infinity)
        checks.py           # Check results, ranking, and action candidates
        metrics.py cohort.py product.py pricing.py   # KPI building blocks
    agents/openai.yaml  # Codex UI metadata
  ecom-review/        # Full business review -> REVIEW.md
    SKILL.md
    references/       # review-schema, report-format, health-checks
    scripts/ecom      # Forwards to ../../ecom/scripts/ecom
    agents/openai.yaml
.agents/skills/       # Symlinks to skills/* so Codex sees them in this repo
.claude-plugin/       # plugin.json + marketplace.json
evals/                # Eval suite for `claude plugin eval` (see evals/README.md)
tests/                # pytest (incl. test_perf.py, test_launcher.py)
```

There is no `hooks/` and no `bin/` (claude.ai and Cowork do not install a
plugin with `bin/`); `tests/test_launcher.py` checks this.

## Distribution

Plugin-first: installed via `/plugin install ecommerce-skills --marketplace
takechanman1228/claude-ecom` (skills: `/ecommerce-skills:ecom`,
`/ecommerce-skills:ecom-review`); Codex via
`codex plugin add ecommerce-skills@ecommerce-skills` or by copying both skill
folders into `.agents/skills/`. The `ecom` skill includes the engine.
On first use the launcher installs its libraries into a private environment at
`~/.local/share/claude-ecom/` (override with `CLAUDE_ECOM_HOME`). It reuses that
environment while `engine/requirements.txt` has the same SHA-256 hash. Skills
call the launcher by path (`${CLAUDE_SKILL_DIR}/scripts/ecom`). Its stdout
belongs to the engine, and launcher messages go to stderr.

Validate with `claude plugin validate .` (CI does the same; `--strict` turns
the warning about this `CLAUDE.md` at the plugin root into a failure); test
live with `claude --plugin-dir .`. SKILL.md body must avoid `$` immediately
followed by a digit (positional-argument substitution).

## Commands

```bash
pip install -e ".[dev]"       # Install for development
pytest tests/ -v              # Run tests (perf test included)
ecom query orders.csv --period last-month --by customer_type   # One question (JSON)
ecom customers overview orders.csv --period 90d
ecom customers ltv orders.csv --by month --horizons 30,90,365
ecom customers lapsed orders.csv --output lapsed.csv
ecom review orders.csv        # Full review (generates review.json)
ecom review orders.csv --period 90d  # One window (review_90d.json)
ecom validate orders.csv      # Column mapping diagnostics
ecom shopify connect --store example-store.myshopify.com
ecom shopify sync --store example-store.myshopify.com
ecom shopify status
ecom query --store example-store.myshopify.com --period last-month
ecom review --store example-store.myshopify.com
ecom shopify check --store example-store.myshopify.com
ecom shopify forget --store example-store.myshopify.com
skills/ecom/scripts/ecom --force-reinstall   # Rebuild the launcher's dependency environment
claude plugin eval . --scaffold --allow-tools Bash Write Edit   # Evals (paid); one-time setup in evals/README.md
```

## Conventions

- Package name: `claude-ecom` (pip), `claude_ecom` (import)
- CLI entry point: `ecom` (defined in pyproject.toml)
- Version lives in four places that must agree (tested): `pyproject.toml`,
  `.claude-plugin/plugin.json`, `.claude-plugin/marketplace.json`,
  `skills/ecom/engine/claude_ecom/__init__.py`
- Check IDs are semantic snake_case keys (e.g., `monthly_performance_trend`, `repeat_purchase_rate`, `multi_item_order_rate`)
- Up to 16 checks across Revenue, Customer, and Product
- Each check returns pass / watch / fail, or na when it cannot be judged (no numeric scores)
- Order-level figures (orders, AOV, repeat, intervals) are computed per order, never per row
- A change is reported only when the comparison window is inside the data
  (at most `days // 100` of its days missing: none under 100 days, 3 for
  365); otherwise change fields are null with a reason. Missing days are
  unknown, not zero, unless `--data-start` / `--data-end` declare them covered
- Rows with `is_adjustment` (supplied or inferred from negative order totals) count in revenue only, never as orders,
  customers, units or products
- Currency and revenue definition come from the data (or the caller); never assume them
- Python handles computation; the agent handles interpretation
- Reference files (`skills/*/references/*.md`) document engine definitions, data sources and report format
- Reports output to current directory by default (--output flag)
- Never present raw numbers without business context; state data gaps next to the conclusion they affect
