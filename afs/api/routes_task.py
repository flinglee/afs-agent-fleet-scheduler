"""任务路由 + Runner 服务端点（§5.3 / §18.2）。

Web 用户链路：submit / get / cancel / logs。
Runner 服务链路：register / claim / heartbeat / result（短期签名 token + scope）。

注意：静态路径（claim/heartbeat/result）必须定义在动态路径 /api/task/{task_id} 之前，
否则被通配路由吞掉。
"""

from __future__ import annotations

import uuid
from datetime import datetime, timezone

from fastapi import APIRouter, Depends, Header
from fastapi.responses import Response
from sqlalchemy import text
from sqlalchemy.orm import Session

from ..common.auth import (UserSession, assert_owned_or_forbidden, can_view_all,
                           issue_runner_token)
from ..common.config import AFSConfig
from ..common.enums import RunnerScope
from ..common.errors import AuthError, ConflictError, ForbiddenError, NotFoundError
from ..common.models import Runner
from ..database import get_db
from ..scheduler.audit import audit
from .deps import current_user, get_cfg, get_state, require_runner, require_supervisor
from .schemas import (
    ClaimOut,
    HeartbeatIn,
    ReleaseIn,
    ResultIn,
    RunnerRegisterIn,
    RunnerRegisterOut,
    RunnerStatusIn,
    TaskIn,
    TaskVO,
)

router = APIRouter(tags=["task"])


def _norm_meta(value) -> str:
    """机器信息比较用归一化：None 与空串视为相同（PG 里两者会交替出现）。"""
    return str(value or "").strip()


def _to_vo(t) -> TaskVO:
    return TaskVO(
        id=t.id, project=t.project, agent_type=t.agent_type, slot_id=t.slot_id,
        state=t.state, prompt=t.prompt, created_at=t.created_at, finished_at=t.finished_at,
        diff_path=t.diff_path, report_path=t.report_path, exit_code=t.exit_code,
        note=t.note, attempt=t.attempt, claimed_by=t.claimed_by,
        acceptance=getattr(t, "acceptance", None),
        kind=getattr(t, "kind", None) or "biz",
        warning=getattr(t, "warning", None),
        merge_state=getattr(t, "merge_state", None) or "unknown",
        failure_attribution=getattr(t, "failure_attribution", None),
        ai_review=getattr(t, "ai_review", None),
        phase=getattr(t, "phase", None) or "code",
        inputs=getattr(t, "inputs", None),
        fanout_group=getattr(t, "fanout_group", None),
    )


def _bind_biz_runner(db: Session, cfg: AFSConfig, kind: str | None,
                     assigned_runner: str | None) -> str | None:
    """P0-7：业务任务未显式指定 runner 时绑定单一事实仓所在机器（planner.exec_host）。

    跨机同步建立前，业务任务分散到多台 Runner 会导致「采纳合入的基线在另一台看不到」。
    探针任务不绑定（用于探测任意机器）。
    """
    if assigned_runner or kind == "probe":
        return assigned_runner
    exec_host = (getattr(cfg.planner, "exec_host", "") or "").strip()
    if not exec_host:
        return None
    rows = db.query(Runner).filter(Runner.hostname == exec_host, Runner.revoked == 0) \
        .order_by(Runner.last_seen.desc().nullslast()).all()
    if not rows:
        raise ConflictError(
            f"planner.exec_host={exec_host} 没有可用 Runner；业务任务必须落在单一事实仓所在机器")
    return rows[0].runner_id


def _check_active_outputs(db: Session, project: str, outputs: list[str] | None) -> None:
    """W6：手工/并行提交时，若声明的 outputs 与在途任务的 outputs 相交，拒绝派工。"""
    if not outputs:
        return
    from ..common.models import Task as TaskRow

    active = db.query(TaskRow).filter(
        TaskRow.project == project,
        TaskRow.state.in_(["queued", "running"]),
    ).all()
    for t in active:
        clash = set(outputs) & set(getattr(t, "outputs", None) or [])
        if clash:
            raise ConflictError(
                f"outputs 与在途任务 {t.id} 冲突（{sorted(clash)}）；"
                f"同一文件不能并行改，请等它完成或调整拆分")


