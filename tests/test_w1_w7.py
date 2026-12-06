"""W1-W7 收口：工位真实状态、离线孤儿回收、日志回退、断言化验收、outputs 互斥、shim 回归。"""

from __future__ import annotations

import os
import tempfile
from datetime import datetime, timedelta, timezone

import pytest

from afs.common.enums import TaskState
from afs.common.errors import ConflictError
from afs.common.models import Plan, Runner, Task, TaskResult
from afs.planner.ai_reviewer import AIReviewer
from afs.planner.decomposer import Decomposer
from afs.planner.dispatcher import Dispatcher
from afs.planner.reporter import Reporter
from afs.planner.service import PlannerService
from afs.scheduler.result_collector import ResultCollector
from afs.scheduler.slot_manager import SlotManager
from afs.scheduler.task_queue import TaskQueue


# ---------------- W1 ----------------
def test_slot_state_derived_from_live_task(cfg, session):
    tq = TaskQueue(cfg)
    t = tq.submit(db=session, project="p", agent_type="qoder", prompt="实现登录页",
                  slot_id="slot-01")
    session.add(Runner(runner_id="r1", hostname="PC-A",
                       last_seen=datetime.now(timezone.utc)))
    session.commit()
    tq.claim(session, runner_id="r1")

    rows = {r["slot_id"]: r for r in SlotManager(cfg).list_slots(session)}
    assert rows["slot-01"]["state"] == "running"
    assert rows["slot-01"]["task_id"] == t.id
    assert rows["slot-01"]["runner_id"] == "r1"
    # 无任务的工位不显示 running（PC-B 无 Runner 上报 → 离线）
    assert rows["slot-02"]["state"] == "offline"
    assert rows["slot-02"]["task_id"] is None
    assert rows["slot-02"]["runner_online"] is False


def test_slot_offline_overrides_state(cfg, session):
    tq = TaskQueue(cfg)
    tq.submit(db=session, project="p", agent_type="qoder", prompt="实现登录页",
              slot_id="slot-01")
    session.add(Runner(runner_id="r1", hostname="PC-A",
                       last_seen=datetime.now(timezone.utc) - timedelta(minutes=10)))
    session.commit()
    tq.claim(session, runner_id="r1")
    row = {r["slot_id"]: r for r in SlotManager(cfg).list_slots(session)}["slot-01"]
    assert row["state"] == "offline"
    assert row["runner_online"] is False


# ---------------- W2 ----------------
def test_offline_runner_tasks_requeued(cfg, session):
    tq = TaskQueue(cfg)
    t = tq.submit(db=session, project="p", agent_type="qoder", prompt="实现登录页")
    session.add(Runner(runner_id="r-dead", hostname="PC-B",
                       last_seen=datetime.now(timezone.utc) - timedelta(minutes=10)))
    session.commit()
    tq.claim(session, runner_id="r-dead")

    ids = tq.sweep_offline_runners(session, offline_seconds=120)
    assert t.id in ids
    fresh = session.get(Task, t.id)
    assert fresh.state == TaskState.QUEUED.value
    assert fresh.claimed_by is None
    assert "离线" in (fresh.warning or "")


def test_online_runner_tasks_not_touched(cfg, session):
    tq = TaskQueue(cfg)
    t = tq.submit(db=session, project="p", agent_type="qoder", prompt="实现登录页")
    session.add(Runner(runner_id="r-alive", hostname="PC-B",
                       last_seen=datetime.now(timezone.utc)))
    session.commit()
    tq.claim(session, runner_id="r-alive")
    assert tq.sweep_offline_runners(session, offline_seconds=120) == []
    assert session.get(Task, t.id).state == TaskState.RUNNING.value


