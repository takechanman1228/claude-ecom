"""Exercise the connected commands with a fake CLI and synthetic HTTP downloads."""

import json
import sys
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from threading import Thread
from time import sleep

import pytest
from click.testing import CliRunner
from shopify_fixtures import agreement_obj, build_delta, build_main, item, order_obj, sale_obj, write

from claude_ecom import cli as ecom_cli
from claude_ecom import shopify_sync

STORE = "example-store.myshopify.com"
GID = "gid://shopify/BulkOperation/1"
SCOPES = ["read_orders", "read_all_orders", "read_customers", "read_reports"]

FAKE_SHOPIFY = """
import json
import os
import sys
from pathlib import Path

assert os.environ["SHOPIFY_CLI_NO_ANALYTICS"] == "1"
assert "SHOPIFY_FLAG_VERBOSE" not in os.environ and "SHOPIFY_FLAG_ALLOW_MUTATIONS" not in os.environ
assert not any(flag in sys.argv for flag in ("--watch", "--verbose", "--allow-mutations"))
args = sys.argv[1:]
if args == ["version"]:
    print("4.9.4")
    sys.exit(0)
assert args.pop(0) == "store"
command = " ".join(arg for arg in args[:args.index(next(a for a in args if a.startswith("--")))])
if command != "auth":
    assert "--no-input" in args
assert "--json" in args
if command in ("execute", "bulk execute"):
    assert args[args.index("--version") + 1] == "2026-10"
query = None
if "--query-file" in args:
    query = Path(args[args.index("--query-file") + 1]).read_text()
elif "--query" in args:
    query = args[args.index("--query") + 1]
with open(os.environ["FAKE_LOG"], "a") as f:
    print(json.dumps({"command": command, "args": args, "query": query}), file=f)
script = Path(os.environ["FAKE_SCRIPT"])
responses = json.loads(script.read_text())
reply = responses[command].pop(0)
if delay := reply.pop("__delay", None):
    import time
    time.sleep(delay)
script.write_text(json.dumps(responses))
print(json.dumps({"type": "progress", "status": "started", "operation": command}))
for event in reply.pop("__events", []):
    print(json.dumps(event), flush=True)
# The real CLI pretty-prints its result over several lines after the one-line events.
print(json.dumps(reply, indent=2))
if "error" in reply:
    print("A diagnostic for the fake CLI", file=sys.stderr)
    sys.exit(1)
"""


def invoke(*args, code=0):
    result = CliRunner().invoke(ecom_cli.cli, [str(x) for x in args])
    assert result.exit_code == code, (result.output, result.exception)
    return json.loads(result.stdout), result


@pytest.fixture
def fake_cli(tmp_path, monkeypatch):
    class Clock(datetime):
        iso_now = "2026-12-06T05:00:00+00:00"

        @classmethod
        def now(cls, tz=None):
            return datetime.fromisoformat(cls.iso_now).astimezone(tz)

    monkeypatch.setattr(shopify_sync, "datetime", Clock)
    monkeypatch.setattr(ecom_cli, "datetime", Clock)
    monkeypatch.setenv("CLAUDE_ECOM_HOME", str(tmp_path / "data"))
    monkeypatch.setenv("FAKE_SCRIPT", str(tmp_path / "script.json"))
    monkeypatch.setenv("FAKE_LOG", str(tmp_path / "invocations.jsonl"))
    monkeypatch.setenv("PATH", str(tmp_path))
    monkeypatch.setenv("NO_PROXY", "127.0.0.1")
    monkeypatch.setenv("SHOPIFY_FLAG_VERBOSE", "true")
    monkeypatch.setenv("SHOPIFY_FLAG_ALLOW_MUTATIONS", "true")
    for name, script in (
        ("shopify", FAKE_SHOPIFY),
        ("node", "print('v22.12.0')\n"),
    ):
        binary = tmp_path / name
        binary.write_text(f"#!{sys.executable}\n" + script)
        binary.chmod(0o700)

    def configure(**responses):
        (tmp_path / "script.json").write_text(json.dumps(responses))

    return configure


