"""任务队列：submit / claim / heartbeat / cancel / sweep（详设 §5.3，修复 B-2）。

claim 是纯 PG 单条 UPDATE ... RETURNING（事务内无 SMB I/O，修复 M-1）；
带租约 + attempt fencing，语义 at-least-once + 幂等。
SQLite 仅用于单测降级（无 FOR UPDATE SKIP LOCKED，单线程无并发）
"""

from __future__ import annotations

import uuid
from datetime import datetime, timedelta, timezone

from sqlalchemy import text
from sqlalchemy.orm import Session

from ..common.config import AFSConfig
from ..common.enums import TaskState
from ..common.errors import ConflictError, NotFoundError, StaleLeaseError
from ..common.models import Task
from .audit import audit
from .event_broker import FleetEvent, broker

_CLAIM_COLUMNS = (
    "id, project, agent_type, slot_id, state, prompt, timeout, attempt, "
    "lease_token, base_commit, assigned_runner, claimed_by, source_system, source_id, "
    "kind, acceptance_commands, outputs, inputs, phase"
)


def _now(dialect: str) -> datetime:
    return datetime.now(timezone.utc) if dialect == "postgresql" else datetime.now()


class TaskQueue:
    def __init__(self, cfg: AFSConfig) -> None:
        self.cfg = cfg

    def submit(
        self,
        db: Session,
        *,
        project: str,
        agent_type: str,
        prompt: str,
        task_id: str | None = None,
        slot_id: str | None = None,
        timeout: int | None = None,
        assigned_runner: str | None = None,
        base_commit: str | None = None,
        source_system: str | None = None,
        source_id: str | None = None,
        actor: str | None = None,
        # v1.1 FR-14：三级分工（全 optional，不传即原手工行为）
        plan_id: str | None = None,
        capability: str | None = None,
        acceptance: str | None = None,
        parent_task_id: str | None = None,
        initial_state: str | TaskState = TaskState.QUEUED,
        kind: str | None = None,
        acceptance_commands: list | None = None,
        outputs: list | None = None,
        inputs: list | None = None,
        phase: str | None = None,
        fanout_group: str | None = None,
    ) -> Task:
        """提交任务：只写 PG（queued 或 planned），不抢锁、不执行。

        kind（P0-4）：显式传 biz|probe；不传按 prompt 规则识别（见 common.kind_rules）。
        acceptance_commands（W5）：断言命令，Runner 完成后自动执行并判定。
        outputs（W6）：产出文件清单，派工前做文件级互斥校验。
        """
        state_val = initial_state.value if isinstance(initial_state, TaskState) else str(initial_state)
        from ..common.kind_rules import classify_kind

        task = Task(
            id=task_id or f"task-{uuid.uuid4().hex[:12]}",
            project=project,
            agent_type=agent_type,
            slot_id=slot_id,
            state=state_val,
            prompt=prompt,
            plan_id=plan_id,
            capability=capability,
            acceptance=acceptance,
            parent_task_id=parent_task_id,
            created_by_planner=1 if plan_id else 0,
            timeout=timeout or self.cfg.task_timeout_seconds,
            assigned_runner=assigned_runner,
            base_commit=base_commit,
            source_system=source_system,
            source_id=source_id,
            kind=classify_kind(prompt, kind),
            acceptance_commands=acceptance_commands or None,
            outputs=outputs or None,
            inputs=inputs or None,
            phase=phase or "code",
            fanout_group=fanout_group,
        )
        db.add(task)
        db.commit()
        db.refresh(task)
        broker.publish(FleetEvent(type="task.updated", ts=_now("sqlite").isoformat(), task_id=task.id,
                                  payload={"state": task.state}))
        audit(db, "task.submitted", actor=actor, task_id=task.id, slot_id=slot_id, target=project)
        return task

    def claim(self, db: Session, *, runner_id: str) -> dict | None:
        """原子领取一条 queued 任务，返回含 lease_token/attempt 的 fencing 凭据；无任务返回 None。"""
        dialect = db.get_bind().dialect.name
        now = _now(dialect)
        expires = now + timedelta(minutes=self.cfg.runner.lease_ttl_minutes)
        lease_token = uuid.uuid4().hex

        lock_clause = "FOR UPDATE SKIP LOCKED" if dialect == "postgresql" else ""
        sql = text(f"""
            UPDATE tasks SET state='running', attempt=attempt+1,
                   lease_owner=:runner_id, lease_token=:lease_token,
                   lease_expires_at=:expires, claimed_by=:runner_id, last_heartbeat=:now
             WHERE id = (
                SELECT id FROM tasks
                 WHERE state='queued'
                   AND (assigned_runner IS NULL OR assigned_runner=:runner_id)
                   AND (lease_expires_at IS NULL OR lease_expires_at < :now)
                   /* v1.1 FR-14.5：父任务未 accepted 不得领取 */
                   AND NOT EXISTS (
                       SELECT 1 FROM tasks p
                        WHERE p.id = tasks.parent_task_id
                          AND p.state != 'accepted'
                   )
                 ORDER BY created_at {lock_clause} LIMIT 1
             )
            RETURNING {_CLAIM_COLUMNS}
        """)
        params = {
            "runner_id": runner_id,
            "lease_token": lease_token,
            "expires": expires,
            "now": now,
        }
        row = db.execute(sql, params).fetchone()
        db.commit()
        db.expire_all()  # raw UPDATE 绕过 ORM，过期身份映射使后续 db.get 读回新值
        if row is None:
            return None
        result = dict(row._mapping)
        # JSON 列跨方言差异：PG(JSONB) 返回 list，SQLite 返回 JSON 字符串。
        # 统一在这里解析成 list，避免 Runner 端再做兼容。
        import json as _json

        for key in ("acceptance_commands", "outputs", "inputs"):
            val = result.get(key)
            if isinstance(val, str):
                try:
                    result[key] = _json.loads(val)
                except (ValueError, TypeError):
                    result[key] = None
        broker.publish(FleetEvent(
            type="task.updated", ts=now.isoformat(), task_id=result["id"],
            slot_id=result.get("slot_id"), payload={"state": "running", "claimed_by": runner_id},
        ))
        audit(db, "task.claimed", sub=runner_id, task_id=result["id"], slot_id=result.get("slot_id"))
        return result

    def heartbeat(
        self,
        db: Session,
        *,
        task_id: str,
        runner_id: str,
        attempt: int,
        lease_token: str,
        progress: str | None = None,
    ) -> dict:
        """租约续期；fencing 不匹配（旧 attempt 迟到）→ StaleLeaseError。"""
        task = db.get(Task, task_id)
        if not task:
            raise NotFoundError(f"task {task_id} not found")
        if task.claimed_by != runner_id or task.attempt != attempt or task.lease_token != lease_token:
            raise StaleLeaseError("heartbeat fencing failed", detail={"task_id": task_id})
        dialect = db.get_bind().dialect.name
        now = _now(dialect)
        task.lease_expires_at = now + timedelta(minutes=self.cfg.runner.lease_ttl_minutes)
        task.last_heartbeat = now
        if progress:
            task.note = progress
        db.commit()
        return {"task_id": task_id, "lease_expires_at": task.lease_expires_at.isoformat()}

    def release(self, db: Session, *, task_id: str, runner_id: str,
                attempt: int, lease_token: str, reason: str | None = None) -> Task:
        """Runner 主动放弃租约（如 lock_conflict）：立即 requeue，不等 lease TTL。

        fencing 校验与 heartbeat 一致：只有当前 lease 持有者能 release；
        任务保持 queued 且 attempt 保留（下次 claim 再 +1，旧结果仍被 fencing 拒绝）。
        """
        task = db.get(Task, task_id)
        if not task:
            raise NotFoundError(f"task {task_id} not found")
        if (task.claimed_by != runner_id or task.attempt != attempt
                or task.lease_token != lease_token or task.state != TaskState.RUNNING.value):
            raise StaleLeaseError("release fencing failed", detail={"task_id": task_id})
        from .state_machine import transition_task

        transition_task(db, task_id, TaskState.QUEUED, from_set={TaskState.RUNNING.value})
        task = db.get(Task, task_id)
        task.lease_owner = None
        task.lease_token = None
        task.lease_expires_at = None
        task.claimed_by = None
        db.commit()
        broker.publish(FleetEvent(type="task.updated", ts=_now("sqlite").isoformat(),
                                  task_id=task_id, payload={"state": "queued", "released": True}))
        audit(db, "task.released", sub=runner_id, task_id=task_id, detail=reason or "runner release")
        return task

    def get(self, db: Session, task_id: str) -> Task:
        task = db.get(Task, task_id)
        if not task:
            raise NotFoundError(f"task {task_id} not found")
        return task

    def cancel(self, db: Session, task_id: str, *, actor: str | None = None) -> Task:
        task = self.get(db, task_id)
        cancellable = {
            TaskState.QUEUED.value, TaskState.RUNNING.value, TaskState.PLANNED.value,
            TaskState.REVIEW.value, TaskState.REVIEW_AI.value, TaskState.REVIEW_HUMAN.value,
        }
        if task.state not in cancellable:
            raise ConflictError(f"task {task_id} in state {task.state} cannot be cancelled")
        from .state_machine import transition_task
        transition_task(db, task_id, TaskState.CANCELLED, from_set=cancellable)
        task = self.get(db, task_id)
        task.lease_owner = None
        task.lease_token = None
        task.lease_expires_at = None
        db.commit()
        broker.publish(FleetEvent(type="task.updated", ts=_now("sqlite").isoformat(), task_id=task_id,
                                  payload={"state": "cancelled"}))
        audit(db, "task.cancelled", actor=actor, task_id=task_id)
        return task

    def sweep_expired(self, db: Session) -> list[str]:
        """崩溃恢复：把 running 且租约过期的任务 requeue 回 queued；attempt 保留（旧结果被 fencing 拒）。"""
        dialect = db.get_bind().dialect.name
        now = _now(dialect)
        rows = db.execute(
            text("SELECT id FROM tasks WHERE state='running' AND lease_expires_at < :now"),
            {"now": now},
        ).fetchall()
        ids = [r[0] for r in rows]
        if ids:
            # 逐条按主键 requeue（跨 PG/SQLite，避免 IN :ids 的方言差异）
            db.execute(
                text("""
                    UPDATE tasks SET state='queued', lease_owner=NULL, lease_token=NULL,
                           lease_expires_at=NULL, claimed_by=NULL
                     WHERE state='running' AND lease_expires_at < :now
                """),
                {"now": now},
            )
            db.commit()
            db.expire_all()
            for tid in ids:
                broker.publish(FleetEvent(type="task.updated", ts=now.isoformat(), task_id=tid,
                                          payload={"state": "queued", "requeued": True}))
                audit(db, "task.requeued", task_id=tid, detail="lease expired")
        return ids

    def sweep_offline_runners(self, db: Session, *, offline_seconds: int = 120) -> list[str]:
        """W2：Runner 心跳超时（离线）后，立刻回收其 running 任务，不等 lease TTL。

        lease 默认 15 分钟；Runner 进程被杀后任务会孤儿 15 分钟，用户看到「没进度」。
        这里按 last_seen 判定离线（默认 120s，约为 4 个上报周期，避免误杀刚重启的 Runner），
        把其 running 任务 requeue（attempt 保留，旧回传仍被 fencing 拒绝）。
        """
        from datetime import datetime, timedelta, timezone

        from ..common.models import Runner, Task

        now = datetime.now(timezone.utc)
        cutoff = now - timedelta(seconds=max(30, int(offline_seconds)))
        offline_ids: list[str] = []
        for r in db.query(Runner).filter(Runner.revoked == 0).all():
            seen = r.last_seen
            if seen is not None and seen.tzinfo is None:
                seen = seen.replace(tzinfo=timezone.utc)
            if seen is None or seen < cutoff:
                offline_ids.append(r.runner_id)
        if not offline_ids:
            return []
        rows = db.query(Task).filter(
            Task.state == TaskState.RUNNING.value,
            Task.claimed_by.in_(offline_ids),
        ).all()
        ids = [t.id for t in rows]
        for t in rows:
            offender = t.claimed_by
            t.state = TaskState.QUEUED.value
            t.lease_owner = None
            t.lease_token = None
            t.lease_expires_at = None
            t.claimed_by = None
            t.warning = f"所在 Runner {offender} 离线，任务已自动回收重排"
        db.commit()
        for tid in ids:
            broker.publish(FleetEvent(type="task.updated", ts=now.isoformat(), task_id=tid,
                                      payload={"state": "queued", "requeued": True,
                                               "reason": "runner_offline"}))
            audit(db, "task.requeued", task_id=tid, detail="runner offline")
        return ids
