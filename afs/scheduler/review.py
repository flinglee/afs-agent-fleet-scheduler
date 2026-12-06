"""评审服务（详设 §7，FR-7；v1.1 FR-14.3 两级评审）。

采纳只改状态，不自动合并代码（C-2 / FR-7.4）；合并由主管在 GitLab 手动完成。
v1.1：待审列表同时查 REVIEW（手工）与 REVIEW_HUMAN（planner AI 初审通过）；
accept/reject 兼容两种；所有状态写入经 state_machine.transition_task 防回退。

P0 变更（改进方案 v2.1）：
- P0-6 前置①：业务任务没有 AI verdict 不得 accepted；
- P0-7：采纳即合入执行机主仓，**合入结果落库**（merge_state/warning + 审计），
  失败不再静默——accepted 不等于落地。
"""

from __future__ import annotations

from sqlalchemy.orm import Session

from ..common.enums import TaskState
from ..common.errors import ConflictError, NotFoundError
from ..common.kind_rules import BIZ
from ..common.models import Task
from .audit import audit
from .event_broker import FleetEvent, broker
from .state_machine import transition_task

HUMAN_REVIEW_STATES = {TaskState.REVIEW.value, TaskState.REVIEW_HUMAN.value}


class Review:
    def __init__(self, cfg=None) -> None:
        self.cfg = cfg

    @property
    def _review_cfg(self):
        from ..common.config import ReviewConfig

        return getattr(self.cfg, "review", None) or ReviewConfig()

    def list_pending(self, db: Session) -> list[Task]:
        return db.query(Task).filter(Task.state.in_(HUMAN_REVIEW_STATES)).order_by(Task.created_at).all()

    def accept(self, db: Session, task_id: str, *, note: str | None = None,
               actor: str | None = None) -> Task:
        task = db.get(Task, task_id)
        if not task:
            raise NotFoundError(f"task {task_id} not found")
        if task.state not in HUMAN_REVIEW_STATES:
            raise ConflictError(f"task {task_id} not in human review")
        self._assert_ai_verdict(task)
        transition_task(db, task_id, TaskState.ACCEPTED, from_set=HUMAN_REVIEW_STATES)
        task = db.get(Task, task_id)
        if note:
            task.note = note
            db.commit()
        self._publish(task)
        audit(db, "review.accepted", actor=actor, task_id=task_id, slot_id=task.slot_id,
              plan_id=task.plan_id)
        # P0-7：业务任务验收即合入执行机主仓并 commit（下游任务才能基于新基线开工）；
        # P2-7：开启 PR 工作流时改为推分支 + 开 MR，不直接改主仓。
        if self._should_merge(task):
            if self._pr_enabled(db, task):
                self._publish_pr(db, task, actor=actor)
            else:
                self._merge_to_baseline(db, task, actor=actor)
        return task

    def _pr_enabled(self, db: Session, task: Task) -> bool:
        """P2-7.2：项目级开关优先；未设置（None）时跟随全局 review.pr_workflow。"""
        from ..common.models import Project

        project = db.get(Project, task.project)
        override = getattr(project, "pr_workflow", None) if project else None
        return bool(override) if override is not None else bool(self._review_cfg.pr_workflow)

    def _assert_ai_verdict(self, task: Task) -> None:
        """P0-6 前置①：业务任务缺 AI verdict 不得 accepted（治理缺口）。"""
        if (getattr(task, "kind", None) or BIZ) != BIZ:
            return
        if not self._review_cfg.require_ai_verdict:
            return
        review = task.ai_review if isinstance(task.ai_review, dict) else {}
        if not review.get("verdict"):
            raise ConflictError(
                f"task {task.id} 缺少 AI 初审结论（null verdict 不得 accepted）；"
                f"先执行 AI 初审（POST /api/review-ai/run）或人工 override 补签")

    def _should_merge(self, task: Task) -> bool:
        return (getattr(task, "kind", None) or BIZ) == BIZ and self._review_cfg.merge_on_accept

    def _agent_url(self, db: Session, task: Task) -> str | None:
        """执行机本机服务地址：slot_id → 静态/动态工位；无 slot_id 时按执行该任务的 runner 机器回退。

        手工派单常不带 slot_id，若只按 slot 解析会永远 skipped（accepted 无法落地）。
        """
        from ..common.models import Runner, Slot as SlotRow

        if task.slot_id:
            for s in getattr(self.cfg, "slots", []) or []:
                if s.slot_id == task.slot_id and getattr(s, "agent_url", None):
                    return s.agent_url
            row = db.get(SlotRow, task.slot_id)
            if row and getattr(row, "agent_url", None):
                return row.agent_url
        rid = task.claimed_by or task.assigned_runner
        if not rid:
            return None
        runner = db.get(Runner, rid)
        host = runner.hostname if runner else None
        if not host:
            return None
        for s in getattr(self.cfg, "slots", []) or []:
            if s.runner_host == host and getattr(s, "agent_url", None):
                return s.agent_url
        for row in db.query(SlotRow).filter(SlotRow.runner_host == host).all():
            if row.agent_url:
                return row.agent_url
        return None

    def _merge_to_baseline(self, db: Session, task: Task, *, actor: str | None = None) -> dict:
        """把已验收任务的归档 diff 应用到其执行机主仓并 commit；结果落库（P0-7）。"""
        url = self._agent_url(db, task)
        if not url:
            return self._record_merge(db, task, state="skipped", detail="no agent_url for slot",
                                      actor=actor)
        try:
            import httpx

            resp = httpx.post(f"{url.rstrip('/')}/merge/apply",
                              json={"task_id": task.id, "dry_run": False, "commit": True},
                              timeout=90)
            data = resp.json() if resp.status_code == 200 else {}
            if data.get("ok") and data.get("committed"):
                return self._record_merge(db, task, state="merged", detail=None, actor=actor)
            detail = str(data or resp.status_code)[:800]
            return self._record_merge(db, task, state="failed", detail=detail, actor=actor)
        except Exception as exc:  # noqa: BLE001 — 合并失败不能影响验收结果，但必须可见
            return self._record_merge(
                db, task, state="failed",
                detail=f"{type(exc).__name__}: {str(exc)[:400]}", actor=actor)

    def _publish_pr(self, db: Session, task: Task, *, actor: str | None = None) -> dict:
        """P2-7：把归档 patch 推到 afs/<task_id> 分支并开 MR，结果落库。"""
        from .pr_publisher import PrPublisher

        result = PrPublisher(self.cfg).publish(
            db, task, agent_url=self._agent_url(db, task), actor=actor)
        return self._record_merge(db, task, state=result["state"],
                                  detail=result.get("detail"), actor=actor)

    def _record_merge(self, db: Session, task: Task, *, state: str, detail: str | None,
                      actor: str | None = None) -> dict:
        task.merge_state = state
        task.merge_detail = detail
        landed = state in ("merged", "pr_open")
        if landed and not (state == "pr_open" and detail and "mr_error" in detail):
            task.warning = None
        elif state == "pr_open":
            task.warning = "PR 分支已推送但 MR 未创建（见 merge_detail）"
        else:
            task.warning = f"基线未落地（{state}）：{detail or ''}"[:500]
        db.commit()
        action = {"merged": "review.merged", "pr_open": "review.pr_opened"}.get(
            state, "review.merge_failed")
        audit(db, action, actor=actor, task_id=task.id, slot_id=task.slot_id,
              plan_id=task.plan_id, detail=detail)
        self._publish(task)
        # P1-1：设计文档合入主仓后，基于它二次拆解编码任务（失败不阻断验收）。
        # PR 模式下设计文档尚未进主仓，等 MR 合并后再人工触发 decompose-code。
        if state == "merged" and getattr(task, "phase", "code") == "design":
            self._after_design_merged(db, task)
        return {"task_id": task.id, "merge_state": state, "detail": detail}

    @staticmethod
    def _after_design_merged(db: Session, task: Task) -> None:
        try:
            from ..api.deps import get_state

            get_state().planner.on_design_merged(db, task)
        except Exception as exc:  # noqa: BLE001 — 二次拆解失败可人工 POST /api/plan/{id}/decompose-code
            import traceback

            print(f"[review] design post-decompose failed {task.id}: "
                  f"{type(exc).__name__}: {str(exc)[:200]}\n"
                  f"{traceback.format_exc()[-600:]}", flush=True)

    def retry_merge(self, db: Session, task_id: str, *, actor: str | None = None) -> dict:
        """P0-7：已采纳但基线未落地的任务重跑合入（把「accepted 未落地」清零）。"""
        task = db.get(Task, task_id)
        if not task:
            raise NotFoundError(f"task {task_id} not found")
        if task.state != TaskState.ACCEPTED.value:
            raise ConflictError(f"task {task_id} is {task.state}; only accepted tasks can retry merge")
        if self._pr_enabled(db, task):
            return self._publish_pr(db, task, actor=actor)
        return self._merge_to_baseline(db, task, actor=actor)

    def reject(self, db: Session, task_id: str, *, note: str, actor: str | None = None) -> Task:
        task = db.get(Task, task_id)
        if not task:
            raise NotFoundError(f"task {task_id} not found")
        if task.state not in HUMAN_REVIEW_STATES:
            raise ConflictError(f"task {task_id} not in human review")
        if not note:
            raise ConflictError("reject requires a note")
        transition_task(db, task_id, TaskState.REJECTED, from_set=HUMAN_REVIEW_STATES)
        task = db.get(Task, task_id)
        task.note = note
        db.commit()
        self._publish(task)
        audit(db, "review.rejected", actor=actor, task_id=task_id, slot_id=task.slot_id,
              detail=note[:200], plan_id=task.plan_id)
        return task

    def write_merge_notes(self, db: Session, *, project: str, content: str,
                          actor: str | None = None) -> str:
        """merge_notes.md 写路径由调用方传入的 content 由领域服务落盘（此处只审计）。"""
        audit(db, "review.merge_notes_written", actor=actor, target=project)
        return content

    @staticmethod
    def _publish(task: Task) -> None:
        broker.publish(FleetEvent(
            type="review.updated", ts=task.finished_at.isoformat() if task.finished_at else "",
            task_id=task.id, slot_id=task.slot_id,
            payload={"state": task.state, "merge_state": getattr(task, "merge_state", None)},
        ))
