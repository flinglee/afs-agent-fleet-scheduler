"""P2-5：A2A 服务端（Card / send / get / cancel / 评审 / SSE / push）。"""

from __future__ import annotations

import json
import threading
import time

from sqlalchemy.orm import sessionmaker

from afs import a2a_server
from afs.common.enums import TaskState
from afs.common.models import A2aPushConfig, A2aTask, Project, Task


def _login(client, user="admin"):
    token = client.post("/api/auth/login",
                        json={"user": user, "password": "pwd"}).json()["token"]
    return {"Authorization": f"Bearer {token}", "Content-Type": "application/json"}


def _project(session):
    session.add(Project(name="p", root_path="/x", git_url="git@h:g/r.git", branch="main"))
    session.commit()


def _send_payload(message_id="msg-1", text="实现登录页", data=None, task_id=None):
    data = data if data is not None else {"project": "p", "agent_type": "qoder"}
    message = {"role": "user", "messageId": message_id,
               "parts": [{"kind": "text", "text": text}, {"kind": "data", "data": data}]}
    if task_id:
        message["taskId"] = task_id
    return {"jsonrpc": "2.0", "id": 1, "method": "message/send",
            "params": {"message": message}}


def test_a2a_card_both_paths(client, cfg):
    cfg.a2a.enabled = True
    for path in ("/.well-known/agent.json", "/.well-known/agent-card.json"):
        r = client.get(path)
        assert r.status_code == 200
        card = r.json()
        assert card["name"] == "AFS Agent Fleet Scheduler"
        assert card["url"].endswith("/a2a")
        assert card["securitySchemes"]["bearer"]["scheme"] == "bearer"


def test_a2a_disabled_returns_404(client, cfg):
    cfg.a2a.enabled = False
    assert client.get("/.well-known/agent.json").status_code == 404


def test_a2a_requires_bearer(client, cfg):
    cfg.a2a.enabled = True
    r = client.post("/a2a", json=_send_payload())
    assert r.status_code == 401


def test_message_send_creates_task_and_is_idempotent(client, cfg, session):
    cfg.a2a.enabled = True
    _project(session)
    h = _login(client)
    r = client.post("/a2a", headers=h, json=_send_payload())
    body = r.json()
    assert r.status_code == 200 and "result" in body
    task = body["result"]
    assert task["id"].startswith("task-") and task["status"]["state"] == "submitted"
    assert task["kind"] == "task" and task["metadata"]["afs"]["project"] == "p"

    r2 = client.post("/a2a", headers=h, json=_send_payload())
    assert r2.json()["result"]["id"] == task["id"]
    assert session.query(A2aTask).count() == 1

    got = client.post("/a2a", headers=h, json={
        "jsonrpc": "2.0", "id": 2, "method": "tasks/get", "params": {"id": task["id"]}})
    assert got.json()["result"]["id"] == task["id"]


def test_tasks_cancel(client, cfg, session):
    cfg.a2a.enabled = True
    _project(session)
    h = _login(client)
    task = client.post("/a2a", headers=h, json=_send_payload()).json()["result"]
    r = client.post("/a2a", headers=h, json={
        "jsonrpc": "2.0", "id": 3, "method": "tasks/cancel", "params": {"id": task["id"]}})
    assert r.json()["result"]["status"]["state"] == "canceled"


def test_review_followup_accept_and_reject(client, cfg, session):
    cfg.a2a.enabled = True
    cfg.review.merge_on_accept = False
    _project(session)
    h = _login(client)
    first = client.post("/a2a", headers=h, json=_send_payload("msg-a")).json()["result"]
    second = client.post("/a2a", headers=h, json=_send_payload("msg-b")).json()["result"]
    for tid in (first["id"], second["id"]):
        t = session.get(Task, tid)
        t.state = TaskState.REVIEW_HUMAN.value
        t.ai_review = {"verdict": "pass", "risk_level": "low"}
        session.commit()

    accepted = client.post("/a2a", headers=h, json=_send_payload(
        "msg-c", "LGTM", {"action": "accept", "note": "LGTM"}, task_id=first["id"]))
    assert accepted.json()["result"]["status"]["state"] == "completed"
    assert accepted.json()["result"]["artifacts"]

    rejected = client.post("/a2a", headers=h, json=_send_payload(
        "msg-d", "缺少测试", {"action": "reject", "note": "缺少测试"}, task_id=second["id"]))
    assert rejected.json()["result"]["status"]["state"] == "rejected"


