# Contributing

Thanks for your interest in contributing to claude-ecom!

## Getting Started

```bash
git clone <your-fork-url>
cd claude-ecom
pip install -e ".[dev]"
pytest tests/ -v
```

`tests/test_perf.py` runs the engine on a 200k-row synthetic store and fails
if per-customer Python loops come back. `tests/test_launcher.py` checks the
launcher, the version sync and that there is no `hooks/` or `bin/`; set
`ECOM_TEST_LAUNCHER=1` to also run a real install with uv and with pip (needs
network).

## Adding New Checks

Each check produces a `CheckResult` with these fields:

```python
CheckResult(
    check_id="new_check_name",  # semantic snake_case key
    category="revenue",       # revenue | customer | product
    severity="high",          # critical | high | medium | low
    result="fail",            # pass | watch | fail | na
    message="MoM revenue growth: -10.0%",
    current_value=-0.10,
    threshold=0.0,
)
```

**Severity guidelines:**

Severity orders `health.top_issues` and sets the action timeline. When a
check has no specific impact formula, it also sets the fallback revenue
impact estimate (a `watch` counts half).

| Severity | When to use | Fallback impact (share of annual revenue) |
|----------|-------------|-----------|
| Critical | Direct revenue loss, data integrity | 3% |
| High | Significant missed opportunity | 1.5% |
| Medium | Improvement opportunity | 0.5% |
| Low | Nice-to-have optimization | 0.1% |

**Steps:**

1. Add the computation in the appropriate module (`claude_ecom/metrics.py`, `cohort.py`, `product.py`, `pricing.py`). On line-item files, compute order-level figures per order, not per row.
2. Add the check to `_build_checks()` in `claude_ecom/review_engine.py`
3. Document it in `skills/ecom-review/references/health-checks.md` (and in `recommended-actions.md` / `finding-clusters.md` if it needs an action or belongs to a theme)
4. Add a test in `tests/`
5. Run `pytest tests/ -v` to verify

## Pull Request Process

1. **Branch naming:** `feature/<description>`, `fix/<description>`, or `docs/<description>`
2. **Tests required:** All PRs must pass `pytest tests/ -v`, `ruff check claude_ecom/ tests/` and `ruff format --check claude_ecom/ tests/`
3. **Plugin validation:** Run `claude plugin validate .` if skills or plugin manifests were modified (`--strict` fails on the warning that `CLAUDE.md` at the plugin root is not loaded as plugin context, which is expected here), and `shellcheck skills/ecom/scripts/ecom` if the launcher changed. To test the plugin live, start Claude Code with `claude --plugin-dir .` and use `/reload-plugins` after edits; the skills appear as `/ecommerce-skills:ecom` and `/ecommerce-skills:ecom-review`. The launcher installs the backend from your checkout, pinned to the version in `plugin.json`; after changing Python code without a version bump, run `skills/ecom/scripts/ecom --force-reinstall` to refresh the venv.
4. **Evals:** For changes to skills or to what the engine reports, run the eval suite in `evals/` with `claude plugin eval`. It starts real model sessions and needs some one-time setup; see [evals/README.md](evals/README.md).
5. **One concern per PR:** Keep PRs focused on a single change

## Releases

The version is stated in five places, and `tests/test_launcher.py` fails if
they differ: `pyproject.toml`, `.claude-plugin/plugin.json`,
`.claude-plugin/marketplace.json`, `claude_ecom/__init__.py` and
`skills/ecom/scripts/VERSION`. Publish the matching PyPI release: skill
folders copied without the rest of the repo install `claude-ecom==<VERSION>`
from PyPI.

## Skill Quality Checklist

Before submitting, verify:

- [ ] `name` in frontmatter matches directory name
- [ ] Frontmatter uses only the Agent Skills fields: `name`, `description`, `license`, `compatibility`, `allowed-tools`
- [ ] `description` says what the skill does and when to use it (and when not to)
- [ ] SKILL.md stays under 500 lines — detail belongs in `references/`
- [ ] No `$` immediately followed by a digit in SKILL.md body (positional-argument substitution would corrupt it)
- [ ] Engine calls go through `scripts/ecom` in the skill's directory, not an `ecom` on PATH
- [ ] Check thresholds are backed by industry benchmarks or documented reasoning
- [ ] No hardcoded paths or credentials
- [ ] Tests cover the new/changed functionality
