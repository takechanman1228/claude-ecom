"""Tests for the skill-local launcher (skills/ecom/scripts/ecom).

Static checks always run. The real bootstrap tests install the dependencies into
a temporary data directory (needs network or a warm package cache), so
they only run when ``ECOM_TEST_LAUNCHER=1``.
"""

from __future__ import annotations

import ast
import hashlib
import json
import os
import re
import shutil
import signal
import stat
import subprocess
from pathlib import Path

import pytest

import claude_ecom

ROOT = Path(__file__).resolve().parent.parent
SKILL = ROOT / "skills" / "ecom"
LAUNCHER = SKILL / "scripts" / "ecom"
REQUIREMENTS = Path("engine") / "requirements.txt"
STAMP = Path("venv") / ".claude-ecom-requirements"

pytestmark = pytest.mark.skipif(os.name == "nt", reason="the launcher is a bash script")


# ---------------------------------------------------------------------------
# Static checks
# ---------------------------------------------------------------------------


def test_launcher_is_executable():
    assert LAUNCHER.is_file()
    assert os.access(LAUNCHER, os.X_OK), "skills/ecom/scripts/ecom must keep its executable bit"


def test_launcher_bash_syntax():
    result = subprocess.run(["bash", "-n", str(LAUNCHER)], capture_output=True, text=True)
    assert result.returncode == 0, result.stderr


def _pyproject_version() -> str:
    text = (ROOT / "pyproject.toml").read_text()
    match = re.search(r'^version\s*=\s*"([^"]+)"', text, flags=re.MULTILINE)
    assert match, "no version in pyproject.toml"
    return match.group(1)


def test_versions_are_in_sync():
    """The package and both plugin manifests use the same release version."""
    plugin = json.loads((ROOT / ".claude-plugin" / "plugin.json").read_text())["version"]
    marketplace = json.loads((ROOT / ".claude-plugin" / "marketplace.json").read_text())
    versions = {
        ".claude-plugin/plugin.json": plugin,
        ".claude-plugin/marketplace.json": marketplace["plugins"][0]["version"],
        "pyproject.toml": _pyproject_version(),
        "claude_ecom.__version__": claude_ecom.__version__,
    }
    assert len(set(versions.values())) == 1, f"version mismatch: {versions}"


def test_launcher_requirements_match_package_dependencies():
    project = (ROOT / "pyproject.toml").read_text()
    dependencies = re.search(r"^dependencies\s*=\s*(\[[^\]]*\])", project, flags=re.MULTILINE)
    parquet = re.search(r"^parquet\s*=\s*(\[[^\]]*\])", project, flags=re.MULTILINE)
    assert dependencies and parquet
    expected = ast.literal_eval(dependencies[1]) + ast.literal_eval(parquet[1])
    requirements = (SKILL / REQUIREMENTS).read_text().splitlines()
    actual = [line.strip() for line in requirements if line.strip() and not line.lstrip().startswith("#")]
    assert sorted(actual) == sorted(expected)


def test_no_session_start_hook_or_plugin_bin():
    """The dependencies are installed on first use."""
    assert not (ROOT / "hooks").exists(), "hooks/ was removed in 0.3.0; bootstrap is lazy"
    assert not (ROOT / "bin").exists(), "the launcher lives in skills/ecom/scripts/, not bin/"


@pytest.mark.parametrize("skill", ["ecom", "ecom-review"])
def test_agents_skills_links_resolve(skill):
    """.agents/skills/<name> lets Codex discover the skills inside this repo."""
    link = ROOT / ".agents" / "skills" / skill
    assert (link / "SKILL.md").is_file()
    assert link.resolve() == (ROOT / "skills" / skill).resolve()


# ---------------------------------------------------------------------------
# Real bootstrap (opt-in)
# ---------------------------------------------------------------------------

needs_bootstrap = pytest.mark.skipif(
    os.environ.get("ECOM_TEST_LAUNCHER") != "1",
    reason="set ECOM_TEST_LAUNCHER=1 to run the real bootstrap test",
)


def _run(
    launcher: Path, args: list[str], home: Path, installer: str, **env_overrides: str
) -> subprocess.CompletedProcess:
    env = dict(os.environ, CLAUDE_ECOM_HOME=str(home), **env_overrides)
    env["CLAUDE_ECOM_NO_UV"] = "1" if installer == "pip" else "0"
    return subprocess.run([str(launcher), *args], cwd=home.parent, capture_output=True, text=True, env=env, timeout=600)


