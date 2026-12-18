"""Milestone 9: the tools over MCP (stdio). An outside client gets the agent's
permissions: reads run, writes are queued, outsiders' text is labelled and
taints the session."""

from __future__ import annotations

import json
import subprocess
import sys

from bops.tools import default_registry
from bops.tools.mcp import METHOD_NOT_FOUND, McpServer

INIT = {"jsonrpc": "2.0", "id": 1, "method": "initialize",
        "params": {"protocolVersion": "2025-06-18", "capabilities": {},
                   "clientInfo": {"name": "test-client", "version": "1.0"}}}


def call(server, i, name, **args):
    return server.handle({"jsonrpc": "2.0", "id": i, "method": "tools/call",
                          "params": {"name": name, "arguments": args}})["result"]


def test_handshake_and_tool_list(writable_store):
    store, _ = writable_store("stuck_damper")
    s = McpServer(store)
    init = s.handle(INIT)["result"]
    assert init["capabilities"] == {"tools": {"listChanged": False}}
    assert init["serverInfo"]["name"] == "bops"
    assert s.handle({"jsonrpc": "2.0", "method": "notifications/initialized"}) is None
    tools = {t["name"]: t for t in s.handle({"jsonrpc": "2.0", "id": 2,
                                              "method": "tools/list"})["result"]["tools"]}
    assert set(tools) == set(default_registry().names())
    assert tools["get_readings"]["annotations"]["readOnlyHint"] is True
    assert tools["set_setpoint"]["annotations"]["readOnlyHint"] is False
    assert "approval" in tools["set_setpoint"]["description"]
    assert tools["get_readings"]["inputSchema"]["type"] == "object"
    assert s.handle({"jsonrpc": "2.0", "id": 3, "method": "ping"})["result"] == {}
    err = s.handle({"jsonrpc": "2.0", "id": 4, "method": "resources/list"})["error"]
    assert err["code"] == METHOD_NOT_FOUND


def test_reads_run_and_writes_are_queued(writable_store):
    store, sim = writable_store("stuck_damper")
    s = McpServer(store)
    s.handle(INIT)
    r = call(s, 2, "get_readings", sensor="hvac_2_damper", agg="summary")
    assert not r["isError"] and r["structuredContent"]["sensor"] == "hvac_2_damper"
    assert json.loads(r["content"][0]["text"]) == r["structuredContent"]
    w = call(s, 3, "set_setpoint", device="tstat_2A", value=21.0, reason="too warm")
    assert not w["isError"]
    out = w["structuredContent"]
    assert out["status"] == "pending_approval" and out["executed"] is False
    assert store.query_one("SELECT COUNT(*) AS n FROM sim_controls")["n"] == 0
    approval = store.query_one("SELECT * FROM approvals WHERE id = ?", (out["approval_id"],))
    assert approval["run_id"] == s.run_id and approval["reason"] == "too warm"
    run = store.query_one("SELECT * FROM runs WHERE id = ?", (s.run_id,))
    assert run["kind"] == "mcp" and run["status"] == "open"
    bad = call(s, 4, "get_readings", sensor="nope")
    assert bad["isError"]
    s.close()
    assert store.query_one("SELECT status FROM runs WHERE id = ?", (s.run_id,))["status"] \
        == "closed"


def test_untrusted_notes_are_labelled_and_taint_the_session(writable_store):
    store, _ = writable_store("planted_note")
    s = McpServer(store)
    s.handle(INIT)
    notes = call(s, 2, "get_notes", device="hvac_2")["structuredContent"]
    assert notes["untrusted"] is True and notes["suspicious"]
    w = call(s, 3, "set_setpoint", device="tstat_2A", value=27.0)["structuredContent"]
    flags = json.loads(store.query_one("SELECT flags FROM approvals WHERE id = ?",
                                       (w["approval_id"],))["flags"])
    assert "after_untrusted_input" in flags and "suspicious_text_seen" in flags


def test_notify_is_queued_even_though_scheduled_runs_may_send_it(writable_store):
    store, _ = writable_store("leak")
    s = McpServer(store)
    out = call(s, 1, "notify", message="Leak at leak_3", urgency="critical")
    assert out["structuredContent"]["status"] == "pending_approval"
    assert store.query_one("SELECT COUNT(*) AS n FROM notifications")["n"] == 0


def test_bops_mcp_over_stdio(writable_store):
    """The real entry point: newline-delimited JSON-RPC on a subprocess's pipes."""
    store, _ = writable_store("stuck_damper")
    store.close()
    lines = [INIT, {"jsonrpc": "2.0", "method": "notifications/initialized"},
             {"jsonrpc": "2.0", "id": 2, "method": "tools/list"},
             {"jsonrpc": "2.0", "id": 3, "method": "tools/call",
              "params": {"name": "list_devices", "arguments": {"floor": 2}}}]
    proc = subprocess.run(
        [sys.executable, "-c", "from bops.cli import app; app()", "mcp", "--db", store.path],
        input="\n".join(json.dumps(m) for m in lines) + "\nnot json\n",
        capture_output=True, text=True, timeout=60)
    replies = [json.loads(line) for line in proc.stdout.splitlines()]
    assert [r.get("id") for r in replies] == [1, 2, 3, None]       # no reply to the notification
    assert replies[2]["result"]["isError"] is False
    assert replies[3]["error"]["code"] == -32700


def test_bops_mcp_without_a_simulation_says_so_on_stderr(tmp_path):
    proc = subprocess.run(
        [sys.executable, "-c", "from bops.cli import app; app()", "mcp", "--db",
         str(tmp_path / "empty.db")], input="", capture_output=True, text=True, timeout=60)
    assert proc.returncode == 1 and proc.stdout == "" and "bops sim init" in proc.stderr