@pytest.fixture
def downloads(tmp_path):
    pytest.importorskip("pyarrow")
    body = {}
    requests = []

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            content, extra, slow, ranges = body[self.path]
            request_range = self.headers.get("Range")
            requests.append(request_range)
            offset = int(request_range.removeprefix("bytes=").removesuffix("-")) if request_range and ranges else 0
            if offset >= len(content) and offset:
                self.send_response(416)
                self.send_header("Content-Range", f"bytes */{len(content)}")
                self.end_headers()
                return
            self.send_response(206 if offset else 200)
            if offset:
                self.send_header("Content-Range", f"bytes {offset}-{len(content) - 1}/{len(content)}")
            self.send_header("Content-Length", str(len(content) - offset + extra))
            self.end_headers()
            try:
                if not slow:
                    self.wfile.write(content[offset:])
                    return
                for index in range(offset, len(content), 512):
                    self.wfile.write(content[index : index + 512])
                    sleep(0.08)
            except (BrokenPipeError, ConnectionResetError):
                pass

        def log_message(self, *_):
            pass

    with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
        thread = Thread(target=server.serve_forever, daemon=True)
        thread.start()

        def download(lines, *, truncated=False, slow=False, ranges=True):
            path = f"/export/{len(body)}?signed=example-secret"
            file = tmp_path / "fixture.jsonl"
            count = write(lines, file)
            body[path] = (file.read_bytes(), 100 if truncated else 0, slow, ranges)
            return f"http://127.0.0.1:{server.server_port}{path}", count

        download.requests = requests
        try:
            yield download
        finally:
            server.shutdown()
            thread.join()


def context(*, scopes=SCOPES, count=12, tz="Asia/Tokyo"):
    return {
        "data": {
            "shop": {"name": "Example Store", "myshopifyDomain": STORE, "ianaTimezone": tz, "currencyCode": "JPY"},
            "currentAppInstallation": {"accessScopes": [{"handle": scope} for scope in scopes]},
            "ordersCount": {"count": count, "precision": "EXACT"},
        }
    }


def operation(*, gid=GID, state="COMPLETED", count=0, url=None, created="2026-12-06T00:00:00Z"):
    return {
        "storeDomain": STORE,
        "operation": {
            "gid": gid,
            "status": state,
            "objectCount": str(count),
            "createdAt": created,
            "completedAt": None,
            "errorCode": "INTERNAL_SERVER_ERROR" if state == "FAILED" else None,
            "url": url,
            "partialDataUrl": None,
        },
    }


def invocations(tmp_path):
    return [json.loads(line) for line in (tmp_path / "invocations.jsonl").read_text().splitlines()]


def test_connect_and_status(fake_cli):
    fake_cli(
        auth=[{"store": STORE, "scopes": SCOPES}],
        execute=[context()],
        **{
            "auth list": [
                {
                    "sessions": [
                        {
                            "subdomain": "example-store",
                            "connected": "yes",
                            "scopes": SCOPES,
                            "expiresAt": "2026-12-07T00:00:00Z",
                            "associatedUser": {"id": 123},
                        }
                    ]
                }
            ]
        },
    )
    payload, result = invoke("shopify", "connect", "--store", "example-store")
    assert "browser" in result.stderr
    assert payload == {
        "status": "connected",
        "store": STORE,
        "name": "Example Store",
        "timezone": "Asia/Tokyo",
        "currency": "JPY",
        "scopes": sorted(SCOPES),
        "orders": 12,
        "history_limited": False,
    }
    payload, result = invoke("shopify", "status", "--json")
    (store,) = payload["stores"]
    assert store["store"] == STORE and store["synced_at"] is None
    assert store["auth"]["expiresAt"] == "2026-12-07T00:00:00Z"
    assert "associatedUser" not in result.stdout


