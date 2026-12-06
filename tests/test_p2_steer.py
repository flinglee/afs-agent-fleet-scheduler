"""P2-4 中途干预：queued 改写指令；running 取消 + 带补充指令重排。"""

from __future__ import annotations

from afs.common.enums import TaskState
from afs.common.models import Task
from afs.scheduler.task_queue import TaskQueue


def _login(client):
    token = client.post("/api/auth/login",
                        json={"user": "admin", "password": "pwd"}).json()["token"]
    return {"Authorization": f"Bearer {token}"}


def test_steer_queued_updates_prompt(client, cfg, session):
    task = TaskQueue(cfg).submit(db=session, project="p", agent_type="qoder",
                                 prompt="实现登录页")
    h = _login(client)
    r = client.post(f"/api/task/{task.id}/steer", headers=h,
                    json={"note": "改为先写单元测试"})
    assert r.status_code == 200
    assert r.json()["action"] == "prompt_updated"

    session.expire_all()
    fresh = session.get(Task, task.id)
    assert fresh.state == TaskState.QUEUED.value
    assert "人工补充指令" in fresh.prompt and "先写单元测试" in fresh.prompt


def test_steer_running_requeues_with_note(client, cfg, session):
    task = TaskQueue(cfg).submit(db=session, project="p", agent_type="qoder",
                                 prompt="实现登录页", plan_id="plan-x",
                                 parent_task_id="task-parent")
    task.state = TaskState.RUNNING.value
    task.claimed_by = "r1"
    session.commit()

    h = _login(client)
    r = client.post(f"/api/task/{task.id}/steer", headers=h,
                    json={"note": "改用 JWT"})
    assert r.status_code == 200
    body = r.json()
    assert body["action"] == "requeued" and body["new_task_id"] != task.id

    session.expire_all()
    old = session.get(Task, task.id)
    new = session.get(Task, body["new_task_id"])
    assert old.state == TaskState.CANCELLED.value
    assert new.state == TaskState.QUEUED.value
    assert "改用 JWT" in new.prompt and "实现登录页" in new.prompt
    assert new.assigned_runner == "r1"
    assert new.plan_id == "plan-x" and new.parent_task_id == "task-parent"


def test_steer_requires_note(client, cfg, session):
    task = TaskQueue(cfg).submit(db=session, project="p", agent_type="qoder", prompt="x")
    h = _login(client)
    r = client.post(f"/api/task/{task.id}/steer", headers=h, json={"note": "  "})
    assert r.status_code == 409
