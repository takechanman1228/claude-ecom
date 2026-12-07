"""Read-only Shopify CLI calls and their public error messages."""

from __future__ import annotations

import json
import os
import re
import subprocess
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from urllib.parse import parse_qsl, urlsplit

from claude_ecom.shopify import API_VERSION

QUERIES = Path(__file__).with_name("shopify_queries")
SCOPES = ("read_orders", "read_all_orders", "read_customers", "read_reports")
MIN_NODE = (22, 12, 0)
MIN_CLI = (4, 9, 4)
INSTALL_CLI = "Install Shopify CLI with npm install -g @shopify/cli@latest."


class ShopifyError(ValueError):
    def __init__(self, code: str, message: str, **details):
        super().__init__(message)
        self.error = {"type": code, "message": message, **details}

    def payload(self):
        return {"status": "error", "error": self.error}


def _run(args, timeout, on_event=None):
    env = {key: value for key, value in os.environ.items() if not key.startswith("SHOPIFY_FLAG_")}
    env["SHOPIFY_CLI_NO_ANALYTICS"] = "1"
    options = dict(stdin=subprocess.DEVNULL, encoding="utf-8", errors="replace", env=env)
    try:
        if on_event is None:
            return subprocess.run(args, capture_output=True, timeout=timeout, check=False, **options)
        # Auth may emit a manual URL before it waits for the browser callback.
        with subprocess.Popen(args, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, **options) as process:

            def collect():
                lines = []
                for line in process.stdout:
                    lines.append(line)
                    try:
                        record = json.loads(line)
                    except ValueError:
                        continue
                    if isinstance(record, dict) and record.get("type") == "diagnostic":
                        on_event(record)
                return "".join(lines)

            with ThreadPoolExecutor(max_workers=1) as reader:
                output = reader.submit(collect)
                try:
                    process.wait(timeout=timeout)
                finally:
                    if process.poll() is None:
                        process.kill()
                return subprocess.CompletedProcess(args, process.returncode, output.result(), "")
    except FileNotFoundError:
        if args[0] == "node":
            raise ShopifyError("missing_node", "Install Node 22.12 or later and put it on PATH.") from None
        raise ShopifyError("missing_cli", INSTALL_CLI) from None
    except OSError:
        raise ShopifyError("cli_failed", "Check that Node and Shopify CLI can run from your terminal.") from None


def _version(binary, option, minimum, code, message):
    try:
        result = _run([binary, option], timeout=15)
    except subprocess.TimeoutExpired:
        raise ShopifyError("cli_failed", f"Check that {binary} starts from your terminal.") from None
    match = re.fullmatch(r"v?(\d+)\.(\d+)\.(\d+)(?:\+[\w.-]+)?", result.stdout.strip())
    if result.returncode or match is None or tuple(map(int, match.groups())) < minimum:
        raise ShopifyError(code, message)


def check_versions():
    _version("node", "--version", MIN_NODE, "node_too_old", "Install Node 22.12 or later and put it on PATH.")
    _version("shopify", "version", MIN_CLI, "cli_too_old", "Upgrade to Shopify CLI 4.9.4 or later.")


