"""P2-5：MCP stdio 服务器（外部编排器工具面）。"""

from __future__ import annotations

import json

from afs.common.models import Project
from afs.mcp_server import TOOLS, AfsMcpServer


def _request(server, method, params=None, msg_id=1):
    return server.handle({"jsonrpc": "2.0", "id": msg_id, "method": method,
                          "params": params or {}})


def _call(server, name, args):
    resp = _request(server, "tools/call", {"name": name, "arguments": args})
    result = resp["result"]
    return result["isError"], result["content"][0]["text"]


def test_mcp_initialize_and_tools_list(cfg):
    server = AfsMcpServer(cfg)
    init = _request(server, "initialize", {"protocolVersion": "2024-11-05"})["result"]
    assert init["protocolVersion"] == "2024-11-05"
    assert init["capabilities"]["tools"]["listChanged"] is False
    assert init["serverInfo"]["name"] == "afs"

    names = {t["name"] for t in _request(server, "tools/list")["result"]["tools"]}
    assert {"afs_submit_task", "afs_task_get", "afs_review_list",
            "afs_plan_create"} <= names
    assert len(TOOLS) == len(names)


def test_mcp_project_list(client, cfg, session):
    session.add(Project(name="p", root_path="/x", git_url="git@h:g/r.git", branch="main"))
    session.commit()
    server = AfsMcpServer(cfg)
    err, text = _call(server, "afs_project_list", {})
    assert err is False
    data = json.loads(text)
    assert data[0]["name"] == "p"


def test_mcp_submit_and_get_task(client, cfg, session):
    session.add(Project(name="p", root_path="/x", git_url="git@h:g/r.git", branch="main"))
    session.commit()
    server = AfsMcpServer(cfg)
    err, text = _call(server, "afs_submit_task", {
        "project": "p", "agent_type": "qoder", "prompt": "实现登录页", "kind": "biz"})
    assert err is False, text
    task = json.loads(text)
    assert task["state"] == "queued" and task["kind"] == "biz"

    err, text = _call(server, "afs_task_get", {"task_id": task["id"]})
    assert err is False and json.loads(text)["id"] == task["id"]


def test_mcp_submit_passes_acceptance_commands(client, cfg, session):
    from afs.common.models import Task

    session.add(Project(name="p", root_path="/x", git_url="git@h:g/r.git", branch="main"))
    session.commit()
    server = AfsMcpServer(cfg)
    err, text = _call(server, "afs_submit_task", {
        "project": "p", "agent_type": "qoder", "prompt": "实现登录页",
        "acceptance_commands": [["pytest", "-q"]]})
    assert err is False, text
    task = session.get(Task, json.loads(text)["id"])
    assert task.acceptance_commands == [["pytest", "-q"]]


def test_mcp_tool_errors_are_returned(cfg, client):
    server = AfsMcpServer(cfg)
    err, text = _call(server, "afs_no_such_tool", {})
    assert err is True and "unknown tool" in text

    err, text = _call(server, "afs_task_get", {})
    assert err is True and "missing required argument" in text


def test_mcp_unknown_method(cfg):
    server = AfsMcpServer(cfg)
    resp = _request(server, "no/such/method")
    assert resp["error"]["code"] == -32601


def test_mcp_stdio_loop(monkeypatch, cfg, client):
    import io
    import sys

    from afs.mcp_server import serve_stdio

    monkeypatch.setattr(sys, "stdin", io.StringIO(
        '{"jsonrpc":"2.0","id":1,"method":"tools/list"}\n'
        '{"jsonrpc":"2.0","id":2,"method":"ping"}\n'))
    out = io.StringIO()
    monkeypatch.setattr(sys, "stdout", out)
    serve_stdio(cfg)
    lines = [json.loads(x) for x in out.getvalue().splitlines() if x.strip()]
    assert lines[0]["result"]["tools"]
    assert lines[1]["result"] == {}


def _login(client):
    token = client.post("/api/auth/login",
                        json={"user": "admin", "password": "pwd"}).json()["token"]
    return {"Authorization": f"Bearer {token}"}


def test_mcp_http_requires_auth(client):
    assert client.post("/api/mcp", json={}).status_code == 401


def test_mcp_http_roundtrip(client):
    h = _login(client)
    r = client.post("/api/mcp", headers=h, json={
        "jsonrpc": "2.0", "id": 1, "method": "initialize",
        "params": {"protocolVersion": "2024-11-05"}})
    assert r.status_code == 200
    assert r.json()["result"]["serverInfo"]["name"] == "afs"

    r = client.post("/api/mcp", headers=h, json={
        "jsonrpc": "2.0", "id": 2, "method": "tools/list"})
    names = {t["name"] for t in r.json()["result"]["tools"]}
    assert "afs_submit_task" in names