@router.post("/api/task/submit", response_model=list[TaskVO])
def submit(body: TaskIn, db: Session = Depends(get_db),
           user: UserSession = Depends(require_supervisor)) -> list[TaskVO]:
    tq = get_state().task_queue
    cfg = get_cfg()
    from ..common.kind_rules import classify_kind

    kind = classify_kind(body.prompt, body.kind)
    # P1-5：开启后批量平铺提交被拒，强制走 plan.dispatch（DAG 闸门）
    if (getattr(cfg.planner, "require_plan_dispatch", False)
            and body.fanout > 1 and not body.assigned_runner):
        raise ConflictError(
            "已开启 planner.require_plan_dispatch：批量任务必须走「建目标 → 批准派工」的 plan 流程")
    assigned = _bind_biz_runner(db, cfg, kind, body.assigned_runner)
    _check_active_outputs(db, body.project, body.outputs)
    # P2-3：fan-out 多方案共享一个对比组，评审页并排择优
    group = f"fg-{uuid.uuid4().hex[:8]}" if max(1, body.fanout) > 1 else None
    tasks = []
    for i in range(max(1, body.fanout)):
        t = tq.submit(
            db, project=body.project, agent_type=str(body.agent_type), prompt=body.prompt,
            slot_id=body.slot_id, timeout=body.timeout, assigned_runner=assigned,
            actor=user.user, kind=kind,
            acceptance_commands=body.acceptance_commands, outputs=body.outputs,
            inputs=body.inputs, fanout_group=group,
        )
        tasks.append(_to_vo(t))
    return tasks


# ---------- Runner 服务链路（静态路径必须在 /api/task/{task_id} 之前） ----------

@router.post("/api/runner/register", response_model=RunnerRegisterOut)
def register_runner(body: RunnerRegisterIn, db: Session = Depends(get_db),
                    cfg: AFSConfig = Depends(get_cfg)) -> RunnerRegisterOut:
    """一次性 bootstrap token 引导；注册后签发短期签名 token。

    P0-5 审计降噪：token 续期（每 TTL/3 一次）不再写审计；只在首次注册、机器信息变化、
    或出现新的未登录 CLI 时写审计。
    """
    bootstrap = get_state().cfg.runner.token_signing_key
    if not bootstrap or body.bootstrap_token != bootstrap:
        raise AuthError("invalid bootstrap token")
    runner = db.get(Runner, body.runner_id)
    first_seen = runner is None
    if runner:
        if runner.revoked:
            raise ForbiddenError("runner revoked")
        epoch = runner.identity_epoch
        prev_status = list(runner.agent_status or [])
        # 归一化：PG 里空串与 None 会交替出现（Runner 上报 ip=None），不归一会每次续期都判「机器信息变化」
        prev_meta = (_norm_meta(runner.hostname), _norm_meta(runner.os), _norm_meta(runner.ip))
    else:
        runner = Runner(runner_id=body.runner_id, hostname=body.hostname, pubkey=body.pubkey)
        db.add(runner)
        db.commit()
        epoch = runner.identity_epoch
        prev_status = []
        prev_meta = (None, None, None)
    # 上报机器信息与 CLI 登录态（用于面板显示/自动建 slot）
    runner.os = body.os
    runner.ip = body.ip
    runner.agent_status = body.agent_status
    runner.last_seen = datetime.now(timezone.utc)
    db.commit()

    token = issue_runner_token(cfg, body.runner_id, epoch=epoch)
    # 审计降噪：仅首次注册 / 机器信息变化 / 新增未登录 CLI 才留痕
    lost = sorted({a.get("agent_type") for a in body.agent_status
                   if not a.get("logged_in")} -
                  {a.get("agent_type") for a in prev_status if not a.get("logged_in")})
    meta_changed = prev_meta != (_norm_meta(body.hostname), _norm_meta(body.os),
                                _norm_meta(body.ip))
    if first_seen or meta_changed:
        audit(db, "runner.registered", sub=body.runner_id, host=body.hostname,
              detail=f"slots={body.slots} os={body.os} "
                     f"agents={[a.get('agent_type') for a in body.agent_status]}")
    if lost:
        audit(db, "runner.auth_lost", sub=body.runner_id, host=body.hostname,
              detail=f"not_logged_in={lost}")
    return RunnerRegisterOut(runner_id=body.runner_id, token=token,
                             token_ttl_minutes=cfg.runner.token_ttl_minutes)


