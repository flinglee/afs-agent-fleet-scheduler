"""技术总体编排服务（v1.1 FR-14）：同进程控制面，注入 AppState，不占工位。

人只对它下达目标；它拆任务、按 caps 派工、做 AI 初审、汇总上报。
拆解结果先为 planned，人确认后才 dispatch（FR-14.1，不自举 C-18）。
"""

from __future__ import annotations

import json
import uuid

from sqlalchemy.orm import Session

from ..common.enums import TaskState
from ..common.errors import ConflictError, NotFoundError
from ..common.models import Plan
from ..scheduler.audit import audit
from ..scheduler.event_broker import FleetEvent, broker
from ..scheduler.slot_manager import SlotManager
from ..scheduler.task_queue import TaskQueue
from .ai_reviewer import AIReviewer
from .decomposer import Decomposer
from .dispatcher import Dispatcher
from .reporter import Reporter


class PlannerService:
    def __init__(self, task_queue: TaskQueue, slot_manager: SlotManager, decomposer: Decomposer,
                 dispatcher: Dispatcher, ai_reviewer: AIReviewer, reporter: Reporter,
                 memorix=None) -> None:
        self.tq = task_queue
        self.slots = slot_manager
        self.decomposer = decomposer
        self.dispatcher = dispatcher
        self.reviewer = ai_reviewer
        self.reporter = reporter
        self.memorix = memorix

    # ---------- 目标 ----------
    def create_goal(self, db: Session, *, title: str, description: str = "",
                    source_system: str | None = None, source_wbs_id: str | None = None,
                    priority: str = "normal", project: str = "default",
                    actor: str | None = None, context: str = "",
                    design_first: bool | None = None) -> Plan:
        # 记忆辅助拆解（FR-14.7，project-scoped，失败降级）
        brief = ""
        if self.memorix and getattr(self.memorix, "enabled", False):
            try:
                brief = self.memorix.project_context(task=title) or ""
            except Exception:
                brief = ""
        # W6 / P1-3：仓库感知——文件树 + 关键文件摘录（失败降级为空，不阻断拆解）
        repo_tree = self._repo_tree()
        key_files = self._repo_key_files()
        plan_id = f"plan-{uuid.uuid4().hex[:12]}"
        want_design = getattr(self.cfg_planner, "design_first", True) if design_first is None else design_first
        if want_design:
            # P1-1 设计冻结：本轮只产设计任务；编码任务等 design 批准后再拆
            preferred = (getattr(self.cfg_planner, "preferred_agent", "doubao_api")
                         or "doubao_api")
            item = self.decomposer.design_task(
                title=title, description=description, project=project,
                plan_id=plan_id, preferred_agent=preferred,
                repo_tree=repo_tree, key_files=key_files,
            )
            items = [item]
            plan_state = "designing"
        else:
            items = self.decomposer.decompose(
                title=title, description=(description + "\n" + brief[:2000]).strip(),
                source_wbs=source_wbs_id, project=project,
                repo_tree=repo_tree, key_files=key_files,
            )
            plan_state = "draft"
        plan = Plan(
            id=plan_id, title=title, description=description,
            source_system=source_system, source_wbs_id=source_wbs_id,
            state=plan_state, priority=priority, created_by=actor, summary={"items": items},
        )
        db.add(plan)
        db.commit()
        # 生成 planned 任务（人确认前不派工）
        # 按 depends_on 拓扑序提交，并把 parent_task_id 串成链：claim 的 NOT EXISTS 约束
        # 让后继任务等前驱 accepted 后才可领，避免并行时各自基于 main、看不到彼此产物。
        order = self.dispatcher.topological_order(items)
        prev_id: str | None = None
        for idx in order:
            it = items[idx]
            task = self.tq.submit(
                db, project=project, agent_type=it.get("agent_type", "qoder"),
                prompt=it.get("prompt", it.get("title", "")), plan_id=plan.id,
                capability=it.get("capability"), acceptance=it.get("acceptance"),
                parent_task_id=prev_id,
                initial_state=TaskState.PLANNED, actor=actor,
                outputs=it.get("outputs"), inputs=it.get("inputs"),
                acceptance_commands=it.get("acceptance_commands"),
                phase="design" if want_design else "code",
            )
            prev_id = task.id
            if want_design:
                plan.design_task_id = task.id
                db.commit()
        broker.publish(FleetEvent(type="plan.updated", ts="", payload={"plan_id": plan.id, "state": plan.state}))
        audit(db, "plan.created", actor=actor, target=plan.id, plan_id=plan.id,
              detail=f"tasks={len(items)} design_first={want_design}")
        return plan

    @property
    def cfg_planner(self):
        return getattr(self.slots.cfg, "planner", None)

    def _repo_tree(self, limit: int = 400) -> list[str]:
        """W6：从主执行机 Runner 的本机服务拉现有文件清单（失败返回空，不阻断拆解）。"""
        data = self._runner_repo_tree(limit=limit)
        return list(data.get("files") or [])

    def _repo_key_files(self) -> list[dict]:
        """P1-3：关键文件摘录（失败返回空，不阻断拆解）。"""
        limit = int(getattr(self.cfg_planner, "repo_excerpt_files", 5) or 5)
        data = self._runner_repo_tree(limit=400, with_content=1, key_limit=limit)
        return list(data.get("key_files") or [])

    def _runner_repo_tree(self, *, limit: int = 400, with_content: int = 0,
                          key_limit: int = 5) -> dict:
        cfg = self.slots.cfg
        host = (getattr(getattr(cfg, "planner", None), "exec_host", "") or "").strip()
        if not host:
            return {}
        url = next((s.agent_url for s in cfg.slots
                    if s.runner_host == host and getattr(s, "agent_url", None)), None)
        if not url:
            return {}
        try:
            import httpx

            r = httpx.get(f"{url.rstrip('/')}/repo/tree",
                          params={"max_files": limit, "with_content": with_content},
                          timeout=12)
            if r.status_code != 200:
                return {}
            data = r.json()
            return data if data.get("ok") else {}
        except Exception:
            return {}

    def _check_outputs_conflict(self, db: Session, plan_id: str) -> None:
        """W6：派工前做文件级互斥校验——同一文件不得出现在两条可能并行执行的任务里。

        若整个 plan 是单链（只有一个根、每人至多一个后继），任务天然串行，同文件安全；
        否则（存在并行分支）同一 output 文件出现两次即拦截。
        """
        from ..common.models import Task as _Task

        rows = db.query(_Task).filter(_Task.plan_id == plan_id).all()
        if len(rows) < 2:
            return
        children: dict[str, list[str]] = {}
        roots = 0
        for t in rows:
            if t.parent_task_id:
                children.setdefault(t.parent_task_id, []).append(t.id)
            else:
                roots += 1
        is_single_chain = roots == 1 and all(len(v) <= 1 for v in children.values())
        if is_single_chain:
            return
        by_file: dict[str, list[str]] = {}
        for t in rows:
            for f in list(getattr(t, "outputs", None) or []):
                by_file.setdefault(f, []).append(t.id)
        clashes = {f: tids for f, tids in by_file.items() if len(tids) > 1}
        if clashes:
            sample = "; ".join(f"{f} ← {tids}" for f, tids in list(clashes.items())[:3])
            raise ConflictError(
                f"outputs 文件冲突（并行任务改同一文件）：{sample}；"
                f"请合并任务、加依赖串行，或调整拆分边界")

    def on_design_merged(self, db: Session, design_task) -> dict:
        """P1-1：设计文档批准并合入主仓后，基于它二次拆解编码任务。

        由 Review 在 design 任务的 merge 成功后调用；失败可人工重试该任务合并再触发。
        """
        import json as _json

        from ..common.models import Task as _Task, TaskResult

        plan = db.get(Plan, design_task.plan_id) if design_task.plan_id else None
        if not plan:
            return {"skipped": "no_plan"}
        if plan.design_approved:
            return {"skipped": "already_approved"}
        row = db.query(TaskResult).filter(TaskResult.task_id == design_task.id) \
            .order_by(TaskResult.received_at.desc()).first()
        design_files: list[str] = []
        if row and row.deliverables:
            try:
                design_files = list((_json.loads(row.deliverables) or {}).get("files") or [])
            except Exception:
                design_files = []
        outs = list(getattr(design_task, "outputs", None) or [])
        design_path = (outs or [f for f in design_files if f.startswith("docs/design/")] or [None])[0]
        items = self.decomposer.decompose(
            title=plan.title, description=plan.description or "",
            project=design_task.project, repo_tree=self._repo_tree(),
            key_files=self._repo_key_files(),
            design_path=design_path, design_files=design_files,
        )
        order = self.dispatcher.topological_order(items)
        prev_id = design_task.id  # 编码任务挂在设计任务之后（design 已 accepted，闸门放行）
        created: list[str] = []
        for idx in order:
            it = items[idx]
            task = self.tq.submit(
                db, project=design_task.project, agent_type=it.get("agent_type", "qoder"),
                prompt=it.get("prompt", it.get("title", "")), plan_id=plan.id,
                capability=it.get("capability"), acceptance=it.get("acceptance"),
                parent_task_id=prev_id, initial_state=TaskState.PLANNED,
                actor=plan.created_by, outputs=it.get("outputs"), inputs=it.get("inputs"),
                acceptance_commands=it.get("acceptance_commands"), phase="code",
            )
            prev_id = task.id
            created.append(task.id)
        plan.design_approved = 1
        plan.state = "draft"  # 编码计划待人工批准派工
        plan.summary = {**(plan.summary or {}), "code_items": items}
        db.commit()
        audit(db, "plan.design_approved", actor=plan.created_by, target=plan.id,
              plan_id=plan.id, detail=f"design={design_task.id} code_tasks={len(created)}")
        broker.publish(FleetEvent(type="plan.updated", ts="",
                                  payload={"plan_id": plan.id, "state": "draft"}))
        return {"plan_id": plan.id, "design_task_id": design_task.id,
                "design_path": design_path, "created": created}

    def decompose_code(self, db: Session, plan_id: str, *, actor: str | None = None) -> dict:
        """手动触发/重试二次拆解（设计已合并但自动拆解失败时用）。"""
        from ..common.models import Task as _Task

        plan = db.get(Plan, plan_id)
        if not plan:
            raise NotFoundError(f"plan {plan_id} not found")
        if not plan.design_task_id:
            raise ConflictError("plan has no design task; it was not created with design_first")
        if plan.design_approved:
            raise ConflictError("design already approved")
        design = db.get(_Task, plan.design_task_id)
        if not design or design.state != TaskState.ACCEPTED.value:
            raise ConflictError("design task not accepted yet")
        if (design.merge_state or "") != "merged":
            raise ConflictError(
                f"design task merge_state={design.merge_state}; 先让设计文档合入主仓再拆编码")
        return self.on_design_merged(db, design)

    def _check_inputs_contract(self, db: Session, plan_id: str) -> None:
        """P1-2：dispatch 前校验 inputs 契约——声明的依赖文件必须由前序任务产出或仓库已有。"""
        from ..common.models import Task as _Task

        rows = db.query(_Task).filter(_Task.plan_id == plan_id).all()
        need = [t for t in rows if list(getattr(t, "inputs", None) or [])]
        if not need:
            return
        produced = {f for t in rows for f in list(getattr(t, "outputs", None) or [])}
        repo_files = set(self._repo_tree() or [])
        missing: dict[str, list[str]] = {}
        for t in need:
            lack = [f for f in list(t.inputs or []) if f not in produced and f not in repo_files]
            if lack:
                missing[t.id] = lack
        if missing:
            sample = "; ".join(f"{tid} 缺 {fs}" for tid, fs in list(missing.items())[:3])
            raise ConflictError(
                f"inputs 契约断链（依赖文件既非前序产出也不在仓库）：{sample}；"
                f"请修正 inputs 或补上产出任务")

    def get_plan(self, db: Session, plan_id: str) -> dict:
        plan = db.get(Plan, plan_id)
        if not plan:
            raise NotFoundError(f"plan {plan_id} not found")
        from sqlalchemy import text
        tasks = db.execute(text(
            "SELECT id, state, capability, acceptance, agent_type, prompt, outputs, "
            "acceptance_commands, phase, inputs, parent_task_id FROM tasks "
            "WHERE plan_id=:p ORDER BY created_at"
        ), {"p": plan_id}).fetchall()
        return {
            "id": plan.id, "title": plan.title, "description": plan.description,
            "state": plan.state, "priority": plan.priority,
            "design_task_id": plan.design_task_id,
            "design_approved": bool(plan.design_approved),
            "summary": plan.summary or {},
            "tasks": [{"id": t[0], "state": t[1], "capability": t[2], "acceptance": t[3],
                       "agent_type": t[4], "prompt": t[5], "outputs": t[6] or [],
                       "acceptance_commands": t[7] or [], "phase": t[8] or "code",
                       "inputs": t[9] or [], "parent_task_id": t[10]} for t in tasks],
        }

    def update_plan_task(self, db, plan_id: str, task_id: str, *,
                         prompt: str | None = None, acceptance: str | None = None,
                         agent_type: str | None = None, capability: str | None = None,
                         outputs: list[str] | None = None,
                         acceptance_commands: list[list[str]] | None = None,
                         inputs: list[str] | None = None,
                         actor: str | None = None) -> dict:
        """人审查拆解结果后修正单条任务（仅 draft/planned，不盲信 LLM）。"""
        from ..common.enums import TaskState
        from ..common.errors import ConflictError, NotFoundError
        from ..common.models import Task as TaskRow
        plan = db.get(Plan, plan_id)
        if not plan or plan.state != "draft":
            raise ConflictError("plan must be draft to edit tasks")
        t = db.get(TaskRow, task_id)
        if not t or t.plan_id != plan_id:
            raise NotFoundError(f"task {task_id} not in plan {plan_id}")
        if t.state != TaskState.PLANNED.value:
            raise ConflictError(f"task {task_id} is {t.state}; only planned tasks editable")
        if prompt is not None: t.prompt = prompt
        if acceptance is not None: t.acceptance = acceptance
        if outputs is not None: t.outputs = outputs or None
        if inputs is not None: t.inputs = inputs or None
        if acceptance_commands is not None:
            t.acceptance_commands = acceptance_commands or None
        if agent_type is not None:
            from ..common.enums import AgentType
            allowed = {a.value for a in AgentType}
            t.agent_type = agent_type if agent_type in allowed else AgentType.QODER.value
        if capability is not None: t.capability = capability
        db.commit()
        audit(db, "plan.task_updated", actor=actor, target=task_id, plan_id=plan_id)
        return {"task_id": task_id, "updated": True}

    def delete_plan_task(self, db, plan_id: str, task_id: str, actor: str | None = None) -> dict:
        """删除拆解中不合理的一条任务（仅 draft/planned）。"""
        from ..common.enums import TaskState
        from ..common.errors import ConflictError, NotFoundError
        from ..common.models import Task as TaskRow
        plan = db.get(Plan, plan_id)
        if not plan or plan.state != "draft":
            raise ConflictError("plan must be draft to delete tasks")
        t = db.get(TaskRow, task_id)
        if not t or t.plan_id != plan_id:
            raise NotFoundError(f"task {task_id} not in plan {plan_id}")
        if t.state != TaskState.PLANNED.value:
            raise ConflictError(f"task {task_id} is {t.state}; only planned tasks deletable")
        db.delete(t)
        db.commit()
        audit(db, "plan.task_deleted", actor=actor, target=task_id, plan_id=plan_id)
        return {"task_id": task_id, "deleted": True}

    def dispatch(self, db: Session, plan_id: str, *, task_ids: list[str] | None = None,
                 actor: str | None = None, runner_host: str | None = None) -> dict:
        plan = db.get(Plan, plan_id)
        if not plan:
            raise NotFoundError(f"plan {plan_id} not found")
        # P1-1：设计未批准前，只允许派 design 任务，编码任务一律拒绝
        from sqlalchemy import text as _text

        if plan.design_task_id and not plan.design_approved:
            rows_phase = db.execute(_text(
                "SELECT id, phase FROM tasks WHERE plan_id=:p AND state='planned'"),
                {"p": plan_id}).fetchall()
            blocking = [r[0] for r in rows_phase
                        if (r[1] or "code") != "design" and (not task_ids or r[0] in task_ids)]
            if blocking:
                raise ConflictError(
                    f"设计文档尚未批准（design_approved=0），不能派编码任务 {blocking[:3]}；"
                    f"先采纳设计任务 {plan.design_task_id}")
            if not rows_phase:
                raise ConflictError("设计任务尚未产出编码计划；approve 设计后会自动拆解")
        # W6：派工前拦截 outputs 文件冲突（并行任务改同一文件）
        self._check_outputs_conflict(db, plan_id)
        # P1-2：inputs 契约校验（依赖文件必须由前序产出或仓库已有）
        self._check_inputs_contract(db, plan_id)
        from sqlalchemy import text
        q = text("SELECT id, capability, agent_type FROM tasks "
                 "WHERE plan_id=:p AND state='planned' ORDER BY created_at")
        rows = db.execute(q, {"p": plan_id}).fetchall()
        targets = [r[0] for r in rows if not task_ids or r[0] in task_ids]
        # 人确认后：把已有 planned 任务原地转 queued（不重新 submit，避免重复任务）。
        # 派单按 agent_type 匹配 slot（该 slot 绑定哪个 CLI 就派给哪台机器）：
        # slot.agent_type == task.agent_type → 用该 slot 的 runner_host 找在线 runner，
        # 设 slot_id + assigned_runner，确保任务落到有对应 CLI 的机器。
        from ..scheduler.state_machine import transition_task
        from ..common.models import Task as _Task, Runner as _Runner
        # hostname -> runner_id（slot 按 runner_host 找到该机器的 runner）
        host_runner: dict[str, str] = {}
        for r in db.query(_Runner).all():
            host_runner.setdefault(r.hostname, r.runner_id)
        # 单机绑定：同一 plan 的任务固定在一台 Runner 执行。
        # 原因：两台 Runner 的仓库副本独立、无共享远端；若任务分散，
        # 前驱 accept 后合入的基线在另一台看不到，下游会基于旧基线重新发明模块
        # （实测出现三份互不兼容的 models.py）。依赖链本就走 parent 串行，
        # 单机不会损失并行度。
        target_host = runner_host
        cfg_planner = getattr(self.slots.cfg, "planner", None)
        exec_host = (getattr(cfg_planner, "exec_host", "") or "").strip()
        if not target_host:
            target_host = exec_host or None
        # P0-7：跨机同步建立前，业务任务只能落在单一事实仓所在机器
        if exec_host and target_host and target_host != exec_host:
            raise ConflictError(
                f"业务任务必须派到单一事实仓所在机器 {exec_host}（当前请求 {target_host}）")
        if not target_host:
            online = {r.hostname for r in db.query(_Runner).filter(_Runner.revoked == 0)}
            for s in self.slots.cfg.slots:
                if s.runner_host in online and host_runner.get(s.runner_host):
                    target_host = s.runner_host
                    break
        host_slots = [s for s in self.slots.list_slots(db)
                      if s.get("runner_host") == target_host and s.get("enabled", True)]
        submitted = []
        for tid, cap, agent in [(r[0], r[1], r[2]) for r in rows if r[0] in targets]:
            transition_task(db, tid, TaskState.QUEUED, from_set={TaskState.PLANNED.value})
            task = db.get(_Task, tid)
            chosen = None
            if host_slots:
                # 绑定机上的同 agent_type 工位；没有则退化到该机任一工位并改写 agent_type
                same = [s for s in host_slots if s.get("agent_type") == agent]
                chosen = same[0] if same else host_slots[0]
                if chosen.get("agent_type") and chosen["agent_type"] != agent:
                    task.agent_type = chosen["agent_type"]
            else:
                # 按 agent_type 在启用 slot 间轮转（跳过页面禁用的），再按 capability 兜底
                chosen = self.slots.pick_for_dispatch(agent, cap, db)
            if chosen:
                task.slot_id = chosen["slot_id"]
                rid = host_runner.get(chosen.get("runner_host"))
                if rid:
                    task.assigned_runner = rid
            db.commit()
            submitted.append(tid)
        plan.state = "designing" if (plan.design_task_id and not plan.design_approved) else "executing"
        db.commit()
        broker.publish(FleetEvent(type="plan.updated", ts="", payload={"plan_id": plan_id, "state": "executing"}))
        audit(db, "plan.dispatched", actor=actor, target=plan_id, plan_id=plan_id,
              detail=f"submitted={len(submitted)} host={target_host}")
        return {"plan_id": plan_id, "submitted": submitted, "runner_host": target_host}

    def abort(self, db: Session, plan_id: str, *, reason: str = "", actor: str | None = None) -> dict:
        plan = db.get(Plan, plan_id)
        if not plan:
            raise NotFoundError(f"plan {plan_id} not found")
        from sqlalchemy import text
        db.execute(text("UPDATE tasks SET state='cancelled' WHERE plan_id=:p "
                        "AND state IN ('planned','queued','running','review_ai','review_human')"),
                   {"p": plan_id})
        plan.state = "aborted"
        db.commit()
        audit(db, "plan.aborted", actor=actor, target=plan_id, plan_id=plan_id, detail=reason)
        return {"plan_id": plan_id, "state": "aborted"}

    def run_ai_review(self, db: Session, task_id: str, *, actor: str | None = None) -> dict:
        from ..common.models import Task
        task = db.get(Task, task_id)
        if not task or task.state not in (TaskState.REVIEW_AI.value, TaskState.REVIEW.value):
            raise NotFoundError(f"task {task_id} not in review_ai")
        if task.state == TaskState.REVIEW.value:
            # 历史手工任务（无 AI verdict）补跑初审：先迁到 review_ai 再走标准流程
            from ..scheduler.state_machine import transition_task
            transition_task(db, task_id, TaskState.REVIEW_AI, from_set={TaskState.REVIEW.value})
            task = db.get(Task, task_id)
        return self.reviewer.run(db, task, actor=actor)

    def summary(self, db: Session, plan_id: str, *, actor: str | None = None) -> dict:
        return self.reporter.summarize(db, plan_id, actor=actor)
