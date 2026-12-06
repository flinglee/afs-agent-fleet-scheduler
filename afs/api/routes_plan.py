"""技术总体计划路由（v1.1 FR-14，prefix /api/plan）。

鉴权框架（FR-14.9）：所有端点走 Web 用户 token；写操作 require_supervisor + audit。
worker 只读自身相关计划（本期简化为 supervisor 全权，扩展点在 service 层）。
"""

from __future__ import annotations

from fastapi import APIRouter, Depends
from pydantic import BaseModel
from sqlalchemy.orm import Session

from ..common.auth import UserSession
from ..database import get_db
from .deps import get_state, require_supervisor

router = APIRouter(prefix="/api/plan", tags=["plan"])


class GoalIn(BaseModel):
    title: str
    description: str = ""
    source_system: str | None = None
    source_wbs_id: str | None = None
    priority: str = "normal"
    project: str = "default"
    # P1-1：默认走设计冻结（先产设计文档，批准后再拆编码）；传 false 可直拆
    design_first: bool | None = None


class DispatchIn(BaseModel):
    task_ids: list[str] | None = None
    runner_host: str | None = None


class AbortIn(BaseModel):
    reason: str = ""


@router.get("/list")
def list_plans(db: Session = Depends(get_db),
               user: UserSession = Depends(require_supervisor)) -> list[dict]:
    from ..common.models import Plan
    plans = db.query(Plan).order_by(Plan.created_at.desc()).all()
    return [{"id": p.id, "title": p.title, "state": p.state, "priority": p.priority,
             "summary": p.summary or {}, "created_at": p.created_at.isoformat() if p.created_at else None}
            for p in plans]


@router.post("/goals")
def create_goal(body: GoalIn, db: Session = Depends(get_db),
                user: UserSession = Depends(require_supervisor)) -> dict:
    plan = get_state().planner.create_goal(
        db, title=body.title, description=body.description,
        source_system=body.source_system, source_wbs_id=body.source_wbs_id,
        priority=body.priority, project=body.project, actor=user.user,
        design_first=body.design_first,
    )
    return {"id": plan.id, "title": plan.title, "state": plan.state,
            "summary": plan.summary or {}, "design_task_id": plan.design_task_id}


@router.post("/{plan_id}/decompose-code")
def decompose_code(plan_id: str, db: Session = Depends(get_db),
                   user: UserSession = Depends(require_supervisor)) -> dict:
    """P1-1：设计已合入但自动二次拆解失败时，手动触发/重试拆编码任务。"""
    return get_state().planner.decompose_code(db, plan_id, actor=user.user)


@router.get("/{plan_id}")
def get_plan(plan_id: str, db: Session = Depends(get_db),
             user: UserSession = Depends(require_supervisor)) -> dict:
    return get_state().planner.get_plan(db, plan_id)


@router.post("/{plan_id}/dispatch")
def dispatch(plan_id: str, body: DispatchIn, db: Session = Depends(get_db),
             user: UserSession = Depends(require_supervisor)) -> dict:
    # 地基校验：项目没配本地根路径时拒绝派工（Runner 找不到 repo 会让任务静默卡 running）
    from sqlalchemy import text
    from ..common.errors import ConflictError
    from ..common.models import Project
    bad = []
    for (pname,) in db.execute(text(
            "SELECT DISTINCT project FROM tasks WHERE plan_id=:p"), {"p": plan_id}).fetchall():
        pr = db.get(Project, pname)
        if not pr or not (pr.root_path or "").strip():
            bad.append(pname)
    if bad:
        raise ConflictError(
            f"项目 {', '.join(bad)} 未配置本地根路径(root_path)，无法派工；"
            f"请在「项目管理」里给这些项目填写 Runner 所在机器的 repo 路径")
    return get_state().planner.dispatch(db, plan_id, task_ids=body.task_ids,
                                        runner_host=body.runner_host, actor=user.user)


@router.post("/{plan_id}/abort")
def abort(plan_id: str, body: AbortIn, db: Session = Depends(get_db),
          user: UserSession = Depends(require_supervisor)) -> dict:
    return get_state().planner.abort(db, plan_id, reason=body.reason, actor=user.user)


@router.get("/{plan_id}/summary")
def summary(plan_id: str, db: Session = Depends(get_db),
            user: UserSession = Depends(require_supervisor)) -> dict:
    return get_state().planner.summary(db, plan_id, actor=user.user)


@router.put("/{plan_id}/task/{task_id}")
def update_plan_task(plan_id: str, task_id: str, body: dict,
                     db: Session = Depends(get_db),
                     user: UserSession = Depends(require_supervisor)) -> dict:
    """人审查拆解结果后修正任务（仅 draft 状态的 planned 任务）。"""
    return get_state().planner.update_plan_task(
        db, plan_id, task_id, prompt=body.get("prompt"), acceptance=body.get("acceptance"),
        agent_type=body.get("agent_type"), capability=body.get("capability"),
        outputs=body.get("outputs"), inputs=body.get("inputs"),
        acceptance_commands=body.get("acceptance_commands"), actor=user.user)


@router.delete("/{plan_id}/task/{task_id}")
def delete_plan_task(plan_id: str, task_id: str, db: Session = Depends(get_db),
                     user: UserSession = Depends(require_supervisor)) -> dict:
    """删除拆解中不合理的一条任务（仅 draft 状态的 planned 任务）。"""
    return get_state().planner.delete_plan_task(db, plan_id, task_id, actor=user.user)


@router.delete("/{plan_id}")
def delete_plan(plan_id: str, db: Session = Depends(get_db),
                user: UserSession = Depends(require_supervisor)) -> dict:
    """删除计划及其任务（活跃任务先 abort）；保留审计记录。"""
    from ..common.errors import ConflictError, NotFoundError
    from ..common.models import Plan as PlanRow, Task as TaskRow, TaskResult
    p = db.get(PlanRow, plan_id)
    if not p:
        raise NotFoundError(f"plan {plan_id} not found")
    active = db.query(TaskRow).filter(TaskRow.plan_id == plan_id,
                                      TaskRow.state.in_(["queued", "running", "review", "review_ai", "review_human"])).count()
    if active:
        raise ConflictError(f"plan {plan_id} has {active} active task(s); abort first")
    tasks = db.query(TaskRow).filter(TaskRow.plan_id == plan_id).all()
    ids = [t.id for t in tasks]
    if ids:
        db.query(TaskResult).filter(TaskResult.task_id.in_(ids)).delete(synchronize_session=False)
        for t in tasks:
            db.delete(t)
    db.delete(p)
    db.commit()
    return {"plan_id": plan_id, "deleted": True, "tasks_deleted": len(ids)}
