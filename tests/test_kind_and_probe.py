"""P0-4：任务类型判定（规则 + 显式）与探针自动 cancelled、看板只统计业务任务。"""

from __future__ import annotations

from afs.common.enums import TaskState
from afs.common.kind_rules import BIZ, PROBE, classify_kind
from afs.scheduler.result_collector import ResultCollector
from afs.scheduler.task_queue import TaskQueue


def test_classify_kind_rules_and_explicit():
    assert classify_kind("写 docs/probe/env.md") == PROBE
    assert classify_kind("CHAIN-A 追加一行") == PROBE
    assert classify_kind("300 行压测") == PROBE
    assert classify_kind("探针任务：验证 doubao 是否可用") == PROBE
    assert classify_kind("实现登录页") == BIZ
    # 显式参数优先于规则
    assert classify_kind("实现登录页", explicit="probe") == PROBE
    assert classify_kind("写 docs/probe/env.md", explicit="biz") == BIZ


def test_probe_task_auto_cancelled(cfg, session):
    tq = TaskQueue(cfg)
    rc = ResultCollector(cfg)
    t = tq.submit(db=session, project="p", agent_type="qoder", prompt="写 docs/probe/env.md")
    assert t.kind == PROBE
    c = tq.claim(session, runner_id="r1")
    rc.collect(session, task_id=t.id, attempt=c["attempt"], lease_token=c["lease_token"],
               runner_id="r1", diff_path="d", report_path="r", log_path="l", exit_code=0)
    session.refresh(t)
    assert t.state == TaskState.CANCELLED.value
    assert t.merge_state == "not_required"


def test_biz_task_goes_to_ai_review(cfg, session):
    """P0-6 前置①：手工任务（plan_id 为空）也必须进 AI 初审。"""
    tq = TaskQueue(cfg)
    rc = ResultCollector(cfg)
    t = tq.submit(db=session, project="p", agent_type="qoder", prompt="实现登录页")
    assert t.kind == BIZ
    c = tq.claim(session, runner_id="r1")
    rc.collect(session, task_id=t.id, attempt=c["attempt"], lease_token=c["lease_token"],
               runner_id="r1", diff_path="d", report_path="r", log_path="l", exit_code=0)
    session.refresh(t)
    assert t.state == TaskState.REVIEW_AI.value
    assert t.merge_state == "pending"


def test_dashboard_counts_biz_only(cfg, session):
    from afs.api.routes_dashboard import dashboard_overview

    tq = TaskQueue(cfg)
    tq.submit(db=session, project="p", agent_type="qoder", prompt="业务任务 A")
    tq.submit(db=session, project="p", agent_type="qoder", prompt="写 docs/probe/x.md")
    data = dashboard_overview(db=session, _user=None)
    assert data["total"] == 1
    assert data["probe"]["total"] == 1
    assert data["ai_coverage"]["biz_total"] == 1