@router.post("/api/runner/status")
def runner_status(body: RunnerStatusIn, identity=Depends(require_runner),
                  db: Session = Depends(get_db)) -> dict:
    """P0-1：Runner 周期状态上报（刷新 last_seen + agent_status；不写审计）。"""
    row = db.get(Runner, identity.runner_id)
    if not row:
        raise NotFoundError(f"runner {identity.runner_id} not registered")
    row.last_seen = datetime.now(timezone.utc)
    if body.agent_status:
        row.agent_status = body.agent_status
    db.commit()
    return {"runner_id": row.runner_id, "last_seen": row.last_seen.isoformat()}


@router.get("/api/runner/project-root")
def runner_project_root(name: str, identity=Depends(require_runner),
                        db: Session = Depends(get_db)) -> dict:
    """Runner 服务链路：按项目名查 repo 根路径（仅返回执行所需最小信息）。"""
    projects = get_state().project_manager.list_projects(db, prefix=name)
    for p in projects:
        if p.name == name:
            return {"name": p.name, "root_path": p.root_path, "branch": p.branch}
    raise NotFoundError(f"project {name} not found")


@router.get("/api/task/claim", response_model=ClaimOut)
def claim(identity=Depends(require_runner), db: Session = Depends(get_db)):
    """Runner 原子领任务（纯 PG，无文件 I/O）；无任务返回 204。"""
    rid = identity.runner_id
    # 心跳：每次 claim 更新 last_seen，供面板判定 runner 在线（轻量 UPDATE，失败不影响 claim）
    try:
        row = db.get(Runner, rid)
        if row:
            row.last_seen = datetime.now(timezone.utc)
            db.commit()
    except Exception:
        db.rollback()
    result = get_state().task_queue.claim(db, runner_id=rid)
    if not result:
        return Response(status_code=204)
    return ClaimOut(
        id=result["id"], project=result["project"], agent_type=result["agent_type"],
        slot_id=result.get("slot_id"), prompt=result["prompt"], timeout=result["timeout"],
        attempt=result["attempt"], lease_token=result["lease_token"],
        base_commit=result.get("base_commit"),
        kind=result.get("kind") or "biz",
        acceptance_commands=result.get("acceptance_commands"),
        outputs=result.get("outputs"),
        inputs=result.get("inputs"),
        phase=result.get("phase") or "code",
    )


@router.post("/api/task/heartbeat")
def heartbeat(body: HeartbeatIn, identity=Depends(require_runner), db: Session = Depends(get_db)) -> dict:
    return get_state().task_queue.heartbeat(
        db, task_id=body.task_id, runner_id=identity.runner_id, attempt=body.attempt,
        lease_token=body.lease_token, progress=body.progress,
    )


@router.post("/api/task/release")
def release_task(body: ReleaseIn, identity=Depends(require_runner),
                 db: Session = Depends(get_db)) -> dict:
    """Runner 主动放弃租约（lock_conflict 等）：fencing 校验后立即 requeue，不等 TTL。"""
    t = get_state().task_queue.release(
        db, task_id=body.task_id, runner_id=identity.runner_id, attempt=body.attempt,
        lease_token=body.lease_token, reason=body.reason,
    )
    return {"task_id": t.id, "state": t.state, "released": True}