def test_connect_shows_cli_manual_authorization_url(fake_cli):
    auth_url = (
        "https://example-store.myshopify.com/admin/oauth/authorize?"
        "client_id=example-client&scope=read_orders&redirect_uri=http%3A%2F%2F127.0.0.1%2Fauth%2Fcallback"
        "&state=example-state&response_type=code&code_challenge=example-challenge&code_challenge_method=S256"
    )
    events = [
        {"type": "diagnostic", "level": "info", "message": auth_url},
        {"type": "diagnostic", "level": "debug", "message": "access_token=example-secret"},
    ]
    fake_cli(auth=[{"store": STORE, "scopes": SCOPES, "__events": events}], execute=[context()])
    _, result = invoke("shopify", "connect", "--store", STORE)
    assert auth_url in result.stderr
    assert auth_url not in result.stdout and "example-secret" not in result.output


@pytest.mark.parametrize("only_history", [True, False])
def test_connect_scope_refusal(fake_cli, tmp_path, only_history):
    message = "Missing scopes: read_all_orders." if only_history else "Missing scopes: read_all_orders, read_reports."
    reduced = [scope for scope in SCOPES if scope != "read_all_orders"]
    fake_cli(
        auth=[
            {"error": {"message": "Shopify granted fewer scopes than were requested.", "tryMessage": message}},
            {"store": STORE, "scopes": reduced},
        ],
        execute=[context(scopes=reduced)],
    )
    payload, _ = invoke("shopify", "connect", "--store", STORE, code=0 if only_history else 2)
    calls = invocations(tmp_path)
    if only_history:
        assert payload["history_limited"] is True
        assert calls[1]["command"] == "auth"
        assert ",".join(reduced) in calls[1]["args"]
    else:
        assert payload["error"]["type"] == "missing_scope"
        assert len(calls) == 1


@pytest.mark.parametrize(
    "diagnostic, error",
    [
        ("Timed out waiting for OAuth callback.", "auth_timeout"),
        ("No stored app authentication found for store.", "not_authenticated"),
        ("Access denied for orders field.", "access_denied"),
        ("getaddrinfo ENOTFOUND", "offline"),
        ("getaddrinfo ENOTFOUND studio-403.myshopify.com", "offline"),
        ("Could not start gid://shopify/BulkOperation/40342", "cli_failed"),
        ("Lookup failed for forbidden.myshopify.com", "cli_failed"),
        ("Request failed with HTTP status: 403.", "access_denied"),
    ],
)
def test_cli_errors(fake_cli, diagnostic, error):
    fake_cli(auth=[{"error": {"message": diagnostic}}])
    payload, result = invoke("shopify", "connect", "--store", STORE, code=2)
    assert payload["error"]["type"] == error
    assert diagnostic not in result.output
    if error == "auth_timeout":
        assert "profile signed in" in payload["error"]["message"]


def test_missing_cli(fake_cli, tmp_path):
    (tmp_path / "shopify").unlink()
    payload, _ = invoke("shopify", "connect", "--store", STORE, code=2)
    assert payload["error"]["type"] == "missing_cli"


def test_node_too_old(fake_cli, tmp_path):
    (tmp_path / "node").write_text(f"#!{sys.executable}\nprint('v22.11.0')\n")
    payload, _ = invoke("shopify", "connect", "--store", STORE, code=2)
    assert payload["error"]["type"] == "node_too_old"


def run_sync(*args, code=0):
    return invoke("shopify", "sync", "--store", STORE, "--json", *args, code=code)


def initial(sync_script, downloads, *, timestamp="2026-12-06T00:00:00Z", scopes=SCOPES):
    url, count = downloads(build_main()[0])
    sync_script(
        execute=[context(scopes=scopes)],
        **{
            "bulk execute": [operation(state="CREATED")],
            "bulk status": [operation(url=url, count=count, created=timestamp)],
        },
    )
    return run_sync()[0]


