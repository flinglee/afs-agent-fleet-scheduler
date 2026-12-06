"""统一任务状态迁移入口（v1.1 FR-14.12 / AFS-TR-004 B-5）。

所有 TaskState 写操作（claim/collect/sweep/review/override/abort/AI 初审）
必须经 transition_task，以 UPDATE ... WHERE state IN from_set 的 affected rows
判定成败，防止并发下 accepted→queued 回退导致重复执行。

对比：attempt 只由 claim 递增、作 fencing；AI 驳回只增 ai_review_count。
"""

from __future__ import annotations

from sqlalchemy import text
from sqlalchemy.orm import Session

from ..common.enums import TaskState
from ..common.errors import InvalidTransition

# 合法迁移表（v1.1 双轨）：
#   手工（plan_id IS NULL）：queued→running→review→accepted/rejected
#   planner（plan_id NOT NULL）：planned→queued→running→review_ai→review_human→accepted/rejected
#   AI 驳回：review_ai→queued（只增 ai_review_count，不动 attempt）
TRANSITIONS: dict[str, set[str]] = {
    TaskState.PLANNED.value:      {TaskState.QUEUED.value, TaskState.CANCELLED.value},
    TaskState.QUEUED.value:       {TaskState.RUNNING.value, TaskState.CANCELLED.value},
    TaskState.RUNNING.value:      {TaskState.REVIEW.value, TaskState.REVIEW_AI.value,
                                   TaskState.FAILED.value, TaskState.QUEUED.value, TaskState.CANCELLED.value},
    TaskState.REVIEW.value:       {TaskState.ACCEPTED.value, TaskState.REJECTED.value,
                                   TaskState.REVIEW_AI.value,
                                   TaskState.CANCELLED.value},  # 历史手工任务补跑 AI 初审/撤离
    TaskState.REVIEW_AI.value:    {TaskState.REVIEW_HUMAN.value, TaskState.QUEUED.value,
                                   TaskState.CANCELLED.value},
    TaskState.REVIEW_HUMAN.value: {TaskState.ACCEPTED.value, TaskState.REJECTED.value,
                                   TaskState.CANCELLED.value},
    TaskState.ACCEPTED.value:     set(),
    TaskState.REJECTED.value:     set(),
    TaskState.FAILED.value:       set(),
    TaskState.CANCELLED.value:    set(),
}


class InvalidTaskTransition(InvalidTransition):
    """非法的任务状态迁移（并发冲突或状态机不允许）。

    继承 AfsError 体系以便 API 层统一映射为 409：并发下任务已被 claim
    等场景属于可重试的业务冲突，不应返回 500。
    """


def transition_task(
    db: Session,
    task_id: str,
    to: str | TaskState,
    *,
    from_set: set[str] | None = None,
) -> bool:
    """原子迁移 task.state；返回是否成功。

    - 未指定 from_set 时用 TRANSITIONS[to] 的反集合（允许迁入 to 的所有前态）；
    - 指定 from_set 时只在这些前态下迁移（用于严格场景，如 accept 只从 review/review_human）；
    - affected rows=0 表示并发冲突或状态已变，抛 InvalidTaskTransition。
    """
    to_val = to.value if isinstance(to, TaskState) else str(to)
    allowed_pred = {s for s, allowed in TRANSITIONS.items() if to_val in allowed}
    if from_set is None:
        from_set = allowed_pred
    else:
        # 防调用方传 from_set 突破终态约束：只取 TRANSITIONS 允许的交集
        from_set = set(from_set) & allowed_pred
    if not from_set:
        raise InvalidTaskTransition(f"no valid predecessors for {to_val}")
    placeholders = ",".join(f":f{i}" for i in range(len(from_set)))
    params = {f"f{i}": s for i, s in enumerate(sorted(from_set))}
    params["tid"] = task_id
    params["to"] = to_val
    r = db.execute(text(
        f"UPDATE tasks SET state=:to WHERE id=:tid AND state IN ({placeholders})"
    ), params)
    db.commit()
    if r.rowcount != 1:
        db.expire_all()
        raise InvalidTaskTransition(
            f"task {task_id} cannot transition to {to_val} (expected states {sorted(from_set)})"
        )
    db.expire_all()
    return True


def allowed_from(to: str | TaskState) -> set[str]:
    """可迁入 to 的前态集合（供 API 层构造 from_set）。"""
    to_val = to.value if isinstance(to, TaskState) else str(to)
    return {s for s, allowed in TRANSITIONS.items() if to_val in allowed}