@router.post("/api/task/result", response_model=TaskVO)
def submit_result(body: ResultIn, identity=Depends(require_runner), db: Session = Depends(get_db)) -> TaskVO:
    """结果回传：fencing + 幂等；identity.sub 必须与 body.runner_id 一致。"""
    if identity.runner_id != body.runner_id:
        raise ForbiddenError("runner_id mismatch")
    t = get_state().result_collector.collect(
        db, task_id=body.task_id, attempt=body.attempt, lease_token=body.lease_token,
        runner_id=body.runner_id, diff_path=body.diff_path, report_path=body.report_path,
        report_content=body.report_content, deliverables=body.deliverables,
        log_path=body.log_path, exit_code=body.exit_code, memory_refs=body.memory_refs,
        stdout_tail=body.stdout_tail, stderr_tail=body.stderr_tail,
        elapsed_seconds=body.elapsed_seconds,
        failure_attribution=body.failure_attribution,
        acceptance_result=body.acceptance_result,
        cli_version=body.cli_version,
    )
    return _to_vo(t)


# ---------- Web 用户链路（动态路径放最后） ----------

@router.get("/api/task/list")
def list_tasks(state: str | None = None, kind: str | None = None, limit: int = 100,
               db: Session = Depends(get_db),
               user: UserSession = Depends(current_user)) -> list[TaskVO]:
    """任务列表（管理/审计用）；supervisor 看全部，worker 只看自己领取的。

    kind（P0-4）：biz|probe，用于探针独立 tab。
    """
    from ..common.models import Task as TaskRow
    q = db.query(TaskRow)
    if state:
        q = q.filter(TaskRow.state == state)
    if kind:
        q = q.filter(TaskRow.kind == kind)
    if not can_view_all(user.role):
        q = q.filter(TaskRow.claimed_by == user.user)
    rows = q.order_by(TaskRow.created_at.desc()).limit(min(limit, 500)).all()
    return [_to_vo(t) for t in rows]


@router.get("/api/task/{task_id}", response_model=TaskVO)
def get_task(task_id: str, db: Session = Depends(get_db),
             user: UserSession = Depends(current_user)) -> TaskVO:
    t = get_state().task_queue.get(db, task_id)
    assert_owned_or_forbidden(user, owner=t.claimed_by, task_id=task_id)
    return _to_vo(t)


@router.post("/api/task/{task_id}/cancel", response_model=TaskVO)
def cancel_task(task_id: str, db: Session = Depends(get_db),
                user: UserSession = Depends(require_supervisor)) -> TaskVO:
    return _to_vo(get_state().task_queue.cancel(db, task_id, actor=user.user))


@router.post("/api/task/{task_id}/steer")
def steer_task(task_id: str, body: dict, db: Session = Depends(get_db),
               user: UserSession = Depends(require_supervisor)) -> dict:
    """P2-4 中途干预：追加指令。

    - queued/planned：直接改写 prompt，Runner 领到任务时即为新指令；
    - running：先尽力强杀执行机进程，取消旧任务，再用「原 prompt + 补充指令」重排一条新任务。
    CLI 为非交互 `-p`，无法真注入运行中的会话；重跑是当前最小可行且可审计的干预。
    """
    from ..common.models import Task as TaskRow

    note = str(body.get("note") or "").strip()
    if not note:
        raise ConflictError("steer requires a note")
    task = db.get(TaskRow, task_id)
    if not task:
        raise NotFoundError(f"task {task_id} not found")
    if task.state not in ("planned", "queued", "running"):
        raise ConflictError(f"task {task_id} is {task.state}; only planned/queued/running can be steered")

    block = f"\n\n## 人工补充指令（中途干预）\n{note}"
    state = get_state()
    if task.state in ("planned", "queued"):
        task.prompt = (task.prompt or "") + block
        db.commit()
        audit(db, "task.steered", actor=user.user, task_id=task.id, plan_id=task.plan_id,
              detail="queued prompt updated")
        return {"action": "prompt_updated", "task_id": task.id}

    # running：先尽力杀进程，再取消 + 重排（进程未登记/已退出也继续）
    url = state.review._agent_url(db, task)
    killed = False
    if url:
        try:
            import httpx

            r = httpx.post(f"{url.rstrip('/')}/task/kill",
                           json={"task_id": task.id}, timeout=15)
            killed = bool(r.status_code == 200 and (r.json() or {}).get("ok"))
        except Exception:
            killed = False

    old_prompt = task.prompt or ""
    state.task_queue.cancel(db, task.id, actor=user.user)
    new = state.task_queue.submit(
        db, project=task.project, agent_type=task.agent_type,
        prompt=old_prompt + block, slot_id=task.slot_id, timeout=task.timeout,
        assigned_runner=task.claimed_by or task.assigned_runner,
        actor=user.user, plan_id=task.plan_id, capability=task.capability,
        acceptance=task.acceptance, parent_task_id=task.parent_task_id,
        kind=task.kind, acceptance_commands=task.acceptance_commands,
        outputs=task.outputs, inputs=task.inputs, phase=task.phase,
        fanout_group=task.fanout_group,
    )
    audit(db, "task.steered", actor=user.user, task_id=task.id, plan_id=task.plan_id,
          detail=f"cancelled; killed={killed}; new={new.id}")
    return {"action": "requeued", "task_id": task.id, "new_task_id": new.id,
            "killed": killed}


