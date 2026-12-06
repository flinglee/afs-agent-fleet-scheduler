"""派工（v1.1 FR-14.2/14.5）：PlanTask 拓扑排序 + 环检测 + 按 caps 匹配工位。

dispatch 把人确认后的 planned 任务转入 queued 并提交给 TaskQueue；
依赖未满足的任务由 claim 层的 NOT EXISTS 约束兜底（state_machine + task_queue 已实现）。
"""

from __future__ import annotations

from sqlalchemy.orm import Session

from ..common.errors import ConflictError
from ..scheduler.event_broker import FleetEvent, broker
from ..scheduler.task_queue import TaskQueue
from ..scheduler.audit import audit
from ..common.enums import TaskState


class Dispatcher:
    def __init__(self, task_queue: TaskQueue) -> None:
        self.tq = task_queue

    @staticmethod
    def topological_order(tasks: list[dict]) -> list[int]:
        """返回按依赖排序的索引序列；depends_on 为前序任务索引。有环抛 ConflictError。"""
        n = len(tasks)
        indeg = [0] * n
        edges: dict[int, list[int]] = {i: [] for i in range(n)}
        for i, t in enumerate(tasks):
            for d in t.get("depends_on") or []:
                if not isinstance(d, int) or not (0 <= d < n) or d == i:
                    raise ConflictError(f"非法依赖索引 {d}（任务 {i}）")
                edges[d].append(i)
                indeg[i] += 1
        ready = [i for i in range(n) if indeg[i] == 0]
        order = []
        while ready:
            i = ready.pop(0)
            order.append(i)
            for j in edges[i]:
                indeg[j] -= 1
                if indeg[j] == 0:
                    ready.append(j)
        if len(order) != n:
            raise ConflictError("PlanTask 依赖存在环，无法派工")
        return order

    @staticmethod
    def _sid(s) -> str:
        return s.get("slot_id") if isinstance(s, dict) else getattr(s, "slot_id", None)

    @staticmethod
    def _caps(s) -> list[str]:
        return (s.get("caps") or []) if isinstance(s, dict) else (getattr(s, "caps", None) or [])

    def pick_slot(self, capability: str | None, slots: list) -> str | None:
        """按 capability 匹配 slot.caps；无精确匹配时返回第一个（阶段 1 职能合并，不阻断）。"""
        if not slots:
            return None
        if capability:
            for s in slots:
                if capability in self._caps(s):
                    return self._sid(s)
        return self._sid(slots[0])

    def dispatch(self, db: Session, *, tasks: list, slots: list, actor: str | None = None) -> list[str]:
        """把任务列表提交：planned 任务按拓扑序提交，第一条无依赖的先 queued，其余 planned 等前置。"""
        ids: list[str] = []
        order = self.topological_order(tasks)
        for pos, idx in enumerate(order):
            t = tasks[idx]
            # 简化：第一条直接 queued，其余 planned 且挂 parent 为前一条 id（依赖链）
            parent = ids[pos - 1] if pos > 0 else None
            state = TaskState.QUEUED if pos == 0 else TaskState.PLANNED
            task = self.tq.submit(
                db,
                project=t.get("project", "default"),
                agent_type=t.get("agent_type", "qoder"),
                prompt=t.get("prompt", t.get("title", "")),
                slot_id=t.get("slot_id") or self.pick_slot(t.get("capability"), slots),
                plan_id=t.get("plan_id"),
                capability=t.get("capability"),
                acceptance=t.get("acceptance"),
                parent_task_id=parent,
                initial_state=state,
                actor=actor,
            )
            ids.append(task.id)
            broker.publish(FleetEvent(
                type="task.updated", ts="", task_id=task.id,
                payload={"state": state.value, "plan_id": t.get("plan_id")},
            ))
        return ids
