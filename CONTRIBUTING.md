# Contributing

Thanks for your interest in contributing to claude-ecom!

## Getting Started

```bash
git clone <your-fork-url>
cd claude-ecom
pip install -e ".[dev]"
pytest tests/ -v
```

## Adding New Checks

Each check produces a `CheckResult` with these fields:

```python
CheckResult(
    check_id="new_check_name",  # semantic snake_case key
    category="revenue",       # revenue | customer | product
    severity="high",          # critical | high | medium | low
    result="fail",            # pass | watch | warning | fail | na
    message="MoM revenue growth: -10.0%",
    current_value=-0.10,
    threshold=0.0,
)
```

**Severity guidelines:**

| Severity | When to use | Multiplier |
|----------|-------------|-----------|
| Critical | Direct revenue loss, data integrity | 5.0x |
| High | Significant missed opportunity | 3.0x |
| Medium | Improvement opportunity | 1.5x |
| Low | Nice-to-have optimization | 0.5x |

**Steps:**

1. Add the check function in the appropriate module (`claude_ecom/metrics.py`, `decomposition.py`, etc.)
2. Add the check definition to the matching reference file in `skills/ecom/references/`
3. Add the check to `_build_checks()` in `claude_ecom/review_engine.py`
4. Add a test in `tests/`
5. Run `pytest tests/ -v` to verify

## Pull Request Process

1. **Branch naming:** `feature/<description>`, `fix/<description>`, or `docs/<description>`
2. **Tests required:** All PRs must pass `pytest tests/ -v`
3. **Skill validation:** Run `claude plugin validate . --strict` if skills or plugin manifests were modified. To test the plugin live, start Claude Code with `claude --plugin-dir .` and use `/reload-plugins` after edits. The launcher (`bin/ecom`) installs the backend pinned to the version in `plugin.json`; after changing Python code without a version bump, run `bin/ecom --force-reinstall` to refresh the venv.
4. **One concern per PR:** Keep PRs focused on a single change

## Skill Quality Checklist

Before submitting, verify:

- [ ] `name` in frontmatter matches directory name
- [ ] `description` says what the skill does; `when_to_use` carries the trigger phrases (combined cap: 1,536 chars)
- [ ] SKILL.md stays under 500 lines — detail belongs in `references/`
- [ ] No `$` immediately followed by a digit in SKILL.md body (positional-argument substitution would corrupt it)
- [ ] Check thresholds are backed by industry benchmarks or documented reasoning
- [ ] No hardcoded paths or credentials
- [ ] Tests cover the new/changed functionality