def test_wait_resumes_same_operation(fake_cli, downloads, tmp_path):
    url, count = downloads(build_main()[0])
    fake_cli(
        execute=[context()],
        **{
            "bulk execute": [operation(state="CREATED")],
            "bulk status": [operation(state="RUNNING", count=7), operation(url=url, count=count)],
        },
    )
    pending, _ = run_sync("--wait", "1s")
    assert pending["status"] == "running" and pending["objects"] == 7
    assert pending["synced_at"] is None
    final, result = run_sync("--full")
    assert final["status"] == "synced" and final["objects"] == count
    assert "example-secret" not in result.output
    calls = invocations(tmp_path)
    assert [entry["command"] for entry in calls] == ["execute", "bulk execute", "bulk status", "bulk status"]
    assert all(GID in entry["args"] for entry in calls[-2:])
    path = Path(final["orders_path"])
    assert path.stat().st_mode & 0o777 == 0o600
    assert (path.parent / "manifest.json").stat().st_mode & 0o777 == 0o600
    assert path.parent.stat().st_mode & 0o777 == 0o700
    assert set(p.name for p in path.parent.iterdir()) == {"orders.parquet", "manifest.json"}
    assert "example-secret" not in (path.parent / "manifest.json").read_text()
    assert run_sync()[0]["status"] == "fresh"
    assert len(invocations(tmp_path)) == len(calls)


def test_incremental_and_store_inputs(fake_cli, downloads, tmp_path):
    initial(fake_cli, downloads, timestamp="2026-12-04T00:00:00Z")
    url, count = downloads(build_delta()[0])
    gid = "gid://shopify/BulkOperation/2"
    fake_cli(
        execute=[context()],
        **{
            "bulk execute": [operation(gid=gid, state="CREATED")],
            "bulk status": [operation(gid=gid, url=url, count=count)],
        },
    )
    payload, _ = run_sync()
    assert payload["mode"] == "incremental"
    bulk = invocations(tmp_path)[-2]
    assert "updated_at:>='2026-12-03T23:55:00Z'" in bulk["query"]
    metrics, _ = invoke("query", "--store", STORE, "--period", "2026-12")
    assert metrics["metrics"]["revenue"] == 7400 and metrics["metrics"]["orders"] == 3
    assert metrics["data"]["synced_through"] == payload["synced_at"]
    result = CliRunner().invoke(ecom_cli.cli, ["review", "--store", STORE, "--output", str(tmp_path)])
    assert result.exit_code == 0, result.output
    assert json.loads((tmp_path / "review.json").read_text())["metadata"]["source_format"] == "shopify_api"


@pytest.mark.parametrize("failure", ["failed", "truncated", "count"])
def test_failed_sync_preserves_cache(fake_cli, downloads, failure):
    path = Path(initial(fake_cli, downloads)["orders_path"])
    previous = path.read_bytes()
    url, count = downloads(build_delta()[0], truncated=failure == "truncated")
    gid = "gid://shopify/BulkOperation/2"
    fake_cli(
        execute=[context()],
        **{
            "bulk execute": [operation(gid=gid, state="CREATED")],
            "bulk status": [
                operation(
                    gid=gid,
                    url=url,
                    count=count + (failure == "count"),
                    state="FAILED" if failure == "failed" else "COMPLETED",
                )
            ],
        },
    )
    payload, result = run_sync("--full", code=2)
    assert payload["error"]["type"] == ("bulk_failed" if failure == "failed" else "download_incomplete")
    assert "example-secret" not in result.output
    assert path.read_bytes() == previous
    assert not (path.parent / "download").exists()
    state = json.loads((path.parent / "manifest.json").read_text())
    assert ("pending" in state) == (failure == "truncated")


