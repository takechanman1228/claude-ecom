"""Static checks on the skill folders: things that break a skill without failing any engine test."""

import os
import re

import pytest

from claude_ecom.query import METRICS

ROOT = os.path.join(os.path.dirname(__file__), "..")
SKILLS = ["ecom", "ecom-review"]
ALLOWED_FRONTMATTER = {"name", "description", "license", "compatibility", "allowed-tools"}


def _skill_md(skill):
    with open(os.path.join(ROOT, "skills", skill, "SKILL.md")) as f:
        text = f.read()
    _, frontmatter, body = text.split("---\n", 2)
    return frontmatter, body


def _markdown_files(skill):
    base = os.path.join(ROOT, "skills", skill)
    for folder, _, names in os.walk(base):
        for name in names:
            if name.endswith(".md"):
                yield os.path.join(folder, name)


@pytest.mark.parametrize("skill", SKILLS)
def test_frontmatter_has_only_standard_keys_and_matches_the_folder(skill):
    frontmatter, _ = _skill_md(skill)
    keys = set(re.findall(r"^([a-z-]+):", frontmatter, flags=re.M))
    assert keys <= ALLOWED_FRONTMATTER, keys - ALLOWED_FRONTMATTER
    assert {"name", "description"} <= keys
    assert re.search(rf"^name: {re.escape(skill)}$", frontmatter, flags=re.M)


@pytest.mark.parametrize("skill", SKILLS)
def test_body_has_no_dollar_digit(skill):
    # Claude Code substitutes a dollar sign followed by a digit as a positional argument.
    _, body = _skill_md(skill)
    assert not re.search(r"\$\d", body)


@pytest.mark.parametrize("skill", SKILLS)
def test_relative_links_resolve(skill):
    missing = []
    for path in _markdown_files(skill):
        with open(path) as f:
            text = f.read()
        for target in re.findall(r"\]\(([^)#\s]+)(?:#[^)]*)?\)", text):
            if "://" in target or target.startswith("mailto:"):
                continue
            if not os.path.exists(os.path.join(os.path.dirname(path), target)):
                missing.append(f"{os.path.relpath(path, ROOT)} -> {target}")
    assert not missing, missing


@pytest.mark.parametrize("skill", SKILLS)
def test_launcher_named_in_allowed_tools_exists(skill):
    frontmatter, _ = _skill_md(skill)
    assert "Bash(${CLAUDE_SKILL_DIR}/scripts/ecom *)" in frontmatter
    launcher = os.path.join(ROOT, "skills", skill, "scripts", "ecom")
    assert os.access(launcher, os.X_OK)


def test_cli_options_named_in_the_skills_exist():
    """An option a skill tells the agent to pass must be one the CLI accepts."""
    from claude_ecom.cli import cli

    known = {opt for command in cli.commands.values() for param in command.params for opt in param.opts}
    known |= {"--help", "--bootstrap-only", "--force-reinstall"}
    unknown = set()
    # SKILL.md only: reference files also quote other tools' options (the Shopify CLI, for one).
    for skill in SKILLS:
        _, body = _skill_md(skill)
        for option in re.findall(r"`[^`\n]*?(--[a-z][a-z-]+)", body):
            if option not in known:
                unknown.add(f"{skill}/SKILL.md: {option}")
    assert not unknown, sorted(unknown)


def test_metrics_named_in_the_ecom_skill_exist():
    _, body = _skill_md("ecom")
    for names in re.findall(r"--metrics ([a-z_,]+)", body):
        for name in names.split(","):
            assert name in METRICS or name == "all", name
