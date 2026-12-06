"""记忆层路由（v0.3，阶段 1 降级桩）。"""

from __future__ import annotations

from fastapi import APIRouter, Depends
from sqlalchemy.orm import Session

from ..common.auth import UserSession, assert_owned_or_forbidden
from ..database import get_db
from .deps import current_user, get_state

router = APIRouter(tags=["memory"])


@router.get("/api/memory/status")
def memory_status(user: UserSession = Depends(current_user)) -> dict:
    return get_state().memorix.health()


@router.get("/api/task/{task_id}/memory-refs")
def memory_refs(task_id: str, db: Session = Depends(get_db),
                user: UserSession = Depends(current_user)) -> list[dict]:
    t = get_state().task_queue.get(db, task_id)
    assert_owned_or_forbidden(user, owner=t.claimed_by, task_id=task_id)
    refs = t.memory_refs or []
    out = []
    for i, r in enumerate(refs):
        out.append({
            "id": r.get("id", f"ref-{i}"),
            "task_id": task_id,
            "kind": r.get("kind", "observation"),
            "ref": r.get("ref", ""),
            "summary": r.get("summary", ""),
            "created_at": r.get("created_at"),
        })
    return out
