"""计划汇总（v1.1 FR-14.4）：统计 plans.summary 并经 SSE 推送 plan.updated。"""

from __future__ import annotations

from datetime import datetime, timezone

from sqlalchemy import text
from sqlalchemy.orm import Session

from ..common.enums import EventType
from ..scheduler.audit import audit
from ..scheduler.event_broker import FleetEvent, broker


class Reporter:
    def summarize(self, db: Session, plan_id: str, *, actor: str | None = None) -> dict:
        rows = db.execute(text(
            "SELECT state, count(*) FROM tasks WHERE plan_id=:p GROUP BY state"
        ), {"p": plan_id}).fetchall()
        by_state = {r[0]: r[1] for r in rows}
        total = sum(by_state.values())
        done = by_state.get("accepted", 0)
        summary = {
            "progress": round(done / total * 100, 1) if total else 0.0,
            "total": total, "by_state": by_state,
            "risks": [], "blocked": [tid for tid in self._blocked_ids(db, plan_id)],
            "updated_at": datetime.now(timezone.utc).isoformat(),
        }
        db.execute(text("UPDATE plans SET summary=:s, updated_at=now() WHERE id=:p"),
                   {"s": __import__("json").dumps(summary, ensure_ascii=False), "p": plan_id})
        db.commit()
        broker.publish(FleetEvent(
            type=EventType.PLAN_UPDATED.value, ts=summary["updated_at"],
            payload={"plan_id": plan_id, "summary": summary},
        ))
        audit(db, "plan.summarized", actor=actor, target=plan_id, plan_id=plan_id)
        return summary

    @staticmethod
    def _blocked_ids(db: Session, plan_id: str) -> list[str]:
        rows = db.execute(text(
            "SELECT id FROM tasks WHERE plan_id=:p AND state IN ('failed','cancelled')"
        ), {"p": plan_id}).fetchall()
        return [r[0] for r in rows]