@router.delete("/api/task/{task_id}")
def delete_task(task_id: str, db: Session = Depends(get_db),
                user: UserSession = Depends(require_supervisor)) -> dict:
    """删除终态任务（cancelled/failed/rejected/accepted）；活跃任务先 cancel。"""
    from ..common.enums import TaskState
    from ..common.errors import ConflictError, NotFoundError
    from ..common.models import Task as TaskRow, TaskResult
    t = db.get(TaskRow, task_id)
    if not t:
        raise NotFoundError(f"task {task_id} not found")
    deletable = {TaskState.CANCELLED.value, TaskState.FAILED.value,
                 TaskState.REJECTED.value, TaskState.ACCEPTED.value}
    if t.state not in deletable:
        raise ConflictError(f"task {task_id} is {t.state}; cancel it first")
    db.query(TaskResult).filter(TaskResult.task_id == task_id).delete(synchronize_session=False)
    db.delete(t)
    db.commit()
    return {"task_id": task_id, "deleted": True}


@router.get("/api/task/{task_id}/logs")
def task_logs(task_id: str, tail: int = 100, db: Session = Depends(get_db),
              user: UserSession = Depends(current_user)) -> dict:
    """任务日志：优先读控制面本机落盘，跨机不可读时回退到 Runner 回传的摘要（W3）。

    历史问题：diff/report 指向 Runner 本机路径，控制面读不到 → 评审页日志全空。
    现在 Runner 会把 stdout/stderr 尾部随结果回传并存 task_results，这里做兜底。
    """
    from pathlib import Path

    from ..common.paths import ensure_within

    t = get_state().task_queue.get(db, task_id)
    assert_owned_or_forbidden(user, owner=t.claimed_by, task_id=task_id)
    out_text, err_text = "", ""
    source = "none"
    if t.log_path:
        log_dir = Path(t.log_path)
        if log_dir.exists():
            ensure_within(log_dir, log_dir / "stdout.log")

            def _tail(p: Path) -> str:
                if not p.exists():
                    return ""
                lines = p.read_text(encoding="utf-8", errors="replace").splitlines()
                return "\n".join(lines[-tail:])

            out_text, err_text = _tail(log_dir / "stdout.log"), _tail(log_dir / "stderr.log")
            source = "local"
    if not out_text and not err_text:
        row = db.execute(
            text("SELECT stdout_tail, stderr_tail FROM task_results WHERE task_id=:t "
                 "ORDER BY received_at DESC LIMIT 1"), {"t": task_id}).fetchone()
        if row:
            out_text, err_text = row[0] or "", row[1] or ""
            source = "runner_upload"
    return {"stdout": out_text, "stderr": err_text,
            "meta": {"task_id": task_id, "source": source}}
