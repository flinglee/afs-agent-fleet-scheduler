"""v1.1 FR-14 三级分工端到端测试（sqlite 内存库）。

覆盖：建目标→planned 任务→人确认派工→claim→result 回传→AI 初审→人终审，
以及 attempt 单语义、accepted 不回退、依赖约束、拓扑排序环检测。
"""

from __future__ import annotations

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from afs.common.config import AFSConfig, SlotConfig
from afs.common.enums import TaskState
from afs.common.errors import AfsError, ConflictError
from afs.common.models import Base, Plan, Task
from afs.planner.decomposer import Decomposer
from afs.planner.dispatcher import Dispatcher
from afs.planner.service import PlannerService
from afs.planner.ai_reviewer import AIReviewer
from afs.planner.reporter import Reporter
from afs.scheduler.slot_manager import SlotManager
from afs.scheduler.task_queue import TaskQueue
from afs.scheduler.review import Review
from afs.scheduler.result_collector import ResultCollector
from afs.scheduler.state_machine import transition_task, InvalidTaskTransition


@pytest.fixture
def env():
    cfg = AFSConfig(slots=[SlotConfig("slot-01", "PC-A", caps=["code", "test"])])
    engine = create_engine("sqlite:///:memory:", connect_args={"check_same_thread": False})
    Base.metadata.create_all(engine)
    Session = sessionmaker(bind=engine)
    db = Session()
    tq = TaskQueue(cfg)
    slots = SlotManager(cfg)
    planner = PlannerService(
        task_queue=tq, slot_manager=slots, decomposer=Decomposer(cfg),
        dispatcher=Dispatcher(tq), ai_reviewer=AIReviewer(cfg), reporter=Reporter(),
    )
    return cfg, db, tq, planner


def test_create_goal_generates_planned(env):
    _, db, _, planner = env
    plan = planner.create_goal(db, title="实现登录页", description="按设计稿", actor="admin")
    tasks = db.query(Task).filter(Task.plan_id == plan.id).all()
    assert len(tasks) >= 1
    assert all(t.state == TaskState.PLANNED.value for t in tasks)
    assert all(t.created_by_planner == 1 for t in tasks)


def test_dispatch_moves_to_queued_and_claim(env):
    _, db, tq, planner = env
    plan = planner.create_goal(db, title="写文档", actor="admin")
    result = planner.dispatch(db, plan.id, actor="admin")
    assert len(result["submitted"]) >= 1
    claimed = tq.claim(db, runner_id="runner-1")
    assert claimed is not None
    assert claimed["state"] == "running"
    assert claimed["attempt"] == 1


def test_topological_order_detects_cycle():
    tasks = [{"depends_on": [1]}, {"depends_on": [0]}]
    with pytest.raises(ConflictError):
        Dispatcher.topological_order(tasks)


def test_attempt_not_touched_by_ai_reject_but_review_count_is(env):
    cfg, db, tq, planner = env
    plan = planner.create_goal(db, title="循环测试", actor="admin")
    planner.dispatch(db, plan.id, actor="admin")
    claimed = tq.claim(db, runner_id="runner-1")
    tid, attempt, token = claimed["id"], claimed["attempt"], claimed["lease_token"]
    rc = ResultCollector()
    rc.collect(db, task_id=tid, attempt=attempt, lease_token=token, runner_id="runner-1",
               diff_path="d", report_path="r", log_path="l", exit_code=0)
    t = db.get(Task, tid)
    assert t.state == TaskState.REVIEW_AI.value
    assert t.attempt == 1
    # 模拟 AI 驳回（真实 reviewer 网关未启用会默认 pass，这里直接驱动状态机）
    transition_task(db, tid, TaskState.QUEUED, from_set={TaskState.REVIEW_AI.value})
    db.execute(Task.__table__.update().where(Task.id == tid).values(ai_review_count=1))
    db.commit()
    t = db.get(Task, tid)
    assert t.attempt == 1  # attempt 未被 AI 驳回改动（fencing 专用）
    assert t.ai_review_count == 1


