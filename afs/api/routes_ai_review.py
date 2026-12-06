"""AI 初审路由（v1.1 FR-14.3，prefix /api/review-ai）。

鉴权框架（FR-14.9）：读 supervisor；run/override 写操作 require_supervisor + audit。
override 记操作者与前后值（FR-14.9 / SDD §19.5），ai_review 保留原 AI verdict。
"""

from __future__ import annotations

from fastapi import APIRouter, Depends
from pydantic import BaseModel
from sqlalchemy.orm import Session

from ..common.auth import UserSession
from ..common.enums import TaskState
from ..common.errors import ConflictError, NotFoundError
from ..common.models import Task
from ..database import get_db
from ..scheduler.audit import audit
from ..scheduler.state_machine import transition_task
from .deps import get_state, require_supervisor

router = APIRouter(prefix="/api/review-ai", tags=["review-ai"])


class RunIn(BaseModel):
    task_id: str


class OverrideIn(BaseModel):
    task_id: str
    verdict: str  # pass|reject
    note: str = ""


@router.get("/list")
def ai_review_list(db: Session = Depends(get_db),
                   user: UserSession = Depends(require_supervisor)) -> list[dict]:
    rows = db.query(Task).filter(Task.state == TaskState.REVIEW_AI.value).all()
    return [{"id": t.id, "task_id": t.id, "plan_id": t.plan_id, "ai_review": t.ai_review,
             "acceptance": t.acceptance} for t in rows]


@router.post("/run")
def ai_review_run(body: RunIn, db: Session = Depends(get_db),
                  user: UserSession = Depends(require_supervisor)) -> dict:
    return get_state().planner.run_ai_review(db, body.task_id, actor=user.user)


@router.post("/override")
def override(body: OverrideIn, db: Session = Depends(get_db),
             user: UserSession = Depends(require_supervisor)) -> dict:
    task = db.get(Task, body.task_id)
    if not task:
        raise NotFoundError(f"task {body.task_id} not found")
    if task.state not in (TaskState.REVIEW_AI.value, TaskState.REVIEW_HUMAN.value):
        raise ConflictError(f"task {body.task_id} not in AI/human review")
    prev = dict(task.ai_review or {})
    verdict = "pass" if body.verdict.lower() in ("pass", "ok", "通过") else "reject"
    merged = dict(prev)
    merged.update({
        "verdict": verdict, "override_by": user.user,
        "override_at": __import__("datetime").datetime.now(__import__("datetime").timezone.utc).isoformat(),
        "override_basis": body.note, "original_verdict": prev.get("verdict"),
    })
    target = TaskState.REVIEW_HUMAN if verdict == "pass" else TaskState.REJECTED
    transition_task(db, task.id, target,
                    from_set={TaskState.REVIEW_AI.value, TaskState.REVIEW_HUMAN.value})
    task = db.get(Task, task.id)
    task.ai_review = merged
    db.commit()
    audit(db, "ai_review.override", actor=user.user, task_id=task.id,
          plan_id=task.plan_id, detail=f"{prev.get('verdict')}->{verdict}: {body.note[:120]}")
    return {"task_id": task.id, "ai_review": merged, "state": task.state}