@needs_bootstrap
@pytest.mark.parametrize("installer", ["uv", "pip"])
def test_copied_skills_bootstrap_and_run_queries(tmp_path, installer):
    if installer == "uv" and shutil.which("uv") is None:
        pytest.skip("uv is not installed")
    home = tmp_path / "ecom-home"
    skill = tmp_path / "ecom"
    review_skill = tmp_path / "ecom-review"
    for destination in (skill, review_skill):
        shutil.copytree(
            ROOT / "skills" / destination.name,
            destination,
            ignore=shutil.ignore_patterns("__pycache__", "*.egg-info"),
        )
    launcher = skill / "scripts" / "ecom"
    review_launcher = review_skill / "scripts" / "ecom"
    requirements = skill / REQUIREMENTS
    stamp = home / STAMP
    fixture = "orders_90d.csv"
    shutil.copyfile(ROOT / "evals" / "fixtures" / fixture, tmp_path / fixture)
    args = ["query", fixture, "--period", "2026-11"]

    # First use must work with only the two skill folders, even read-only.
    paths = [skill, review_skill, *skill.rglob("*"), *review_skill.rglob("*")]
    modes = {path: stat.S_IMODE(path.stat().st_mode) for path in paths}
    try:
        for path, mode in modes.items():
            path.chmod(mode & ~0o222)

        first = _run(review_launcher, args, home, installer)
        assert first.returncode == 0, first.stderr
        assert json.loads(first.stdout)["metrics"]["orders"] == 355
        assert f"installing dependencies with {installer}" in first.stderr
        assert "dependencies ready" in first.stderr
        assert stamp.read_text() == hashlib.sha256(requirements.read_bytes()).hexdigest()
        assert (home / "install.log").stat().st_size > 0
        assert not (home / "venv" / "bin" / "ecom").exists()
        assert not list((home / "venv").rglob("claude_ecom-*.dist-info"))
        stamp_mtime = stamp.stat().st_mtime_ns

        second = _run(launcher, args, home, installer)
        assert second.returncode == 0, second.stderr
        assert second.stdout == first.stdout
        assert second.stderr == ""
        assert stamp.stat().st_mtime_ns == stamp_mtime
        assert not (home / ".bootstrap.lock").exists()
        assert {*skill.rglob("*"), *review_skill.rglob("*"), skill, review_skill} == modes.keys()
    finally:
        for path, mode in modes.items():
            path.chmod(mode)

    # Python changes are visible without installing anything.
    init = skill / "engine" / "claude_ecom" / "__init__.py"
    init.write_text(init.read_text().replace(claude_ecom.__version__, "0.0.1"))
    updated = _run(launcher, ["--version"], home, installer)
    assert updated.returncode == 0, updated.stderr
    assert updated.stdout.strip() == "ecom, version 0.0.1"
    assert updated.stderr == ""
    assert stamp.stat().st_mtime_ns == stamp_mtime

    assert {*skill.rglob("*"), *review_skill.rglob("*"), skill, review_skill} == modes.keys()

    # The requirements hash changes even for edits that resolve to the same libraries.
    unrelated = home / "src"
    unrelated.mkdir()
    requirements.write_text(requirements.read_text() + "\n# Updated requirements\n")
    rebuilt = _run(launcher, ["--bootstrap-only"], home, installer)
    assert rebuilt.returncode == 0, rebuilt.stderr
    assert rebuilt.stdout == ""
    assert f"installing dependencies with {installer}" in rebuilt.stderr
    assert stamp.read_text() == hashlib.sha256(requirements.read_bytes()).hexdigest()
    assert unrelated.is_dir()


@needs_bootstrap
def test_interrupted_install_is_not_treated_as_ready(tmp_path):
    uv = shutil.which("uv")
    if uv is None:
        pytest.skip("uv is not installed")
    home = tmp_path / "ecom-home"
    shim_dir = tmp_path / "shim"
    shim_dir.mkdir()
    shim = shim_dir / "uv"
    shim.write_text(
        "#!/usr/bin/env bash\n"
        'if [ "$1" = pip ]; then\n'
        '    kill -KILL "$PPID"\n'
        "    exit 1\n"
        "fi\n"
        'exec "$ECOM_TEST_REAL_UV" "$@"\n'
    )
    shim.chmod(0o755)
    assert _run(LAUNCHER, ["--bootstrap-only"], home, "uv").returncode == 0
    interrupted = _run(
        LAUNCHER,
        ["--force-reinstall"],
        home,
        "uv",
        PATH=f"{shim_dir}{os.pathsep}{os.environ['PATH']}",
        ECOM_TEST_REAL_UV=uv,
    )
    assert interrupted.returncode == -signal.SIGKILL, interrupted.stderr
    assert (home / "venv" / "bin" / "python").exists()
    assert not (home / STAMP).exists()

    recovered = _run(LAUNCHER, ["--version"], home, "uv")
    assert recovered.returncode == 0, recovered.stderr
    assert "installing dependencies with uv" in recovered.stderr
    assert recovered.stdout.strip() == f"ecom, version {claude_ecom.__version__}"
    assert (home / STAMP).is_file()
    assert not (home / ".bootstrap.lock").exists()
