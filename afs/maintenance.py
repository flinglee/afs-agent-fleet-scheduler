"""运维数据修整（续 68）：历史评审积压清理、历史 failed 归因补齐。

两个动作都可先用 `--apply` 之外的默认（预览）确认影响面，再执行：
  afsctl cleanup-reviews      # 预览
  afsctl cleanup-reviews --apply
  afsctl backfill-failures    # 预览
  afsctl backfill-failures --apply
"""

from __future__ import annotations

from sqlalchemy.orm import Session

from .common.failure import build_attribution, summarize
from .common.kind_rules import BIZ, PROBE
from .common.models import Task, TaskResult

REVIEW_STATES = {"review", "review_ai", "review_human"}
CLEANUP_NOTE = "历史遗留清理：测试轮次任务，未采纳/未合并（maintenance）"


def cleanup_stale_reviews(db: Session, cfg, *, apply: bool = False,
                          actor: str = "maintenance:reviews") -> dict:
    """清空历史遗留的评审积压。

    - probe：取消（探针不进入交付口径）；
    - biz：处于人工评审（review/review_human）→ 驳回并写明清理原因；
      review_ai 阶段没有人工驳回动作，按撤回取消。
    """
    rows = (db.query(Task).filter(Task.state.in_(REVIEW_STATES))
              .order_by(Task.created_at).all())
    cancel_ids, reject_ids = [], []
    for task in rows:
        if (getattr(task, "kind", None) or BIZ) == PROBE:
            cancel_ids.append(task.id)
        elif task.state in ("review", "review_human"):
            reject_ids.append(task.id)
        else:
            cancel_ids.append(task.id)

    plan = {
        "dry_run": not apply, "total": len(rows),
        "cancel": cancel_ids, "reject": reject_ids,
    }
    if not apply:
        return plan

    from .scheduler.review import Review
    from .scheduler.task_queue import TaskQueue

    tq, review = TaskQueue(cfg), Review(cfg)
    done, failed = [], []
    for task_id in cancel_ids:
        try:
            tq.cancel(db, task_id, actor=actor)
            done.append({"id": task_id, "action": "cancel"})
        except Exception as exc:  # noqa: BLE001 — 单条失败不阻断其余清理
            db.rollback()
            failed.append({"id": task_id, "action": "cancel", "error": str(exc)[:200]})
    for task_id in reject_ids:
        try:
            review.reject(db, task_id, note=CLEANUP_NOTE, actor=actor)
            done.append({"id": task_id, "action": "reject"})
        except Exception as exc:  # noqa: BLE001
            db.rollback()
            failed.append({"id": task_id, "action": "reject", "error": str(exc)[:200]})
    return {**plan, "dry_run": False, "done": done, "failed": failed}


def backfill_failure_attribution(db: Session, *, apply: bool = False) -> dict:
    """给历史 failed 任务补齐 failure_attribution 与 note（新任务已由 collector 写入）。"""
    # 注意：JSON 列在 SQLite/PG 下可能把 None 存成 JSON null，`IS NULL` 会漏；
    # failed 总量很小，直接按 Python 值过滤最稳。
    rows = [t for t in db.query(Task).filter(Task.state == "failed")
              .order_by(Task.created_at).all() if not t.failure_attribution]
    items = []
    for task in rows:
        result = (db.query(TaskResult)
                    .filter(TaskResult.task_id == task.id)
                    .order_by(TaskResult.attempt.desc()).first())
        exit_code = result.exit_code if result else task.exit_code
        stderr = (result.stderr_tail if result else None) or ""
        report = (result.report_content if result else None) or task.report_content or ""
        if exit_code is None:
            # 无结果回传：不臆造分类，标 unknown 以免污染归因统计
            attribution = {"exit_class": "unknown", "exit_code": None,
                           "stderr_tail": "", "self_report": report[:1000]}
        else:
            attribution = build_attribution(exit_code=exit_code, stderr=stderr,
                                            self_report=report)
        items.append({"task": task, "attribution": attribution})

    plan = {
        "dry_run": not apply, "total": len(items),
        "preview": [{"id": it["task"].id,
                     "exit_class": it["attribution"].get("exit_class")}
                    for it in items],
    }
    if not apply:
        return plan

    for item in items:
        task, attribution = item["task"], item["attribution"]
        task.failure_attribution = attribution
        if not (task.note or "").strip():
            task.note = summarize(attribution) or f"[{attribution.get('exit_class')}]"
    db.commit()
    return {**plan, "dry_run": False, "updated": len(items)}
