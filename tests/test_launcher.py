"""Tests for the skill-local launcher (skills/ecom/scripts/ecom).

Static checks always run. The real bootstrap test installs the backend into
a temporary data directory (needs network or a warm package cache), so it
only runs when ``ECOM_TEST_LAUNCHER=1``.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
from pathlib import Path

import pytest

import claude_ecom

ROOT = Path(__file__).resolve().parent.parent
SCRIPTS = ROOT / "skills" / "ecom" / "scripts"
LAUNCHER = SCRIPTS / "ecom"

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
    """Every place that states the version must agree.

    The launcher installs ``claude-ecom==<VERSION>`` from PyPI when only the
    skill folders were copied (no repo around them), so a stale VERSION file
    silently installs the wrong backend.
    """
    plugin = json.loads((ROOT / ".claude-plugin" / "plugin.json").read_text())["version"]
    marketplace = json.loads((ROOT / ".claude-plugin" / "marketplace.json").read_text())
    versions = {
        "skills/ecom/scripts/VERSION": (SCRIPTS / "VERSION").read_text().strip(),
        ".claude-plugin/plugin.json": plugin,
        ".claude-plugin/marketplace.json": marketplace["plugins"][0]["version"],
        "pyproject.toml": _pyproject_version(),
        "claude_ecom.__version__": claude_ecom.__version__,
    }
    assert len(set(versions.values())) == 1, f"version mismatch: {versions}"


def test_no_session_start_hook_or_plugin_bin():
    """The backend is installed on first use, never at session start."""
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


def _run(args: list[str], home: Path, no_uv: bool) -> subprocess.CompletedProcess:
    env = dict(os.environ, CLAUDE_ECOM_HOME=str(home))
    env.pop("XDG_DATA_HOME", None)
    if no_uv:
        env["CLAUDE_ECOM_NO_UV"] = "1"
    return subprocess.run([str(LAUNCHER), *args], capture_output=True, text=True, env=env, timeout=600)


@needs_bootstrap
@pytest.mark.parametrize("installer", ["uv", "pip"])
def test_bootstrap_installs_once_and_keeps_stdout_clean(tmp_path, installer):
    if installer == "uv" and shutil.which("uv") is None:
        pytest.skip("uv is not installed")
    home = tmp_path / "ecom-home"
    no_uv = installer == "pip"

    # First run: installs from the local checkout, then runs the engine.
    first = _run(["--version"], home, no_uv)
    assert first.returncode == 0, first.stderr
    assert first.stdout.startswith("ecom, version"), first.stdout
    assert "claude-ecom:" not in first.stdout, "bootstrap output leaked into stdout"
    assert "ready" in first.stderr

    stamp = home / "venv" / ".claude-ecom-version"
    wanted = json.loads((ROOT / ".claude-plugin" / "plugin.json").read_text())["version"]
    assert stamp.read_text() == wanted
    stamp_mtime = stamp.stat().st_mtime_ns

    # Second run: already installed, so nothing is printed and nothing is rebuilt.
    second = _run(["--version"], home, no_uv)
    assert second.returncode == 0, second.stderr
    assert second.stdout == first.stdout
    assert second.stderr == "", f"warm run should be silent, got: {second.stderr}"
    assert stamp.stat().st_mtime_ns == stamp_mtime, "warm run reinstalled the backend"
    assert not (home / ".bootstrap.lock").exists()


@needs_bootstrap
def test_interrupted_install_is_not_treated_as_ready(tmp_path):
    home = tmp_path / "ecom-home"
    no_uv = shutil.which("uv") is None
    assert _run(["--bootstrap-only"], home, no_uv).returncode == 0

    # Simulate an install that died before the stamp was written.
    (home / "venv" / ".claude-ecom-version").unlink()
    again = _run(["--version"], home, no_uv)
    assert again.returncode == 0, again.stderr
    assert "installing backend" in again.stderr
    assert again.stdout.startswith("ecom, version")