def _failure(diagnostic: str, default: str):
    # CLI diagnostics can contain user data, signed URLs or tokens. Only emit known scopes and fixed text.
    diagnostic = re.sub(r"\b(?:[a-z0-9-]+\.myshopify\.com|gid://[^\s\"'<>]+)", " ", diagnostic.lower())
    if "authentication can't continue without a browser" in diagnostic:
        return ShopifyError(
            "browser_unavailable", "Run connect in a terminal that can open the store's browser session."
        )
    if "timed out waiting for oauth callback" in diagnostic:
        return ShopifyError(
            "auth_timeout", "Run connect again and approve access in a browser profile signed in to this store."
        )
    refused = re.findall(r"missing scopes?:\s*((?:[a-z][a-z_]+)(?:\s*,\s*[a-z][a-z_]+)*)", diagnostic)
    named = set(re.findall(r"(?:read|write)_[a-z_]+", " ".join(refused)))
    named.update(re.findall(r"missing_shopify_permission\s*:\s*((?:read|write)_[a-z_]+)", diagnostic))
    if named or "fewer scopes" in diagnostic or "required access scope" in diagnostic:
        scopes = sorted(named.intersection(SCOPES))
        label = f" for {', '.join(scopes)}" if scopes else ""
        return ShopifyError(
            "missing_scope",
            f"Run connect with an account that can grant the required Shopify access{label}.",
            scopes=scopes,
            **({"history_only": True} if named == {"read_all_orders"} else {}),
        )
    if "protected customer data" in diagnostic:
        return ShopifyError(
            "customer_data_unavailable", "Ask the store owner to grant access to Shopify customer data and retry."
        )
    if any(
        x in diagnostic
        for x in (
            "not authenticated",
            "no stored app authentication",
            "no longer valid",
            "to authenticate",
            "to re-authenticate",
            "no active session",
            "no session",
            "unauthorized",
        )
    ):
        return ShopifyError("not_authenticated", "Run ecom shopify connect for this store and approve access.")
    if any(x in diagnostic for x in ("enotfound", "eai_again", "econn", "etimedout", "fetch failed", "network error")):
        return ShopifyError("offline", "Check your connection and retry, or use the existing cache with its sync date.")
    if any(x in diagnostic for x in ("access_denied", "access denied", "forbidden")) or re.search(
        r"(?<![\w/.-])403(?![\w/-]|\.\w)", diagnostic
    ):
        return ShopifyError(
            "access_denied", "Ask the store owner for permission to read orders and reports, or connect as the owner."
        )
    if default == "bulk_failed":
        return ShopifyError(default, "Shopify could not start or fetch the export; retry sync to continue.")
    return ShopifyError(default, "Check your Shopify CLI and store access, then retry.")


def _result(stdout: str):
    """Return the command's result object from its ``--json`` output.

    The CLI prints one-line JSON events first and then the result, which is
    pretty-printed over several lines. A line of that block can be valid JSON
    by itself (a string or number in a list), so the block is parsed whole.
    """
    lines = stdout.splitlines()
    decoder = json.JSONDecoder()
    for index, line in enumerate(lines):
        if not line.startswith("{"):
            continue
        try:
            payload, _ = decoder.raw_decode("\n".join(lines[index:]))
        except ValueError:
            continue
        if isinstance(payload, dict) and payload.get("type") not in {"progress", "diagnostic"}:
            return payload
    return None


def call(*args, on_event=None, timeout=30, default="cli_failed"):
    argv = ["shopify", "store", *args, "--json"]
    if on_event is None:
        argv.append("--no-input")
    result = _run(argv, timeout, on_event)
    payload = _result(result.stdout)
    if result.returncode or (payload and (payload.get("error") or payload.get("errors"))):
        raise _failure(result.stdout + "\n" + result.stderr, default)
    if payload is None:
        raise ShopifyError("invalid_response", "Shopify CLI returned no result; upgrade Shopify CLI and retry.")
    return payload


def authorize(store, scopes, notify):
    pattern = rf"https://{re.escape(store)}/admin/oauth/authorize\?[A-Za-z0-9%+_.~=&-]+"
    auth_keys = {
        "client_id",
        "scope",
        "redirect_uri",
        "state",
        "response_type",
        "code_challenge",
        "code_challenge_method",
    }

    def show_url(event):
        match = re.search(pattern, event.get("message", "")) if event.get("level") == "info" else None
        if match:
            url = match.group()
            params = dict(parse_qsl(urlsplit(url).query))
            if params.keys() == auth_keys and params["response_type"] == "code":
                notify(f"Open this Shopify authorization URL in a browser profile signed in to the store. {url}")

    try:
        call("auth", "--store", store, "--scopes", ",".join(scopes), on_event=show_url, timeout=320)
    except subprocess.TimeoutExpired:
        raise ShopifyError(
            "auth_timeout", "Run connect again and approve access in a browser profile signed in to this store."
        ) from None


def execute(store, *, query_file=None, query=None, timeout=30):
    args = ("--query-file", str(query_file)) if query_file else ("--query", query)
    payload = call("execute", "--store", store, "--version", API_VERSION, *args, timeout=timeout)
    return payload.get("data", payload)
