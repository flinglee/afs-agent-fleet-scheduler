"""结果回收（详设 §5.4 / §5.3 幂等）。

result 回传必须带 attempt + lease_token（fencing）；同 (task_id, attempt) 只接受一次；
重复回传不写 memory_refs、不重复 publish（修复 B-2）。

P0 分流（改进方案 v2.1）：
- 探针（kind=probe）：无论成败自动 cancelled，不进评审、不计交付指标；
- 成功：一律进 review_ai（不再看 plan_id）——业务任务 AI 评审覆盖率 100%；
- 失败：写 failure_attribution 并自动填 note，评审页可见原因。
"""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from ..common.auth import check_fencing
from ..common.enums import TaskState
from ..common.errors import NotFoundError
from ..common.failure import (ASSERTION_FAILED, ASSERTION_MISSING, build_attribution,
                              summarize)
from ..common.kind_rules import PROBE
from ..common.models import Task, TaskResult
from .audit import audit
from .event_broker import FleetEvent, broker


class ResultCollector:
    def __init__(self, cfg=None) -> None:
        self.cfg = cfg

    @property
    def _review_cfg(self):
        from ..common.config import ReviewConfig

        return getattr(self.cfg, "review", None) or ReviewConfig()

    def collect(
        self,
        db: Session,
        *,
        task_id: str,
        attempt: int,
        lease_token: str,
        runner_id: str,
        diff_path: str | None,
        report_path: str | None,
        log_path: str | None,
        exit_code: int,
        memory_refs: list | None = None,
        report_content: str | None = None,
        deliverables: str | None = None,
        stdout_tail: str | None = None,
        stderr_tail: str | None = None,
        elapsed_seconds: float | None = None,
        failure_attribution: dict[str, Any] | None = None,
        acceptance_result: list[dict] | None = None,
        cli_version: str | None = None,
    ) -> Task:
        task = db.get(Task, task_id)
        if not task:
            raise NotFoundError(f"task {task_id} not found")

        # 幂等短路必须在 fencing 之前：首次成功后 lease_token 被清空，
        # 重复回传若先过 fencing 会误判 stale_lease（409）。已写入的 attempt 直接返回。
        existing = db.get(TaskResult, (task_id, attempt))
        if existing:
            return task

        # fencing：旧 attempt 迟到结果拒绝
        check_fencing(task, runner_id=runner_id, attempt=attempt, lease_token=lease_token)

        result_row = TaskResult(
            task_id=task_id, attempt=attempt, exit_code=exit_code,
            diff_path=diff_path, report_path=report_path, report_content=report_content,
            deliverables=deliverables, log_path=log_path,
            stdout_tail=stdout_tail, stderr_tail=stderr_tail,
            elapsed_seconds=elapsed_seconds,
            acceptance_result=acceptance_result or None,
            cli_version=cli_version,
        )
        db.add(result_row)
        try:
            db.commit()
        except IntegrityError:
            db.rollback()
            return task  # 并发重复回传，幂等返回

        is_success = exit_code == 0
        is_probe = (getattr(task, "kind", None) or "biz") == PROBE
        # 失败归因：Runner 未上报时按 exit_code + stderr 兜底判定（控制面先升级也能用）
        attribution = failure_attribution
        if not is_success and not attribution:
            attribution = build_attribution(exit_code=exit_code, stderr=stderr_tail or "")
        # W5：断言化验收——agent 成功但断言缺失/失败，同样判 failed（空泛验收不再自动通过）
        if is_success:
            declared = list(getattr(task, "acceptance_commands", None) or [])
            if declared:
                results = list(acceptance_result or [])
                if not results:
                    is_success = False
                    attribution = build_attribution(
                        exit_code=exit_code, stderr="acceptance_commands declared but no result",
                        exit_class=ASSERTION_MISSING)
                else:
                    bad = [r for r in results if int(r.get("exit_code", 1)) != 0]
                    if bad:
                        is_success = False
                        detail = "; ".join(
                            f"{' '.join(map(str, r.get('cmd') or []))} -> exit {r.get('exit_code')}"
                            for r in bad[:3])
                        attribution = build_attribution(
                            exit_code=exit_code, stderr=detail,
                            exit_class=ASSERTION_FAILED)

        from .state_machine import transition_task

        if is_probe and self._review_cfg.probe_auto_cancel:
            # P0-4：探针跑完即 cancelled，不进评审、不污染交付指标
            transition_task(db, task_id, TaskState.CANCELLED, from_set={TaskState.RUNNING.value})
        elif is_success:
            # P0-6 前置①：业务任务一律进 AI 初审（不再看 plan_id）
            transition_task(db, task_id, TaskState.REVIEW_AI, from_set={TaskState.RUNNING.value})
        else:
            transition_task(db, task_id, TaskState.FAILED, from_set={TaskState.RUNNING.value})
        task = db.get(Task, task_id) or task
        task.exit_code = exit_code
        task.diff_path = diff_path
        task.report_path = report_path
        task.report_content = report_content
        task.log_path = log_path
        task.finished_at = datetime.now(timezone.utc)
        if memory_refs:
            task.memory_refs = list(memory_refs)
        if is_probe:
            task.merge_state = "not_required"
        elif is_success:
            task.merge_state = "pending"  # 采纳时由 review 落 merged/failed
            task.warning = None  # 清掉上一轮「Runner 离线回收」等临时告警
        else:
            task.merge_state = "not_required"
            task.failure_attribution = attribution or None
            summary = summarize(attribution)
            if summary:
                task.note = summary  # P0-2：failed 任务的 note 不再为空
        task.lease_owner = None
        task.lease_token = None
        task.lease_expires_at = None
        db.commit()

        broker.publish(FleetEvent(
            type="task.updated", ts=task.finished_at.isoformat(), task_id=task_id,
            slot_id=task.slot_id,
            payload={"state": task.state, "exit_code": exit_code, "kind": task.kind},
        ))
        broker.publish(FleetEvent(
            type="review.updated", ts=task.finished_at.isoformat(), task_id=task_id,
            payload={"ready": is_success and not is_probe},
        ))
        exit_class = (attribution or {}).get("exit_class", "")
        if is_probe and self._review_cfg.probe_auto_cancel:
            audit(db, "task.probe_auto_cancelled", sub=runner_id, task_id=task_id,
                  slot_id=task.slot_id, detail=f"attempt={attempt} exit={exit_code}")
        else:
            audit(db, "task.result_collected", sub=runner_id, task_id=task_id,
                  slot_id=task.slot_id,
                  detail=f"attempt={attempt} exit={exit_code}"
                         + (f" class={exit_class}" if exit_class else ""))
            # P2-1：失败任务异常上浮（无 webhook 配置时 no-op）
            if not is_success:
                try:
                    from ..common.notify import notify_task_failed

                    notify_task_failed(self.cfg, task)
                except Exception:
                    pass
        return task
