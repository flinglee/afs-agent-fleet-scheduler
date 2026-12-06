"""续 68：历史 review 积压清理 + 历史 failed 归因补齐。"""

from __future__ import annotations

from afs.common.models import AuditLog, Task, TaskResult
from afs.maintenance import backfill_failure_attribution, cleanup_stale_reviews


def _task(session, task_id, state, kind="biz"):
    task = Task(id=task_id, project="p", agent_type="qoder", prompt="x",
                state=state, kind=kind)
    session.add(task)
    session.commit()
    return task


def test_cleanup_preview_does_not_change(cfg, session):
    _task(session, "t-probe", "review", "probe")
    _task(session, "t-biz", "review_human", "biz")
    out = cleanup_stale_reviews(session, cfg)
    assert out["dry_run"] is True and out["total"] == 2
    assert out["cancel"] == ["t-probe"] and out["reject"] == ["t-biz"]
    assert session.get(Task, "t-probe").state == "review"
    assert session.get(Task, "t-biz").state == "review_human"


def test_cleanup_applies_cancel_and_reject(cfg, session):
    _task(session, "t-probe", "review", "probe")
    _task(session, "t-biz", "review", "biz")
    _task(session, "t-biz-human", "review_human", "biz")
    _task(session, "t-biz-ai", "review_ai", "biz")

    out = cleanup_stale_reviews(session, cfg, apply=True)
    assert out["dry_run"] is False and not out["failed"]
    assert session.get(Task, "t-probe").state == "cancelled"
    assert session.get(Task, "t-biz").state == "rejected"
    assert session.get(Task, "t-biz-human").state == "rejected"
    assert session.get(Task, "t-biz-ai").state == "cancelled"

    actions = {row.action for row in session.query(AuditLog).all()}
    assert {"task.cancelled", "review.rejected"} <= actions


def test_legacy_review_task_can_be_cancelled(cfg, session):
    from afs.scheduler.task_queue import TaskQueue

    _task(session, "t-legacy", "review", "biz")
    TaskQueue(cfg).cancel(session, "t-legacy", actor="test")
    assert session.get(Task, "t-legacy").state == "cancelled"


def test_backfill_failure_attribution(cfg, session):
    cases = {"f-auth": 127, "f-timeout": -9, "f-killed": 130, "f-crash": 1}
    for task_id, exit_code in cases.items():
        _task(session, task_id, "failed")
        session.add(TaskResult(task_id=task_id, attempt=1, exit_code=exit_code,
                               stderr_tail="", report_content="agent report"))
    _task(session, "f-empty", "failed")
    session.commit()

    preview = backfill_failure_attribution(session)
    assert preview["dry_run"] is True and preview["total"] == 5
    assert session.get(Task, "f-auth").failure_attribution is None

    out = backfill_failure_attribution(session, apply=True)
    assert out["dry_run"] is False and out["updated"] == 5
    got = {t.id: t.failure_attribution["exit_class"] for t in session.query(Task).all()}
    assert got == {"f-auth": "auth", "f-timeout": "timeout", "f-killed": "killed",
                   "f-crash": "cli_crash", "f-empty": "unknown"}
    assert session.get(Task, "f-auth").note.startswith("[auth]")
    assert session.get(Task, "f-crash").failure_attribution["self_report"] == "agent report"

    # 幂等：已归因的不重复写
    assert backfill_failure_attribution(session, apply=True)["updated"] == 0
