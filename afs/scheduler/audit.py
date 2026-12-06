"""审计日志写入（统一入口，详设 §5.1.1 / §5.8 / M-6）。"""

from __future__ import annotations

from sqlalchemy.orm import Session

from ..common.models import AuditLog


def audit(
    db: Session,
    action: str,
    *,
    actor: str | None = None,
    target: str | None = None,
    detail: str | None = None,
    lock_layer: str | None = None,
    sub: str | None = None,
    jti: str | None = None,
    kid: str | None = None,
    host: str | None = None,
    src_ip: str | None = None,
    task_id: str | None = None,
    slot_id: str | None = None,
    plan_id: str | None = None,  # v1.1 FR-14.9
) -> None:
    row = AuditLog(
        actor=actor, action=action, target=target, detail=detail, lock_layer=lock_layer,
        sub=sub, jti=jti, kid=kid, host=host, src_ip=src_ip, task_id=task_id, slot_id=slot_id,
        plan_id=plan_id,
    )
    db.add(row)
    db.commit()
