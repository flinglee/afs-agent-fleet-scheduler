"""P1 剩余项：设计冻结、设计闸门、二次拆解、inputs 契约、禁平铺派工。"""

from __future__ import annotations

import json

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from afs.common.config import AFSConfig, SlotConfig
from afs.common.enums import TaskState
from afs.common.errors import ConflictError
from afs.common.models import Base, Plan, Task, TaskResult
from afs.planner.ai_reviewer import AIReviewer
from afs.planner.decomposer import Decomposer
from afs.planner.dispatcher import Dispatcher
from afs.planner.reporter import Reporter
from afs.planner.service import PlannerService
from afs.scheduler.slot_manager import SlotManager
from afs.scheduler.task_queue import TaskQueue


@pytest.fixture
def env(monkeypatch):
    cfg = AFSConfig(slots=[SlotConfig("slot-01", "PC-A", caps=["code", "doc"])])
    engine = create_engine("sqlite:///:memory:", connect_args={"check_same_thread": False})
    Base.metadata.create_all(engine)
    db = sessionmaker(bind=engine)()
    tq = TaskQueue(cfg)
    planner = PlannerService(
        task_queue=tq, slot_manager=SlotManager(cfg), decomposer=Decomposer(cfg),
        dispatcher=Dispatcher(tq), ai_reviewer=AIReviewer(cfg), reporter=Reporter(),
    )
    # 测试不依赖真实 Runner：仓库感知返回空
    monkeypatch.setattr(planner, "_runner_repo_tree", lambda **k: {})
    return cfg, db, tq, planner


def _design_task(db, planner, cfg, title="实现登录页"):
    plan = planner.create_goal(db, title=title, actor="admin")
    design = db.get(Task, plan.design_task_id)
    return plan, design


def test_design_first_creates_only_design_task(env):
    cfg, db, tq, planner = env
    plan = planner.create_goal(db, title="实现登录页", actor="admin")
    tasks = db.query(Task).filter(Task.plan_id == plan.id).all()
    assert len(tasks) == 1
    assert tasks[0].phase == "design"
    assert tasks[0].outputs == [f"docs/design/{plan.id}.md"]
    assert plan.state == "designing"
    assert plan.design_task_id == tasks[0].id


def test_design_first_can_be_disabled(env):
    cfg, db, tq, planner = env
    plan = planner.create_goal(db, title="实现登录页", actor="admin", design_first=False)
    tasks = db.query(Task).filter(Task.plan_id == plan.id).all()
    assert all(t.phase == "code" for t in tasks)
    assert plan.state == "draft"
    assert plan.design_task_id is None


def test_dispatch_blocked_before_design_approved(env):
    cfg, db, tq, planner = env
    plan, design = _design_task(db, planner, cfg)
    # 手工造一条未批准的编码任务，派工必须被设计闸门拦下
    tq.submit(db=db, project="default", agent_type="qoder", prompt="写代码",
              plan_id=plan.id, initial_state=TaskState.PLANNED, phase="code")
    with pytest.raises(ConflictError):
        planner.dispatch(db, plan.id, actor="admin")


def test_dispatch_design_task_allowed(env):
    cfg, db, tq, planner = env
    plan, design = _design_task(db, planner, cfg)
    out = planner.dispatch(db, plan.id, actor="admin")
    assert design.id in out["submitted"]


def test_on_design_merged_creates_code_tasks(env, monkeypatch):
    cfg, db, tq, planner = env
    plan, design = _design_task(db, planner, cfg)
    # 设计任务已采纳并合入主仓，且有交付物清单
    design.state = TaskState.ACCEPTED.value
    design.merge_state = "merged"
    db.add(TaskResult(task_id=design.id, attempt=1, exit_code=0,
                      deliverables=json.dumps({"files": [f"docs/design/{plan.id}.md"]})))
    db.commit()
    # 网关拆解 stub：返回一码一测
    monkeypatch.setattr(planner.decomposer, "decompose", lambda **k: [
        {"title": "实现接口", "prompt": "先读设计再实现", "capability": "code",
         "acceptance": "- [x] 接口可用", "agent_type": "qoder", "depends_on": [],
         "outputs": ["backend/api.py"], "inputs": []},
        {"title": "补测试", "prompt": "写测试", "capability": "test",
         "acceptance": "- [x] 测试通过", "agent_type": "qoder", "depends_on": [0],
         "outputs": ["backend/test_api.py"], "inputs": ["backend/api.py"]},
    ])
    out = planner.on_design_merged(db, design)
    assert len(out["created"]) == 2
    fresh = db.get(Plan, plan.id)
    assert fresh.design_approved == 1
    assert fresh.state == "draft"
    codes = db.query(Task).filter(Task.plan_id == plan.id, Task.phase == "code").all()
    assert len(codes) == 2
    # 第一条编码任务的 parent 是设计任务（依赖闸门放行）
    assert codes[0].parent_task_id == design.id


def test_decompose_code_requires_merged_design(env):
    cfg, db, tq, planner = env
    plan, design = _design_task(db, planner, cfg)
    design.state = TaskState.ACCEPTED.value
    design.merge_state = "failed"
    db.commit()
    with pytest.raises(ConflictError):
        planner.decompose_code(db, plan.id, actor="admin")


def test_inputs_contract_rejects_broken_dependency(env):
    cfg, db, tq, planner = env
    plan = Plan(id="plan-i", title="t", state="draft")
    db.add(plan)
    db.add(Task(id="i1", project="p", agent_type="qoder", prompt="a",
                state=TaskState.PLANNED.value, plan_id="plan-i",
                outputs=["a.py"], inputs=["never_produced.py"]))
    db.commit()
    with pytest.raises(ConflictError):
        planner._check_inputs_contract(db, "plan-i")


def test_inputs_contract_passes_for_produced_or_existing(env, monkeypatch):
    cfg, db, tq, planner = env
    monkeypatch.setattr(planner, "_repo_tree", lambda limit=400: ["existing.py"])
    plan = Plan(id="plan-j", title="t", state="draft")
    db.add(plan)
    db.add(Task(id="j1", project="p", agent_type="qoder", prompt="a",
                state=TaskState.PLANNED.value, plan_id="plan-j", outputs=["a.py"], inputs=[]))
    db.add(Task(id="j2", project="p", agent_type="qoder", prompt="b",
                state=TaskState.PLANNED.value, plan_id="plan-j", parent_task_id="j1",
                outputs=["b.py"], inputs=["a.py", "existing.py"]))
    db.commit()
    planner._check_inputs_contract(db, "plan-j")  # 不抛


def test_require_plan_dispatch_blocks_flat_batch(cfg, session, client):
    cfg.planner.require_plan_dispatch = True
    token = client.post("/api/auth/login", json={"user": "admin", "password": "pwd"}).json()["token"]
    r = client.post("/api/task/submit", headers={"Authorization": f"Bearer {token}"}, json={
        "project": "p", "agent_type": "qoder", "prompt": "批量", "fanout": 3,
    })
    assert r.status_code == 409
    # 单条仍放行
    r2 = client.post("/api/task/submit", headers={"Authorization": f"Bearer {token}"}, json={
        "project": "p", "agent_type": "qoder", "prompt": "单条", "fanout": 1,
    })
    assert r2.status_code == 200
