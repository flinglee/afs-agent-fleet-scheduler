"""Runner 管理 CRUD（在线状态/revoke/改名/删除）。

Runner 身份登记在 runners 表；在线判定靠 claim 时更新的 last_seen（30s 内为在线）。
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

from fastapi import APIRouter, Depends
from sqlalchemy.orm import Session

from ..common.auth import UserSession
from ..common.errors import ConflictError, ForbiddenError, NotFoundError
from ..common.models import Runner, Task
from ..common.online import is_online
from ..database import get_db
from .deps import current_user, require_supervisor

router = APIRouter(prefix="/api/runner", tags=["runner"])


def _vo(r: Runner, now: datetime) -> dict:
    if r.revoked:
        state = "revoked"
    elif is_online(r.last_seen, now):
        state = "online"
    else:
        state = "offline"
    return {
        "runner_id": r.runner_id, "hostname": r.hostname,
        "label": r.label or r.runner_id, "state": state,
        "revoked": bool(r.revoked),
        "registered_at": r.registered_at.isoformat() if r.registered_at else None,
        "last_seen": r.last_seen.isoformat() if r.last_seen else None,
        "os": r.os, "ip": r.ip, "agent_status": r.agent_status or [],
    }


@router.get("/list")
def list_runners(db: Session = Depends(get_db),
                 user: UserSession = Depends(current_user)) -> list[dict]:
    now = datetime.now(timezone.utc)
    rows = db.query(Runner).order_by(Runner.registered_at.desc()).all()
    return [_vo(r, now) for r in rows]


@router.post("/{runner_id}/revoke")
def revoke_runner(runner_id: str, db: Session = Depends(get_db),
                  user: UserSession = Depends(require_supervisor)) -> dict:
    r = db.get(Runner, runner_id)
    if not r:
        raise NotFoundError(f"runner {runner_id} not found")
    r.revoked = 1
    db.commit()
    return {"runner_id": runner_id, "revoked": True}


@router.post("/{runner_id}/restore")
def restore_runner(runner_id: str, db: Session = Depends(get_db),
                   user: UserSession = Depends(require_supervisor)) -> dict:
    r = db.get(Runner, runner_id)
    if not r:
        raise NotFoundError(f"runner {runner_id} not found")
    r.revoked = 0
    db.commit()
    return {"runner_id": runner_id, "revoked": False}


@router.put("/{runner_id}/rename")
def rename_runner(runner_id: str, body: dict, db: Session = Depends(get_db),
                  user: UserSession = Depends(require_supervisor)) -> dict:
    r = db.get(Runner, runner_id)
    if not r:
        raise NotFoundError(f"runner {runner_id} not found")
    r.label = body.get("label", "")
    db.commit()
    return {"runner_id": runner_id, "label": r.label}


@router.delete("/{runner_id}")
def delete_runner(runner_id: str, db: Session = Depends(get_db),
                  user: UserSession = Depends(require_supervisor)) -> dict:
    r = db.get(Runner, runner_id)
    if not r:
        raise NotFoundError(f"runner {runner_id} not found")
    # 保护：有未完成任务（running/queued 且认领人=该 runner）不允许删除
    active = db.query(Task).filter(
        Task.claimed_by == runner_id, Task.state.in_(["running", "queued"])
    ).count()
    if active:
        raise ConflictError(f"runner {runner_id} has {active} active task(s)")
    db.delete(r)
    db.commit()
    return {"runner_id": runner_id, "deleted": True}


@router.post("/purge-offline")
def purge_offline_runners(body: dict | None = None, db: Session = Depends(get_db),
                          user: UserSession = Depends(require_supervisor)) -> dict:
    """批量删除离线且无活跃任务的 runner（默认超过 5 分钟未见心跳）。"""
    body = body or {}
    minutes = int(body.get("older_than_minutes", 5))
    cutoff = datetime.now(timezone.utc) - timedelta(minutes=minutes)
    rows = db.query(Runner).filter(
        (Runner.last_seen.is_(None)) | (Runner.last_seen < cutoff)
    ).all()
    deleted, skipped = 0, 0
    for r in rows:
        active = db.query(Task).filter(
            Task.claimed_by == r.runner_id, Task.state.in_(["running", "queued"])
        ).count()
        if active:
            skipped += 1
            continue
        db.delete(r)
        deleted += 1
    db.commit()
    return {"deleted": deleted, "skipped_active": skipped}
