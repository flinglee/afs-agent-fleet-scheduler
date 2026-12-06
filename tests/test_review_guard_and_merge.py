"""P0-6 前置① / P0-7：无 AI verdict 不得 accepted；merge 结果落库且失败可见。"""

from __future__ import annotations

import pytest

from afs.common.enums import TaskState
from afs.common.errors import ConflictError
from afs.common.models import AuditLog, Task
from afs.planner.ai_reviewer import AIReviewer
from afs.scheduler.result_collector import ResultCollector
from afs.scheduler.review import Review
from afs.scheduler.task_queue import TaskQueue


def _to_review_human(cfg, session, *, verdict: bool = True) -> Task:
    """造一条已通过 AI 初审、等待人工终审的业务任务。"""
    tq = TaskQueue(cfg)
    t = tq.submit(db=session, project="p", agent_type="qoder", prompt="实现登录页")
    c = tq.claim(session, runner_id="r1")
    ResultCollector(cfg).collect(
        session, task_id=t.id, attempt=c["attempt"], lease_token=c["lease_token"],
        runner_id="r1", diff_path="d", report_path="r", log_path="l", exit_code=0)
    if verdict:
        AIReviewer(cfg).run(session, session.get(Task, t.id), actor="auto-reviewer")
    session.expire_all()
    return session.get(Task, t.id)


def test_accept_rejected_without_ai_verdict(cfg, session):
    task = _to_review_human(cfg, session, verdict=False)
    assert task.state == TaskState.REVIEW_AI.value
    # 迁到 review_human 但没有 verdict（历史/异常路径），accept 必须被拦
    from afs.scheduler.state_machine import transition_task
    transition_task(session, task.id, TaskState.REVIEW_HUMAN,
                    from_set={TaskState.REVIEW_AI.value})
    with pytest.raises(ConflictError):
        Review(cfg).accept(session, task.id, actor="admin")


def test_accept_without_verdict_allowed_when_guard_disabled(cfg, session):
    cfg.review.require_ai_verdict = False
    task = _to_review_human(cfg, session, verdict=False)
    from afs.scheduler.state_machine import transition_task
    transition_task(session, task.id, TaskState.REVIEW_HUMAN,
                    from_set={TaskState.REVIEW_AI.value})
    accepted = Review(cfg).accept(session, task.id, actor="admin")
    assert accepted.state == TaskState.ACCEPTED.value


def test_merge_failure_is_visible(cfg, session, monkeypatch):
    cfg.slots[0].agent_url = "http://pc-a:8050"
    task = _to_review_human(cfg, session)
    task.slot_id = cfg.slots[0].slot_id
    session.commit()

    def boom(*args, **kwargs):
        raise RuntimeError("connection refused")

    monkeypatch.setattr("httpx.post", boom)
    accepted = Review(cfg).accept(session, task.id, actor="admin")
    assert accepted.state == TaskState.ACCEPTED.value
    assert accepted.merge_state == "failed"
    assert accepted.warning and "基线未落地" in accepted.warning
    assert accepted.merge_detail and "connection refused" in accepted.merge_detail
    actions = [a.action for a in session.query(AuditLog).all()]
    assert "review.merge_failed" in actions


def test_retry_merge_clears_not_landed(cfg, session, monkeypatch):
    cfg.slots[0].agent_url = "http://pc-a:8050"
    task = _to_review_human(cfg, session)
    task.slot_id = cfg.slots[0].slot_id
    session.commit()

    monkeypatch.setattr("httpx.post", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("x")))
    Review(cfg).accept(session, task.id, actor="admin")
    assert session.get(Task, task.id).merge_state == "failed"

    class _Resp:
        status_code = 200

        @staticmethod
        def json():
            return {"ok": True, "committed": True}

    monkeypatch.setattr("httpx.post", lambda *a, **k: _Resp())
    out = Review(cfg).retry_merge(session, task.id, actor="admin")
    assert out["merge_state"] == "merged"
    fresh = session.get(Task, task.id)
    assert fresh.merge_state == "merged"
    assert fresh.warning is None
    actions = [a.action for a in session.query(AuditLog).all()]
    assert "review.merged" in actions


def test_merge_skipped_without_agent_url(cfg, session):
    task = _to_review_human(cfg, session)  # slot 无 agent_url，且无 claimed_by/assigned_runner
    accepted = Review(cfg).accept(session, task.id, actor="admin")
    assert accepted.merge_state == "skipped"
    assert accepted.warning


def test_agent_url_falls_back_to_runner_host(cfg, session):
    """手工派单无 slot_id 时，按执行该任务的 runner 所在机器找本机服务地址。"""
    from afs.common.models import Runner

    cfg.slots[0].agent_url = "http://pc-a:8050"  # slot-01 → PC-A
    task = _to_review_human(cfg, session)
    session.add(Runner(runner_id="r1", hostname="PC-A"))
    task.claimed_by = "r1"
    session.commit()
    assert Review(cfg)._agent_url(session, task) == "http://pc-a:8050"
