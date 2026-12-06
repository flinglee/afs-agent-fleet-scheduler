"""P2 可落地项：异常上浮（notify）、晨报、用量成本代理、fan-out 并排对比。"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

from afs.common.config import AFSConfig
from afs.common.enums import TaskState
from afs.common.models import AuditLog, Plan, Task


def _task(cfg, session, *, tid, state, plan_id=None, hours=1.0, warning=None):
    now = datetime.now(timezone.utc)
    t = Task(id=tid, project="p", agent_type="qoder", prompt="x", state=state,
             created_at=now - timedelta(hours=hours), finished_at=now,
             plan_id=plan_id, warning=warning)
    session.add(t)
    session.commit()
    return t


def test_notify_noop_without_webhook(cfg, monkeypatch):
    from afs.common import notify

    monkeypatch.delenv("AFS_FEISHU_WEBHOOK", raising=False)
    assert notify.send(cfg, "hello") is False


def test_notify_posts_when_webhook_configured(cfg, monkeypatch):
    from afs.common import notify

    cfg.notify.enabled = True
    cfg.notify.webhook_env = "AFS_TEST_FEISHU"
    monkeypatch.setenv("AFS_TEST_FEISHU", "http://hook.local/x")
    calls = []
    monkeypatch.setattr("httpx.post", lambda url, **k: calls.append((url, k)) or object())
    assert notify.send(cfg, "hello") is True
    # 后台线程，稍等落盘
    import time
    for _ in range(50):
        if calls:
            break
        time.sleep(0.02)
    assert calls and calls[0][0] == "http://hook.local/x"


def test_notify_task_failed_message(cfg, monkeypatch):
    from afs.common import notify

    cfg.notify.enabled = True
    cfg.notify.webhook_env = "AFS_TEST_FEISHU2"
    monkeypatch.setenv("AFS_TEST_FEISHU2", "http://hook.local/y")
    sent = []
    monkeypatch.setattr(notify, "send", lambda c, text: sent.append(text) or True)
    t = Task(id="t-fail", project="p", agent_type="qoder", prompt="x",
             state="failed", failure_attribution={"exit_class": "timeout"}, note="超时")
    assert notify.notify_task_failed(cfg, t) is True
    assert "timeout" in sent[0] and "t-fail" in sent[0]


def test_morning_report_shape(cfg, session):
    from afs.api.routes_dashboard import morning_report

    _task(cfg, session, tid="m1", state=TaskState.ACCEPTED.value)
    _task(cfg, session, tid="m2", state=TaskState.FAILED.value)
    session.get(Task, "m2").failure_attribution = {"exit_class": "assertion_failed"}
    session.add(Task(id="m3", project="p", agent_type="qoder", prompt="x",
                     state=TaskState.REVIEW_HUMAN.value,
                     ai_review={"verdict": "pass", "risk_level": "high"}))
    session.commit()
    out = morning_report(db=session, _user=None)
    assert out["验收"]["accepted"] == 1
    assert out["风险"]["failed"][0]["id"] == "m2"
    assert out["风险"]["high_risk"][0]["id"] == "m3"
    assert out["待决策"]["pending_review"] == 1


def test_dashboard_cost_by_plan_and_agent(cfg, session):
    from afs.api.routes_dashboard import dashboard_overview

    session.add(Plan(id="plan-c", title="成本计划", state="executing"))
    session.commit()
    _task(cfg, session, tid="c1", state=TaskState.ACCEPTED.value, plan_id="plan-c", hours=2.0)
    _task(cfg, session, tid="c2", state=TaskState.FAILED.value, plan_id="plan-c", hours=1.0)
    out = dashboard_overview(db=session, _user=None)
    assert out["cost"]["total_hours"] >= 2.9
    by_plan = {p["plan_id"]: p for p in out["cost"]["by_plan"]}
    assert by_plan["plan-c"]["tasks"] == 2
    assert by_plan["plan-c"]["accepted"] == 1
    assert any(a["agent"] == "qoder" for a in out["cost"]["by_agent"])


def test_dashboard_audit_noise_and_per_task(cfg, session):
    """P0-5 新口径：噪音=runner.* 周期事件；任务级审计按 task_id 串链并给出每任务条数。"""
    from afs.api.routes_dashboard import dashboard_overview

    now = datetime.now(timezone.utc)
    for i in range(3):
        session.add(AuditLog(ts=now, action="task.submitted", task_id=f"a{i}"))
    session.add(AuditLog(ts=now, action="task.claimed", task_id="a0"))
    session.add(AuditLog(ts=now, action="runner.registered", sub="r1"))
    session.add(AuditLog(ts=now, action="plan.created", target="plan-x"))
    session.commit()

    audit = dashboard_overview(db=session, _user=None)["audit"]
    assert audit["total_24h"] == 6
    assert audit["noise_24h"] == 1
    assert audit["task_level_24h"] == 4
    assert audit["tasks_24h"] == 3
    assert audit["per_task_avg"] == round(4 / 3, 2)
    assert audit["per_task_alarm"] is False

    for _ in range(25):
        session.add(AuditLog(ts=now, action="task.requeued", task_id="a0"))
    session.commit()
    audit = dashboard_overview(db=session, _user=None)["audit"]
    assert audit["per_task_avg"] > 8 and audit["per_task_alarm"] is True


# ---------- P2-3 fan-out 并排对比 ----------


def _login(client):
    token = client.post("/api/auth/login",
                        json={"user": "admin", "password": "pwd"}).json()["token"]
    return {"Authorization": f"Bearer {token}"}


def _fanout_task(session, tid, state, group):
    t = Task(id=tid, project="p", agent_type="qoder", prompt="x", state=state,
             fanout_group=group, ai_review={"verdict": "pass", "risk_level": "low"})
    session.add(t)
    session.commit()
    return t


def test_fanout_submit_shares_group(client):
    h = _login(client)
    r = client.post("/api/task/submit", headers=h, json={
        "project": "p", "agent_type": "qoder", "prompt": "实现登录页", "fanout": 3})
    assert r.status_code == 200
    rows = r.json()
    assert len(rows) == 3
    groups = {t["fanout_group"] for t in rows}
    assert len(groups) == 1
    group = next(iter(groups))
    assert group and group.startswith("fg-")


def test_fanout_single_submit_has_no_group(client):
    h = _login(client)
    r = client.post("/api/task/submit", headers=h, json={
        "project": "p", "agent_type": "qoder", "prompt": "实现登录页"})
    assert r.status_code == 200
    assert r.json()[0]["fanout_group"] is None


def test_fanout_groups_and_detail(client, session):
    for i in range(3):
        _fanout_task(session, f"ft{i}", TaskState.REVIEW_HUMAN.value, "fg-t1")
    _fanout_task(session, "single", TaskState.REVIEW_HUMAN.value, None)
    h = _login(client)

    groups = client.get("/api/review/fanout", headers=h).json()
    assert [g["group"] for g in groups] == ["fg-t1"]
    assert groups[0]["tasks"] == 3 and groups[0]["accepted"] == 0

    detail = client.get("/api/review/fanout/fg-t1", headers=h).json()
    assert detail["count"] == 3
    assert {o["id"] for o in detail["options"]} == {"ft0", "ft1", "ft2"}


def test_fanout_accept_cleans_others(client, session):
    _fanout_task(session, "win", TaskState.REVIEW_HUMAN.value, "fg-a")
    _fanout_task(session, "ai", TaskState.REVIEW_AI.value, "fg-a")
    _fanout_task(session, "queued", TaskState.QUEUED.value, "fg-a")
    h = _login(client)

    r = client.post("/api/review/fanout/fg-a/accept", headers=h,
                    json={"task_id": "win", "note": "择优"})
    assert r.status_code == 200
    body = r.json()
    assert body["accepted"] == "win"
    assert set(body["cleaned"]) == {"ai", "queued"}

    session.expire_all()
    assert session.get(Task, "win").state == TaskState.ACCEPTED.value
    assert session.get(Task, "ai").state == TaskState.CANCELLED.value
    assert session.get(Task, "queued").state == TaskState.CANCELLED.value
    actions = [a.action for a in session.query(AuditLog).all()]
    assert "review.fanout_accepted" in actions