def test_message_send_passes_acceptance_commands(client, cfg, session):
    cfg.a2a.enabled = True
    _project(session)
    h = _login(client)
    data = {"project": "p", "agent_type": "qoder",
            "acceptance_commands": [["pytest", "-q"]]}
    body = client.post("/a2a", headers=h, json=_send_payload("msg-acc", data=data)).json()
    task = session.get(Task, body["result"]["id"])
    assert task.acceptance_commands == [["pytest", "-q"]]


def test_worker_cannot_submit(client, cfg, session):
    cfg.a2a.enabled = True
    _project(session)
    h = _login(client, "worker1")
    r = client.post("/a2a", headers=h, json=_send_payload())
    assert r.status_code == 403


def test_tasks_get_not_found_and_cancel_terminal(client, cfg, session):
    cfg.a2a.enabled = True
    h = _login(client)
    r = client.post("/a2a", headers=h, json={
        "jsonrpc": "2.0", "id": 9, "method": "tasks/get", "params": {"id": "task-none"}})
    assert r.json()["error"]["code"] == -32001

    session.add(Task(id="task-done", project="p", agent_type="qoder", prompt="x",
                     state=TaskState.ACCEPTED.value, merge_state="merged"))
    session.commit()
    r = client.post("/a2a", headers=h, json={
        "jsonrpc": "2.0", "id": 10, "method": "tasks/cancel", "params": {"id": "task-done"}})
    assert r.json()["error"]["code"] == -32002


# ---------------------------------------------------------------- 二期 SSE

def _rpc(method, params, req_id=1):
    return {"jsonrpc": "2.0", "id": req_id, "method": method, "params": params}


def _read_stream(resp, limit=12):
    events = []
    for line in resp.iter_lines():
        if not line or not line.startswith("data:"):
            continue
        events.append(json.loads(line.split(":", 1)[1].strip()))
        if len(events) >= limit or events[-1].get("result", {}).get("final"):
            break
    return events


def test_card_capabilities_reflect_config(client, cfg):
    cfg.a2a.enabled = True
    card = client.get("/.well-known/agent.json").json()
    assert card["capabilities"] == {"streaming": False, "pushNotifications": False,
                                    "stateTransitionHistory": True}
    cfg.a2a.streaming = True
    cfg.a2a.push_notifications = True
    card = client.get("/.well-known/agent.json").json()
    assert card["capabilities"]["streaming"] is True
    assert card["capabilities"]["pushNotifications"] is True


def test_stream_disabled(client, cfg, session):
    cfg.a2a.enabled = True
    _project(session)
    h = _login(client)
    r = client.post("/a2a", headers=h, json=_rpc("message/stream", {
        "message": {"role": "user", "messageId": "msg-s",
                    "parts": [{"kind": "text", "text": "x"}]}}))
    assert r.json()["error"]["code"] == -32004
    r = client.post("/a2a", headers=h, json=_rpc("tasks/resubscribe", {"id": "task-x"}))
    assert r.json()["error"]["code"] == -32004


def test_resubscribe_streams_terminal_task(client, cfg, session):
    cfg.a2a.enabled = True
    cfg.a2a.streaming = True
    _project(session)
    h = _login(client)
    task = client.post("/a2a", headers=h, json=_send_payload()).json()["result"]
    row = session.get(Task, task["id"])
    row.state = TaskState.ACCEPTED.value
    row.report_content = "已完成"
    session.commit()

    with client.stream("POST", "/a2a", headers=h, json=_rpc(
            "tasks/resubscribe", {"id": task["id"]}, 2)) as resp:
        assert resp.headers["content-type"].startswith("text/event-stream")
        events = _read_stream(resp)

    assert events[0]["result"]["kind"] == "task"
    assert events[0]["result"]["status"]["state"] == "completed"
    assert any("artifact" in e["result"] for e in events)
    assert events[-1]["result"]["final"] is True
    assert events[-1]["result"]["status"]["state"] == "completed"


def test_message_stream_idempotent_terminal(client, cfg, session):
    """message/stream 与 send 共用幂等：重复 messageId 直接推终态任务。"""
    cfg.a2a.enabled = True
    cfg.a2a.streaming = True
    _project(session)
    h = _login(client)
    task = client.post("/a2a", headers=h, json=_send_payload("msg-stream")).json()["result"]
    row = session.get(Task, task["id"])
    row.state = TaskState.ACCEPTED.value
    row.report_content = "已完成"
    session.commit()

    payload = _send_payload("msg-stream")
    payload["method"] = "message/stream"
    with client.stream("POST", "/a2a", headers=h, json=payload) as resp:
        events = _read_stream(resp)

    assert events[0]["result"]["id"] == task["id"]
    assert events[0]["result"]["status"]["state"] == "completed"
    assert any("artifact" in e["result"] for e in events)
    assert events[-1]["result"]["final"] is True


