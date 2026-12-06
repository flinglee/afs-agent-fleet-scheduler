"""工位状态机（详设 §5.2）。非法跃迁抛 InvalidTransition 并写审计。"""

from __future__ import annotations

from datetime import datetime, timezone

from sqlalchemy.orm import Session

from ..common.config import AFSConfig
from ..common.enums import EventType, SlotState
from ..common.errors import InvalidTransition
from .audit import audit
from .event_broker import FleetEvent, broker

TRANSITIONS: dict[SlotState, set[SlotState]] = {
    SlotState.IDLE: {SlotState.RUNNING, SlotState.OFFLINE},
    SlotState.RUNNING: {SlotState.REVIEW, SlotState.FAILED, SlotState.IDLE, SlotState.OFFLINE},
    SlotState.REVIEW: {SlotState.ACCEPTED, SlotState.REJECTED, SlotState.IDLE},
    SlotState.FAILED: {SlotState.IDLE, SlotState.OFFLINE},
    SlotState.REJECTED: {SlotState.IDLE, SlotState.RUNNING},
    SlotState.ACCEPTED: {SlotState.IDLE},
    SlotState.OFFLINE: {SlotState.IDLE},
}


class SlotManager:
    """工位运行时状态保存在内存（阶段 1，与 config.slots 对应）；持久化任务态在 PG。"""

    def __init__(self, cfg: AFSConfig) -> None:
        self.cfg = cfg
        self._states: dict[str, SlotState] = {s.slot_id: SlotState.IDLE for s in cfg.slots}
        self._task_ids: dict[str, str | None] = {s.slot_id: None for s in cfg.slots}
        # 派单开关的运行时覆盖（页面切换后立即生效，重启回 config 默认）
        self._enabled_override: dict[str, bool] = {}
        # 轮转计数器：同类 agent 的多个启用 slot 之间轮流派单
        self._rr_counter: dict[str, int] = {}

    def list_slots(self, db=None) -> list[dict]:
        """工位列表：config.yaml 静态工位 + PG 动态工位（v1.1 §19.2）。db 为空时只列静态。"""
        rows = [
            {
                "slot_id": s.slot_id,
                "runner_host": s.runner_host,
                "state": self._states.get(s.slot_id, SlotState.OFFLINE).value,
                "task_id": self._task_ids.get(s.slot_id),
                "caps": s.caps, "group": s.group,
                "agent_type": getattr(s, "agent_type", None),
                "label": s.label or s.slot_id, "dynamic": False,
                "enabled": self._enabled_override.get(s.slot_id, getattr(s, "enabled", True)),
                "agent_status": [], "runner_id": None, "agent_url": s.agent_url,
                "runner_online": False, "runner_last_seen": None,
            }
            for s in self.cfg.slots
        ]
        if db is not None:
            from ..common.models import Slot as SlotRow, Runner
            from ..common.online import _aware, is_online
            # 按 hostname 汇总各机器的 agent 登录态与在线状态（经控制面，不依赖浏览器直连本机）
            host_agents: dict[str, list[dict]] = {}
            host_seen: dict[str, object] = {}
            host_runner: dict[str, str] = {}
            for r in db.query(Runner).all():
                # 同 hostname 多 runner 记录时取 last_seen 最新的一条（避免旧记录覆盖）
                seen = _aware(r.last_seen)
                prev = host_seen.get(r.hostname)
                if r.hostname not in host_seen or (seen is not None and (prev is None or seen > prev)):
                    host_seen[r.hostname] = seen
                    host_agents[r.hostname] = r.agent_status or []
                    host_runner[r.hostname] = r.runner_id
            # W1：工位状态/占用任务从 tasks 表实时派生（内存态 _states 不随调度链路更新，
            # 曾导致 8 席恒 idle、task_id 恒 null，与真实任务脱节）。
            live = self._live_task_by_slot(db)
            for row in rows:
                row["agent_status"] = host_agents.get(row["runner_host"], [])
                seen = host_seen.get(row["runner_host"])
                row["runner_last_seen"] = seen.isoformat() if seen else None
                row["runner_online"] = is_online(seen)
                row["runner_id"] = host_runner.get(row["runner_host"])
                self._apply_live_state(row, live.get(row["slot_id"]), row["runner_online"])
            for row in db.query(SlotRow).order_by(SlotRow.created_at).all():
                seen = host_seen.get(row.runner_host)
                item = {
                    "slot_id": row.slot_id, "runner_host": row.runner_host,
                    "state": self._states.get(row.slot_id, SlotState.OFFLINE).value,
                    "task_id": self._task_ids.get(row.slot_id),
                    "caps": row.caps or [], "group": row.group,
                    "agent_type": row.agent_type,
                    "label": row.label or row.slot_id, "dynamic": True,
                    "enabled": self._enabled_override.get(row.slot_id, getattr(row, "enabled", True)),
                    "agent_status": host_agents.get(row.runner_host, []),
                    "runner_id": host_runner.get(row.runner_host),
                    "agent_url": row.agent_url,
                    "runner_online": is_online(seen),
                    "runner_last_seen": seen.isoformat() if seen else None,
                }
                self._apply_live_state(item, live.get(row.slot_id), item["runner_online"])
                rows.append(item)
                # 动态工位也在内存态注册，供 transition 使用
                self._states.setdefault(row.slot_id, SlotState.OFFLINE)
                self._task_ids.setdefault(row.slot_id, None)
        return rows

    @staticmethod
    def _live_task_by_slot(db) -> dict[str, tuple[str, str]]:
        """slot_id → (最新活跃任务 id, 其状态)，只取进行中/待评审的任务。"""
        from sqlalchemy import text

        rows = db.execute(text(
            "SELECT slot_id, id, state FROM tasks "
            "WHERE slot_id IS NOT NULL AND state IN "
            "('queued','running','review','review_ai','review_human') "
            "ORDER BY created_at DESC"
        )).fetchall()
        out: dict[str, tuple[str, str]] = {}
        for slot_id, tid, state in rows:
            out.setdefault(slot_id, (tid, state))
        return out

    @staticmethod
    def _apply_live_state(row: dict, live: tuple[str, str] | None, online: bool) -> None:
        """把 DB 里的真实任务态映射到工位卡：running→running、待审→review、其余 idle。

        Runner 离线优先显示 offline（此时若仍有 running 任务，说明是孤儿，需要人工/兜底处理）。
        """
        if not online:
            row["state"] = SlotState.OFFLINE.value
            row["task_id"] = live[0] if live and live[1] == "running" else None
            return
        if not live:
            row["state"] = SlotState.IDLE.value
            row["task_id"] = None
            return
        tid, task_state = live
        if task_state == "running":
            row["state"] = SlotState.RUNNING.value
            row["task_id"] = tid
        elif task_state in ("review", "review_ai", "review_human"):
            row["state"] = SlotState.REVIEW.value
            row["task_id"] = tid
        else:  # queued：尚未占用工位
            row["state"] = SlotState.IDLE.value
            row["task_id"] = None

    # ---------- 动态工位 CRUD（Web 面板） ----------
    def create_slot(self, db, *, slot_id: str, runner_host: str = "unassigned",
                    caps: list[str] | None = None, group: str = "default",
                    agent_type: str | None = None, label: str | None = None,
                    agent_url: str | None = None, actor: str | None = None) -> dict:
        from ..common.errors import ConflictError, ValidationError
        from ..common.models import Slot as SlotRow
        if not slot_id or not slot_id.strip():
            raise ValidationError("slot_id required")
        if any(s.slot_id == slot_id for s in self.cfg.slots) or db.get(SlotRow, slot_id):
            raise ConflictError(f"slot {slot_id} already exists")
        row = SlotRow(slot_id=slot_id.strip(), runner_host=runner_host,
                      caps=caps or [], group=group, agent_type=agent_type, label=label,
                      agent_url=agent_url)
        db.add(row); db.commit()
        self._states[row.slot_id] = SlotState.OFFLINE
        self._task_ids[row.slot_id] = None
        audit(db, "slot.created", actor=actor, target=row.slot_id, detail=f"host={runner_host}")
        return {"slot_id": row.slot_id, "created": True}

    def rename_slot(self, db, *, slot_id: str, label: str, actor: str | None = None) -> dict:
        from ..common.errors import NotFoundError
        from ..common.models import Slot as SlotRow
        row = db.get(SlotRow, slot_id)
        if not row:
            # 静态工位不允许改名（避免与 yaml 漂移）
            if any(s.slot_id == slot_id for s in self.cfg.slots):
                raise NotFoundError("static slot cannot be renamed (edit config.yaml)")
            raise NotFoundError(f"slot {slot_id} not found")
        row.label = label
        db.commit()
        audit(db, "slot.renamed", actor=actor, target=slot_id, detail=label[:100])
        return {"slot_id": slot_id, "label": label}

    def pick_for_dispatch(self, agent_type: str | None, capability: str | None,
                          db=None) -> dict | None:
        """派单选 slot：只考虑启用的；同类 agent 轮转；再按 capability 兜底。"""
        slots = self.list_slots(db)
        enabled = [s for s in slots if s.get("enabled", True)]
        if not enabled:
            return None
        if agent_type:
            cand = [s for s in enabled if s.get("agent_type") == agent_type]
            if cand:
                n = self._rr_counter.get(agent_type, 0)
                chosen = cand[n % len(cand)]
                self._rr_counter[agent_type] = n + 1
                return chosen
        if capability:
            for s in enabled:
                if capability in (s.get("caps") or []):
                    return s
        return enabled[0]

    def set_enabled(self, db, *, slot_id: str, enabled: bool, actor: str | None = None) -> dict:
        """派单开关：禁用没额度的 slot（静态/动态都支持，运行时覆盖）。"""
        from ..common.errors import NotFoundError
        known = any(s.slot_id == slot_id for s in self.cfg.slots)
        row = db.get(__import__("afs.common.models", fromlist=["Slot"]).Slot, slot_id) if db else None
        if not known and not row:
            raise NotFoundError(f"slot {slot_id} not found")
        if row:
            row.enabled = enabled
            db.commit()
        self._enabled_override[slot_id] = enabled
        audit(db, "slot.enabled", actor=actor, target=slot_id, detail=str(enabled))
        return {"slot_id": slot_id, "enabled": enabled}

    def delete_slot(self, db, *, slot_id: str, actor: str | None = None) -> dict:
        from ..common.errors import NotFoundError
        from ..common.models import Slot as SlotRow
        row = db.get(SlotRow, slot_id)
        if not row:
            raise NotFoundError(f"dynamic slot {slot_id} not found (static slots are read-only)")
        if self._task_ids.get(slot_id):
            from ..common.errors import ConflictError
            raise ConflictError(f"slot {slot_id} is running a task")
        db.delete(row); db.commit()
        self._states.pop(slot_id, None); self._task_ids.pop(slot_id, None)
        audit(db, "slot.deleted", actor=actor, target=slot_id)
        return {"slot_id": slot_id, "deleted": True}

    def transition(self, db: Session, slot_id: str, to: SlotState, *, task_id: str | None = None,
                   actor: str | None = None) -> None:
        cur = self._states.get(slot_id)
        if cur is None:
            raise InvalidTransition(f"unknown slot {slot_id}")
        if to not in TRANSITIONS.get(cur, set()):
            audit(db, "slot.transition_invalid", actor=actor, target=slot_id,
                  detail=f"{cur.value}->{to.value}")
            raise InvalidTransition(f"{cur.value} -> {to.value} not allowed")
        self._states[slot_id] = to
        if task_id is not None:
            self._task_ids[slot_id] = task_id
        if to in (SlotState.ACCEPTED, SlotState.REJECTED):
            self._task_ids[slot_id] = None
        broker.publish(FleetEvent(
            type=EventType.SLOT_UPDATED.value, ts=datetime.now(timezone.utc).isoformat(),
            slot_id=slot_id, task_id=self._task_ids.get(slot_id),
            payload={"state": to.value, "runner_host": self.cfg.slot_host(slot_id)},
        ))
        audit(db, "slot.transition", actor=actor, target=slot_id, detail=f"{cur.value}->{to.value}")

    def reset(self, slot_id: str) -> None:
        self._states[slot_id] = SlotState.IDLE
        self._task_ids[slot_id] = None