def test_claim_delivers_acceptance_commands(cfg, session, client):
    """W5：claim 必须把 acceptance_commands/outputs 传给 Runner，否则断言永远不会执行。"""
    token = client.post("/api/auth/login", json={"user": "admin", "password": "pwd"}).json()["token"]
    reg = client.post("/api/runner/register", json={
        "runner_id": "r-claim", "hostname": "PC-A", "slots": [], "agent_types": [],
        "agent_status": [], "os": "nt", "ip": None, "pubkey": None,
        "bootstrap_token": cfg.runner.token_signing_key,
    }).json()
    h = {"Authorization": f"Bearer {reg['token']}"}
    client.post("/api/task/submit", headers={"Authorization": f"Bearer {token}"}, json={
        "project": "p", "agent_type": "qoder", "prompt": "实现登录页",
        "acceptance_commands": [["pytest", "--version"]],
        "outputs": ["src/a.py"],
    })
    claimed = client.get("/api/task/claim", headers=h).json()
    assert claimed["acceptance_commands"] == [["pytest", "--version"]]
    assert claimed["outputs"] == ["src/a.py"]


# ---------------- W3 ----------------
def test_task_logs_falls_back_to_uploaded_tail(cfg, session, client):
    tq = TaskQueue(cfg)
    t = tq.submit(db=session, project="p", agent_type="qoder", prompt="实现登录页")
    c = tq.claim(session, runner_id="r1")
    ResultCollector(cfg).collect(
        session, task_id=t.id, attempt=c["attempt"], lease_token=c["lease_token"],
        runner_id="r1", diff_path="d", report_path="r", log_path=None, exit_code=1,
        stdout_tail="hello out", stderr_tail="boom err")
    token = client.post("/api/auth/login", json={"user": "admin", "password": "pwd"}).json()["token"]
    r = client.get(f"/api/task/{t.id}/logs", headers={"Authorization": f"Bearer {token}"})
    body = r.json()
    assert body["stdout"] == "hello out"
    assert body["stderr"] == "boom err"
    assert body["meta"]["source"] == "runner_upload"


# ---------------- W5 ----------------
def _task_with_assertions(cfg, session, *, commands):
    tq = TaskQueue(cfg)
    t = tq.submit(db=session, project="p", agent_type="qoder", prompt="实现登录页",
                  acceptance_commands=commands)
    c = tq.claim(session, runner_id="r1")
    return tq, t, c


def test_assertion_failure_marks_task_failed(cfg, session):
    tq, t, c = _task_with_assertions(cfg, session, commands=[["python", "-m", "pytest"]])
    rc = ResultCollector(cfg)
    rc.collect(session, task_id=t.id, attempt=c["attempt"], lease_token=c["lease_token"],
               runner_id="r1", diff_path="d", report_path="r", log_path="l", exit_code=0,
               acceptance_result=[{"cmd": ["python", "-m", "pytest"], "exit_code": 1,
                                   "stdout_tail": "1 failed"}])
    fresh = session.get(Task, t.id)
    assert fresh.state == TaskState.FAILED.value
    assert fresh.failure_attribution["exit_class"] == "assertion_failed"
    assert "pytest" in fresh.note


def test_assertion_missing_blocks_silent_pass(cfg, session):
    tq, t, c = _task_with_assertions(cfg, session, commands=[["npm", "run", "build"]])
    ResultCollector(cfg).collect(
        session, task_id=t.id, attempt=c["attempt"], lease_token=c["lease_token"],
        runner_id="r1", diff_path="d", report_path="r", log_path="l", exit_code=0)
    fresh = session.get(Task, t.id)
    assert fresh.state == TaskState.FAILED.value
    assert fresh.failure_attribution["exit_class"] == "assertion_missing"


def test_assertion_pass_goes_to_ai_review(cfg, session):
    tq, t, c = _task_with_assertions(cfg, session, commands=[["pytest"]])
    ResultCollector(cfg).collect(
        session, task_id=t.id, attempt=c["attempt"], lease_token=c["lease_token"],
        runner_id="r1", diff_path="d", report_path="r", log_path="l", exit_code=0,
        acceptance_result=[{"cmd": ["pytest"], "exit_code": 0, "stdout_tail": "5 passed"}])
    assert session.get(Task, t.id).state == TaskState.REVIEW_AI.value