def test_resubscribe_emits_transitions(client, cfg, session, monkeypatch):
    cfg.a2a.enabled = True
    cfg.a2a.streaming = True
    monkeypatch.setattr(a2a_server, "POLL_SECONDS", 0.05)
    _project(session)
    h = _login(client)
    task = client.post("/a2a", headers=h, json=_send_payload()).json()["result"]
    factory = sessionmaker(bind=session.get_bind(), expire_on_commit=False)

    def flip(task_id):
        time.sleep(0.4)
        db = factory()
        try:
            row = db.get(Task, task_id)
            row.state = TaskState.RUNNING.value
            db.commit()
            time.sleep(0.4)
            row = db.get(Task, task_id)
            row.state = TaskState.ACCEPTED.value
            row.report_content = "ok"
            db.commit()
        finally:
            db.close()

    threading.Thread(target=flip, args=(task["id"],), daemon=True).start()
    with client.stream("POST", "/a2a", headers=h, json=_rpc(
            "tasks/resubscribe", {"id": task["id"]}, 3)) as resp:
        events = _read_stream(resp)

    states = [e["result"]["status"]["state"] for e in events if "status" in e["result"]]
    assert states[-1] == "completed" and "working" in states
    assert any("artifact" in e["result"] for e in events)
    assert events[-1]["result"]["final"] is True


# ---------------------------------------------------------------- 三期 push

def _push_rpc(sub, task_id, **extra):
    params = {"id": task_id}
    params.update(extra)
    return _rpc(f"tasks/pushNotificationConfig/{sub}", params, 5)


def test_push_config_crud(client, cfg, session):
    cfg.a2a.enabled = True
    cfg.a2a.push_notifications = True
    _project(session)
    h = _login(client)
    task = client.post("/a2a", headers=h, json=_send_payload()).json()["result"]

    view = client.post("/a2a", headers=h, json=_push_rpc(
        "set", task["id"],
        pushNotificationConfig={"url": "http://cb.local/a2a", "token": "t-1"},
    )).json()["result"]
    assert view["pushNotificationConfig"]["url"] == "http://cb.local/a2a"
    config_id = view["id"]

    got = client.post("/a2a", headers=h, json=_push_rpc(
        "get", task["id"], pushNotificationConfigId=config_id)).json()["result"]
    assert got["pushNotificationConfig"]["token"] == "t-1"

    listed = client.post("/a2a", headers=h, json=_push_rpc(
        "list", task["id"])).json()["result"]
    assert len(listed) == 1 and listed[0]["id"] == config_id

    deleted = client.post("/a2a", headers=h, json=_push_rpc(
        "delete", task["id"], pushNotificationConfigId=config_id)).json()
    assert deleted["result"] is None
    assert session.query(A2aPushConfig).count() == 0


def test_push_disabled(client, cfg, session):
    cfg.a2a.enabled = True
    h = _login(client)
    r = client.post("/a2a", headers=h, json=_push_rpc(
        "set", "task-x", pushNotificationConfig={"url": "http://cb.local"}))
    assert r.json()["error"]["code"] == -32004


def test_push_requires_supervisor(client, cfg, session):
    cfg.a2a.enabled = True
    cfg.a2a.push_notifications = True
    _project(session)
    h = _login(client, "worker1")
    r = client.post("/a2a", headers=h, json=_push_rpc(
        "set", "task-x", pushNotificationConfig={"url": "http://cb.local"}))
    assert r.status_code == 403


def test_push_dispatcher_delivers_terminal_once(client, cfg, session, monkeypatch):
    cfg.a2a.enabled = True
    cfg.a2a.push_notifications = True
    _project(session)
    h = _login(client)
    task = client.post("/a2a", headers=h, json=_send_payload()).json()["result"]
    row = session.get(Task, task["id"])
    row.state = TaskState.ACCEPTED.value
    row.report_content = "ok"
    session.commit()
    session.add(A2aPushConfig(config_id="pnc-1", a2a_task_id=task["id"],
                              url="http://cb.local/a2a"))
    session.commit()

    calls = []
    monkeypatch.setattr(a2a_server, "_post_push",
                        lambda url, token, payload, timeout=5:
                        calls.append((url, payload)) or True)

    assert a2a_server._deliver_pending(cfg) == 1
    assert calls[0][0] == "http://cb.local/a2a"
    assert calls[0][1]["status"]["state"] == "completed"
    # 同一状态不重复推送
    assert a2a_server._deliver_pending(cfg) == 0
    assert len(calls) == 1