@pytest.mark.parametrize("report_net, difference", [("22500", 0), ("22501", -1), (None, None)])
def test_check(fake_cli, downloads, tmp_path, report_net, difference):
    initial(fake_cli, downloads)
    report = {"tableData": {"rows": [{"net_sales": report_net, "orders": "6"}]}, "parseErrors": []}
    fake_cli(execute=[{"data": {"shop": {"currencyCode": "JPY"}, "shopifyqlQuery": report}}])
    payload, _ = invoke("shopify", "check", "--store", STORE)
    assert payload["month"] == "2026-11"
    assert payload["cache"] == {"net_sales": 22500, "orders": 6}
    assert payload["status"] == {0: "match", -1: "mismatch", None: "unavailable"}[difference]
    assert payload["difference"]["net_sales"] == difference and payload["difference"]["orders"] == 0
    assert "SINCE 2026-11-01 UNTIL 2026-11-30" in invocations(tmp_path)[-1]["query"]


def test_limited_history_and_forget(fake_cli, downloads):
    scopes = [scope for scope in SCOPES if scope != "read_all_orders"]
    first = initial(fake_cli, downloads, scopes=scopes)
    assert first["history_floor"].startswith("2026-10-07")
    assert any(w["type"] == "history_limited" for w in first["warnings"])
    fake_cli(**{"auth list": [{"sessions": []}]})
    snapshot, _ = invoke("shopify", "status")
    assert snapshot["stores"][0]["history_floor"] == first["history_floor"]
    payload, _ = invoke("shopify", "forget", "--store", STORE)
    assert payload["removed"] is True
    assert not Path(first["orders_path"]).parent.exists()
    payload, _ = invoke("query", "--store", STORE, code=2)
    assert payload["error"]["type"] == "no_cache"


def test_count_drop_triggers_full_sync_with_empty_export(fake_cli, downloads, tmp_path):
    initial(fake_cli, downloads, timestamp="2026-12-04T00:00:00Z")
    gid = "gid://shopify/BulkOperation/2"
    fake_cli(
        execute=[context(count=0)],
        **{"bulk execute": [operation(gid=gid, state="CREATED")], "bulk status": [operation(gid=gid)]},
    )
    result, _ = run_sync()
    assert result["mode"] == "full" and result["objects"] == result["rows"] == 0
    assert "sortKey: PROCESSED_AT" in invocations(tmp_path)[-2]["query"]


def test_cache_lock_and_recovery_after_atomic_replace(fake_cli, downloads):
    result = initial(fake_cli, downloads)
    manifest = Path(result["orders_path"]).with_name("manifest.json")
    state = json.loads(manifest.read_text())
    state["pending"] = {"id": GID}
    manifest.write_text(json.dumps(state))
    with shopify_sync._locked(STORE):
        blocked, _ = invoke("shopify", "forget", "--store", STORE, code=2)
        assert blocked["error"]["type"] == "cache_busy"
    assert run_sync()[0]["status"] == "fresh"
    assert "pending" not in json.loads(manifest.read_text())


def purchase(number, timestamp, *, line_type="PRODUCT"):
    order = order_obj(number, timestamp, 1)
    agreement = agreement_obj(order["id"], "ORDER", timestamp)
    sale = sale_obj(agreement["id"], line_type, "ORDER", 1, 1100, 100, item=item("EX-01", "Example"))
    return [order, agreement, sale]


def test_download_resumes_across_wait_deadlines(fake_cli, downloads, tmp_path):
    lines = build_main()[0] + purchase(3001, "2026-12-05T01:00:00Z")
    url, count = downloads(lines, slow=True)
    fake_cli(
        execute=[context()],
        **{"bulk execute": [operation(state="CREATED")], "bulk status": [operation(url=url, count=count)] * 6},
    )
    first, result = run_sync("--wait", "1s")
    assert first["status"] == "running"
    folder = tmp_path / "data" / "shopify" / STORE
    assert (folder / "download" / "orders.jsonl").stat().st_size > 0
    assert "example-secret" not in result.output + (folder / "manifest.json").read_text()
    for _ in range(5):
        result, _ = run_sync("--wait", "1s")
        if result["status"] == "synced":
            break
    assert result["status"] == "synced" and result["objects"] == count
    assert downloads.requests[0] is None
    assert all(header.startswith("bytes=") for header in downloads.requests[1:])
    assert not (folder / "download").exists()