def test_acceptance_result_persisted(cfg, session):
    tq, t, c = _task_with_assertions(cfg, session, commands=[["pytest"]])
    ResultCollector(cfg).collect(
        session, task_id=t.id, attempt=c["attempt"], lease_token=c["lease_token"],
        runner_id="r1", diff_path="d", report_path="r", log_path="l", exit_code=0,
        acceptance_result=[{"cmd": ["pytest"], "exit_code": 0}], cli_version="codebuddy 2.189")
    row = session.query(TaskResult).filter_by(task_id=t.id).one()
    assert row.acceptance_result[0]["exit_code"] == 0
    assert row.cli_version == "codebuddy 2.189"


# ---------------- W6 ----------------
def _planner(cfg, tq):
    return PlannerService(task_queue=tq, slot_manager=SlotManager(cfg),
                          decomposer=Decomposer(cfg), dispatcher=Dispatcher(tq),
                          ai_reviewer=AIReviewer(cfg), reporter=Reporter())


def test_outputs_conflict_blocks_parallel_dispatch(cfg, session):
    tq = TaskQueue(cfg)
    planner = _planner(cfg, tq)
    plan = Plan(id="plan-x", title="t", state="draft")
    session.add(plan)
    session.add(Task(id="t1", project="p", agent_type="qoder", prompt="a",
                     state=TaskState.PLANNED.value, plan_id="plan-x", outputs=["backend/models.py"]))
    session.add(Task(id="t2", project="p", agent_type="qoder", prompt="b",
                     state=TaskState.PLANNED.value, plan_id="plan-x", outputs=["backend/models.py"]))
    session.commit()
    with pytest.raises(ConflictError):
        planner._check_outputs_conflict(session, "plan-x")


def test_single_chain_allows_same_file(cfg, session):
    tq = TaskQueue(cfg)
    planner = _planner(cfg, tq)
    session.add(Plan(id="plan-y", title="t", state="draft"))
    session.add(Task(id="c1", project="p", agent_type="qoder", prompt="a",
                     state=TaskState.PLANNED.value, plan_id="plan-y", outputs=["a.py"]))
    session.add(Task(id="c2", project="p", agent_type="qoder", prompt="b",
                     state=TaskState.PLANNED.value, plan_id="plan-y", parent_task_id="c1",
                     outputs=["a.py"]))
    session.commit()
    planner._check_outputs_conflict(session, "plan-y")  # 不抛


def test_manual_submit_rejects_outputs_conflict(cfg, session, client):
    tq = TaskQueue(cfg)
    session.add(Task(id="busy", project="p", agent_type="qoder", prompt="a",
                     state=TaskState.RUNNING.value, outputs=["src/App.vue"]))
    session.commit()
    token = client.post("/api/auth/login", json={"user": "admin", "password": "pwd"}).json()["token"]
    r = client.post("/api/task/submit", headers={"Authorization": f"Bearer {token}"}, json={
        "project": "p", "agent_type": "qoder", "prompt": "改 App.vue",
        "outputs": ["src/App.vue"],
    })
    assert r.status_code == 409


# ---------------- W7 ----------------
def test_cmd_shim_argv_preserves_multiline():
    from afs.runner.process_monitor import cmd_shim_argv

    with tempfile.TemporaryDirectory() as d:
        shim = os.path.join(d, "cli.cmd")
        js = os.path.join(d, "cli.js")
        open(js, "w", encoding="utf-8").close()
        with open(shim, "w", encoding="utf-8") as f:
            f.write('"%_prog%" "%dp0%\\cli.js" %*\r\n')
        probe = [shim, "-p", "line1\nline2"]
        resolved = cmd_shim_argv(list(probe))
        assert resolved[-len(probe[1:]):] == probe[1:]
        assert resolved[1].endswith("cli.js")


def test_cmd_shim_argv_passthrough_for_non_cmd():
    from afs.runner.process_monitor import cmd_shim_argv

    probe = ["python", "-m", "pytest", "-q"]
    assert cmd_shim_argv(probe) == probe


def test_doctor_npm_shim_check_passes(cfg):
    import afs.doctor as doctor

    doctor._results.clear()
    doctor.check_npm_shim(cfg)
    assert doctor._results[0][0] == doctor.OK
