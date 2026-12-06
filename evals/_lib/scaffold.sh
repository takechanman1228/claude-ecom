# shellcheck shell=bash
# Shared scaffold helpers, sourced by each case's fixture.sh.
#
# `claude plugin eval --scaffold` runs fixture.sh in the run's empty workspace
# before Claude starts: as you, outside the agent sandbox, with network, and
# with HOME pointing at the run's temporary home. Inside the session, shell
# commands are sandboxed: no network, and your real home directory is
# unreadable. So anything the session needs has to be in place before it
# starts, and must not live under the real home.

_ECOM_EVAL_LIB="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
_ECOM_EVAL_ROOT="$(cd "${_ECOM_EVAL_LIB}/../.." && pwd)" # plugin root: evals/_lib/../..

# copy_fixture NAME...  — copy evals/fixtures/NAME into the workspace.
copy_fixture() {
    local f
    for f in "$@"; do
        cp "${_ECOM_EVAL_LIB}/../fixtures/${f}" "./${f}"
    done
}

# prepare_engine — build the plugin's Python backend in the run's temp home,
# so the session's first engine call is a plain run instead of an install the
# sandbox would block. Works for both launcher locations (0.2.0: bin/ecom;
# 0.3+: skills/ecom/scripts/ecom) by calling the launcher's own bootstrap.
prepare_engine() {
    local launcher="" real_home py venv base
    for launcher in "${_ECOM_EVAL_ROOT}/skills/ecom/scripts/ecom" "${_ECOM_EVAL_ROOT}/bin/ecom" ""; do
        [ -n "${launcher}" ] && [ -x "${launcher}" ] && break
    done
    if [ -z "${launcher}" ]; then
        echo "eval scaffold: no engine launcher under ${_ECOM_EVAL_ROOT}; skipping" >&2
        return 0
    fi

    real_home="$(eval echo "~$(id -un)")"
    py="$(command -v python3 || true)"
    case "$(cd "$(dirname "${py:-/nonexistent/x}")" 2>/dev/null && pwd -P)/" in
        "${real_home}"/* | /)
            echo "eval scaffold: python3 on PATH (${py:-none}) is missing or lives under ${real_home}," >&2
            echo "  which the session sandbox cannot read. Put an interpreter outside your home first" >&2
            echo "  on PATH when launching the eval (see evals/README.md, 'One-time setup')." >&2
            return 1
            ;;
    esac

    export XDG_DATA_HOME="${HOME}/.local/share" UV_PYTHON="${py}"
    "${launcher}" --bootstrap-only >&2

    venv="${XDG_DATA_HOME}/claude-ecom/venv"
    if [ ! -x "${venv}/bin/ecom" ]; then
        echo "eval scaffold: ${launcher} --bootstrap-only did not produce ${venv}/bin/ecom" >&2
        return 1
    fi
    base="$("${venv}/bin/python" -c 'import os, sys; print(os.path.realpath(sys.base_prefix))')"
    case "${base}/" in
        "${real_home}"/*)
            echo "eval scaffold: engine venv is built on ${base}, unreadable inside the sandbox" >&2
            return 1
            ;;
    esac
    "${venv}/bin/ecom" --version >&2
}