def test_submission_uses_wait_budget(fake_cli, tmp_path):
    pytest.importorskip("pyarrow")
    fake_cli(
        execute=[dict(context(), __delay=0.6)],
        **{
            "bulk execute": [dict(operation(state="CREATED"), __delay=0.6)],
            "bulk status": [operation()],
        },
    )
    result, _ = run_sync("--wait", "1s", code=2)
    assert result["error"]["type"] == "offline"
    assert [entry["command"] for entry in invocations(tmp_path)] == ["execute", "bulk execute"]


def test_store_analyses_end_before_sync_day(fake_cli, downloads, tmp_path, monkeypatch):
    lines = build_main()[0] + purchase(3001, "2026-12-05T23:00:00Z")
    url, count = downloads(lines)
    fake_cli(
        execute=[context()],
        **{
            "bulk execute": [operation(state="CREATED")],
            "bulk status": [operation(url=url, count=count, created="2026-12-06T03:00:00Z")],
        },
    )
    run_sync()
    monkeypatch.setattr(shopify_sync.datetime, "iso_now", "2026-12-08T05:00:00+00:00")
    metrics, _ = invoke("query", "--store", STORE, "--period", "7d")
    assert metrics["range"]["end"] == "2026-12-05"
    assert metrics["range"]["complete"] is True
    assert metrics["comparison"]["available"] is True
    assert metrics["metrics"]["orders"] == 2
    assert any("2026-12-05" in warning["message"] for warning in metrics["warnings"])

    result = CliRunner().invoke(ecom_cli.cli, ["review", "--store", STORE, "--output", str(tmp_path)])
    assert result.exit_code == 0, result.output
    review = json.loads((tmp_path / "review.json").read_text())
    assert review["metadata"]["data_end"] == "2026-12-05"
    assert review["metadata"]["total_orders"] == 10
    assert "2026-12-05" in result.stderr


def test_limited_history_refreshes_after_59_days(fake_cli, downloads, tmp_path, monkeypatch):
    scopes = [scope for scope in SCOPES if scope != "read_all_orders"]
    url, count = downloads(purchase(3001, "2026-09-15T03:00:00Z"))
    monkeypatch.setattr(shopify_sync.datetime, "iso_now", "2026-10-08T05:00:00+00:00")
    fake_cli(
        execute=[context(scopes=scopes, count=1)],
        **{
            "bulk execute": [operation(state="CREATED")],
            "bulk status": [operation(url=url, count=count, created="2026-10-08T05:00:00Z")],
        },
    )
    first, _ = run_sync()
    monkeypatch.setattr(shopify_sync.datetime, "iso_now", "2026-12-06T05:00:00+00:00")
    url, count = downloads(purchase(3002, "2026-12-05T03:00:00Z"))
    gid = "gid://shopify/BulkOperation/2"
    fake_cli(
        execute=[context(scopes=scopes, count=1)],
        **{
            "bulk execute": [operation(gid=gid, state="CREATED")],
            "bulk status": [operation(gid=gid, url=url, count=count)],
        },
    )
    result, _ = run_sync()
    assert result["mode"] == "full" and result["rows"] == 1
    assert "sortKey: PROCESSED_AT" in invocations(tmp_path)[-2]["query"]
    assert result["history_floor"] > first["history_floor"]
    assert any(w["type"] == "history_dropped" and "59 days" in w["message"] for w in result["warnings"])


