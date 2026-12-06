"""任务来源同步服务（详设 §15）：外部工作包 → AFS tasks，按 (source_system, source_id) 幂等。"""

from __future__ import annotations

from sqlalchemy import text
from sqlalchemy.orm import Session

from ..common.models import Task
from .audit import audit
from .event_broker import FleetEvent, broker


class SourceSync:
    def sync(self, db: Session, source, *, actor: str | None = None) -> dict:
        items = source.fetch_work_items()
        created, updated, skipped = 0, 0, 0
        for item in items:
            kwargs = source.to_task_kwargs(item)
            existing = db.execute(
                text("SELECT id, state FROM tasks WHERE source_system=:s AND source_id=:i LIMIT 1"),
                {"s": item.source_system, "i": item.source_id},
            ).fetchone()
            if existing:
                # 已存在：阶段 1 只跳过（不覆盖 agent 已有进度）；字段更新留 P2
                skipped += 1
                continue
            t = Task(
                id=kwargs["task_id"],
                project=kwargs["project"],
                agent_type=kwargs["agent_type"],
                prompt=kwargs["prompt"],
                state="queued",
                timeout=1800,
                source_system=item.source_system,
                source_id=item.source_id,
                note=f"src: {item.url}" if item.url else None,
            )
            db.add(t)
            created += 1
            broker.publish(FleetEvent(
                type="task.updated", ts="", task_id=t.id,
                payload={"state": "queued", "source": item.source_system},
            ))
        db.commit()
        audit(db, "integration.synced", actor=actor, target=source.name,
              detail=f"created={created} updated={updated} skipped={skipped}")
        return {"source": source.name, "created": created, "updated": updated,
                "skipped": skipped, "total": len(items)}