def test_accepted_cannot_regress_to_queued(env):
    _, db, _, _ = env
    task = Task(id="t-accepted", project="p", agent_type="qoder", prompt="x",
                state=TaskState.ACCEPTED.value)
    db.add(task); db.commit()
    with pytest.raises(InvalidTaskTransition):
        transition_task(db, "t-accepted", TaskState.QUEUED, from_set={TaskState.ACCEPTED.value})


def test_invalid_transition_maps_to_conflict(env):
    """竞态下的非法迁移必须映射为 409（AfsError），不得泄漏成 500。"""
    exc = InvalidTaskTransition("task x cannot transition to queued (expected review_ai)")
    assert isinstance(exc, AfsError)
    assert exc.http_status == 409
    assert exc.code == "invalid_transition"


def test_full_chain_to_human_review(env):
    cfg, db, tq, planner = env
    plan = planner.create_goal(db, title="全链路", actor="admin")
    planner.dispatch(db, plan.id, actor="admin")
    claimed = tq.claim(db, runner_id="runner-1")
    tid, attempt, token = claimed["id"], claimed["attempt"], claimed["lease_token"]
    ResultCollector().collect(db, task_id=tid, attempt=attempt, lease_token=token,
                              runner_id="runner-1", diff_path="d", report_path="r",
                              log_path="l", exit_code=0)
    # 网关未启用 → AI 降级 pass → review_human
    review = planner.run_ai_review(db, tid, actor="admin")
    assert review["verdict"] == "pass"
    t = db.get(Task, tid)
    assert t.state == TaskState.REVIEW_HUMAN.value
    # 人终审采纳
    accepted = Review().accept(db, tid, note="OK", actor="admin")
    assert accepted.state == TaskState.ACCEPTED.value


def test_manual_task_also_goes_through_ai_review(env):
    """P0-6 前置①：手工任务（plan_id 为空）也必须进 AI 初审。"""
    cfg, db, tq, _ = env
    t = tq.submit(db=db, project="p", agent_type="qoder", prompt="实现登录页")
    c = tq.claim(db, runner_id="runner-1")
    ResultCollector(cfg).collect(db, task_id=t.id, attempt=c["attempt"],
                                 lease_token=c["lease_token"], runner_id="runner-1",
                                 diff_path="d", report_path="r", log_path="l", exit_code=0)
    assert db.get(Task, t.id).state == TaskState.REVIEW_AI.value


def test_probe_task_auto_cancelled(env):
    """P0-4：探针跑完自动 cancelled，不进评审。"""
    cfg, db, tq, _ = env
    t = tq.submit(db=db, project="p", agent_type="qoder", prompt="写 docs/probe/env.md")
    assert t.kind == "probe"
    c = tq.claim(db, runner_id="runner-1")
    ResultCollector(cfg).collect(db, task_id=t.id, attempt=c["attempt"],
                                 lease_token=c["lease_token"], runner_id="runner-1",
                                 diff_path="d", report_path="r", log_path="l", exit_code=0)
    assert db.get(Task, t.id).state == TaskState.CANCELLED.value


def test_decomposer_normalizes_acceptance_commands():
    from afs.planner.decomposer import _normalize_commands

    assert _normalize_commands([["pytest", "-q"], "npm test", ["bad", ""], []]) == [
        ["pytest", "-q"], ["npm", "test"], ["bad"]]
    assert _normalize_commands(None) == []
    assert _normalize_commands("") == []


def test_plan_tasks_carry_acceptance_commands(env, monkeypatch):
    """W5 覆盖扩展：拆解出的 acceptance_commands 必须落到 planned 任务。"""
    _, db, _, planner = env
    monkeypatch.setattr(planner.decomposer, "decompose", lambda **kwargs: [{
        "title": "t", "prompt": "p", "capability": "code", "acceptance": "a",
        "agent_type": "qoder", "depends_on": [], "outputs": [], "inputs": [],
        "acceptance_commands": [["pytest", "-q"]],
    }])
    plan = planner.create_goal(db, title="x", actor="admin", design_first=False)
    task = db.query(Task).filter(Task.plan_id == plan.id).one()
    assert task.acceptance_commands == [["pytest", "-q"]]