def test_incremental_count_detects_deletion_hidden_by_new_order(fake_cli, downloads):
    lines = build_main()[0] + purchase(3001, "2026-12-03T00:00:00Z", line_type="GIFT_CARD")
    url, count = downloads(lines)
    fake_cli(
        execute=[context(count=11)],
        **{
            "bulk execute": [operation(state="CREATED")],
            "bulk status": [operation(url=url, count=count, created="2026-12-04T00:00:00Z")],
        },
    )
    run_sync()
    delta = build_delta()[0]
    url, count = downloads(delta)
    gid = "gid://shopify/BulkOperation/2"
    fake_cli(
        execute=[context(count=11)],
        **{
            "bulk execute": [operation(gid=gid, state="CREATED")],
            "bulk status": [operation(gid=gid, url=url, count=count)],
        },
    )
    incremental, _ = run_sync()
    assert incremental["mode"] == "incremental"
    assert any(w["type"] == "deleted_orders" for w in incremental["warnings"])

    # The full export no longer contains order 1001, and contains the newly added order 1012.
    order_id = "gid://shopify/Order/1001"
    replaced = {"gid://shopify/Order/1010", order_id}
    replaced.update(line["id"] for line in lines if line.get("__parentId") in replaced)
    current = [line for line in lines if line["id"] not in replaced and line.get("__parentId") not in replaced]
    url, count = downloads(current + delta)
    gid = "gid://shopify/BulkOperation/3"
    next_gid = "gid://shopify/BulkOperation/4"
    fake_cli(
        execute=[context(count=11)] * 2,
        **{
            "bulk execute": [operation(gid=gid, state="CREATED"), operation(gid=next_gid, state="CREATED")],
            "bulk status": [operation(gid=gid, url=url, count=count), operation(gid=next_gid)],
        },
    )
    refreshed, _ = run_sync()
    assert refreshed["mode"] == "full"
    assert not any(w["type"] == "deleted_orders" for w in refreshed["warnings"])
    assert run_sync("--max-age", "0")[0]["mode"] == "incremental"


@pytest.mark.parametrize("restart", ["ignored_range", "different_operation", "oversized_partial"])
def test_download_restarts_when_partial_cannot_be_resumed(fake_cli, downloads, tmp_path, restart):
    url, count = downloads(build_main()[0], ranges=restart != "ignored_range")
    gid = "gid://shopify/BulkOperation/2" if restart == "different_operation" else GID
    fake_cli(
        execute=[context()],
        **{
            "bulk execute": [operation(gid=gid, state="CREATED")],
            "bulk status": [operation(gid=gid, url=url, count=count)],
        },
    )
    pending, _ = run_sync("--wait", "0")
    assert pending["status"] == "running" and pending["operation_id"] == gid
    work = tmp_path / "data" / "shopify" / STORE / "download"
    work.mkdir()
    (work / "operation-id").write_text(GID)
    size = 100_000 if restart == "oversized_partial" else 9
    (work / "orders.jsonl").write_bytes(b"x" * size)
    final, _ = run_sync()
    assert final["status"] == "synced" and final["objects"] == count
    assert (
        downloads.requests
        == {
            "ignored_range": ["bytes=9-"],
            "different_operation": [None],
            "oversized_partial": ["bytes=100000-", None],
        }[restart]
    )


def test_limited_count_ignores_retained_orders_outside_shopify_window(fake_cli, downloads):
    lines = purchase(3001, "2026-10-06T00:00:00Z") + purchase(3002, "2026-12-01T00:00:00Z")
    url, count = downloads(lines)
    scopes = [scope for scope in SCOPES if scope != "read_all_orders"]
    fake_cli(
        execute=[context(scopes=scopes, count=2)],
        **{
            "bulk execute": [operation(state="CREATED")],
            "bulk status": [operation(url=url, count=count, created="2026-12-04T00:00:00Z")],
        },
    )
    run_sync()
    gid = "gid://shopify/BulkOperation/2"
    fake_cli(
        execute=[context(scopes=scopes, count=1)],
        **{"bulk execute": [operation(gid=gid, state="CREATED")], "bulk status": [operation(gid=gid)]},
    )
    result, _ = run_sync()
    assert result["mode"] == "incremental" and result["rows"] == 2
    assert not any(w["type"] == "deleted_orders" for w in result["warnings"])
