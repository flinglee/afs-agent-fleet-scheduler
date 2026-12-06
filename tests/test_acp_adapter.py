"""P2-5：ACP 客户端适配器（stdio JSON-RPC 全链路）。"""

from __future__ import annotations

import sys

import pytest

from afs.common.enums import AgentType
from afs.common.errors import AfsError
from afs.runner.cli_adapter import AdapterInput, get_adapter

STUB = r'''
import json, os, sys

def send(obj):
    sys.stdout.write(json.dumps(obj) + "\n")
    sys.stdout.flush()

def recv():
    line = sys.stdin.readline()
    return json.loads(line) if line else None

while True:
    msg = recv()
    if msg is None:
        break
    method, rid = msg.get("method"), msg.get("id")
    if method == "initialize":
        send({"jsonrpc": "2.0", "id": rid, "result": {"protocolVersion": 1, "agentCapabilities": {}}})
    elif method == "session/new":
        open(os.path.join(os.getcwd(), "acp_work.txt"), "w").write("ok")
        send({"jsonrpc": "2.0", "id": rid, "result": {"sessionId": "sess-test"}})
    elif method == "session/prompt":
        send({"jsonrpc": "2.0", "method": "session/update", "params": {
            "sessionId": "sess-test", "update": {
                "sessionUpdate": "agent_message_chunk",
                "content": {"type": "text", "text": "HELLO-ACP"}}}})
        send({"jsonrpc": "2.0", "id": 99, "method": "session/request_permission", "params": {
            "sessionId": "sess-test", "toolCall": {"toolCallId": "c1"},
            "options": [
                {"optionId": "a1", "name": "Allow", "kind": "allow_once"},
                {"optionId": "r1", "name": "Reject", "kind": "reject_once"}]}})
        while True:
            resp = recv()
            if resp is None:
                sys.exit(0)
            if resp.get("id") == 99:
                outcome = (resp.get("result") or {}).get("outcome") or {}
                send({"jsonrpc": "2.0", "method": "session/update", "params": {
                    "sessionId": "sess-test", "update": {
                        "sessionUpdate": "agent_message_chunk",
                        "content": {"type": "text",
                                    "text": " PERM:%s:%s" % (outcome.get("outcome"),
                                                             outcome.get("optionId"))}}}})
                break
        send({"jsonrpc": "2.0", "id": rid, "result": {"stopReason": "end_turn"}})
        break
'''


def _input(tmp_path, task_id="task-acp"):
    return AdapterInput(agent_type=AgentType.ACP, repo_root=tmp_path,
                        worktree_path=tmp_path, prompt="do the thing", timeout=30,
                        branch="main", task_id=task_id)


def test_acp_adapter_full_flow(cfg, tmp_path):
    stub = tmp_path / "acp_stub.py"
    stub.write_text(STUB, encoding="utf-8")
    cfg.acp.agent_command = [sys.executable, str(stub)]

    res = get_adapter("acp", cfg).run(_input(tmp_path))
    assert res.exit_code == 0
    assert "HELLO-ACP" in res.stdout
    assert "PERM:selected:a1" in res.stdout
    assert (tmp_path / "acp_work.txt").read_text(encoding="utf-8") == "ok"


def test_acp_requires_command(cfg, tmp_path, monkeypatch):
    monkeypatch.delenv("AFS_ACP_COMMAND", raising=False)
    cfg.acp.agent_command = []
    with pytest.raises(AfsError):
        get_adapter("acp", cfg).build_command(_input(tmp_path))


def test_acp_permission_reject_when_not_auto(cfg, tmp_path):
    stub = tmp_path / "acp_stub2.py"
    # 只验证权限选择逻辑（不起进程）
    cfg.acp.auto_approve = False
    from afs.runner.cli_adapter.adapter_acp import AcpAdapter

    out = AcpAdapter(cfg)._permission_result(
        {"options": [{"optionId": "a1", "kind": "allow_once"}]}, auto_approve=False)
    assert out == {"outcome": {"outcome": "cancelled"}}
