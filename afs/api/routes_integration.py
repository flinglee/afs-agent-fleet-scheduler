"""任务来源集成路由（详设 §15.3）。"""

from __future__ import annotations

import hmac
import json
import threading

from fastapi import APIRouter, Depends, Request, Response
from sqlalchemy.orm import Session

from ..common.auth import UserSession
from ..common.errors import AfsError, AuthError, ConfigError, NotFoundError
from ..database import get_db
from ..integrations import bundle_store
from ..integrations.baseline_sync import BaselineSync
from ..scheduler.audit import audit
from .deps import get_state, require_supervisor

router = APIRouter(prefix="/api/integration", tags=["integration"])


@router.get("/sources")
def list_sources(user: UserSession = Depends(require_supervisor)) -> list[dict]:
    state = get_state()
    op = state.cfg.openproject
    return [
        {
            "name": "manual",
            "enabled": True,
            "description": "Web 手动派单",
        },
        {
            "name": "openproject",
            "enabled": op.enabled,
            "base_url": op.base_url,
            "project_map": op.project_map,
            "description": "OpenProject REST API v3 work_packages（详设 §15）",
        },
    ]


@router.post("/openproject/push-plan")
def push_plan_to_op(body: dict, db: Session = Depends(get_db),
                    user: UserSession = Depends(require_supervisor)) -> dict:
    """把一个 AFS plan 的拆分任务推到 OP 建 work package（回需求侧看板）。

    body: {"plan_id": "...", "project_id": "4"}（project_id 省略时按 AFS 项目名反查 project_map）
    """
    from sqlalchemy import text

    state = get_state()
    writer = getattr(state, "openproject_writer", None)
    if writer is None:
        from ..integrations.openproject_writer import OpenProjectWriter
        writer = OpenProjectWriter(state.cfg)  # 兼容旧 AppState 未注入的部署
    if not writer.enabled:
        raise AfsError("openproject writer not enabled")
    plan_id = str(body.get("plan_id", ""))
    if not plan_id:
        raise AfsError("plan_id required")
    # 取 plan 的标题/项目 + 其任务
    plan = db.execute(text("SELECT title, description FROM plans WHERE id=:p"), {"p": plan_id}).fetchone()
    if not plan:
        raise AfsError(f"plan {plan_id} not found")
    tasks = db.execute(text(
        "SELECT id, prompt, acceptance, agent_type FROM tasks WHERE plan_id=:p ORDER BY created_at"),
        {"p": plan_id}).fetchall()
    # project_id：显式指定 > 按任务 project 反查 project_map
    project_id = str(body.get("project_id", "") or "")
    if not project_id:
        pname = db.execute(text("SELECT project FROM tasks WHERE plan_id=:p LIMIT 1"), {"p": plan_id}).fetchone()
        pname = pname[0] if pname else ""
        rev = {v: k for k, v in state.cfg.openproject.project_map.items()}
        project_id = str(rev.get(pname, ""))
    if not project_id:
        raise AfsError("cannot resolve OP project_id; pass project_id in body")

    created, failed = [], []
    for tid, prompt, acceptance, agent in tasks:
        try:
            r = writer.create_work_package(
                project_id=project_id,
                subject=f"[AFS/{tid}] {prompt[:60].splitlines()[0]}",
                description=(f"AFS 拆解任务（plan {plan_id}）\n\n"
                             f"agent: {agent}\n\n**任务**：\n{prompt}\n\n"
                             f"**验收**：\n{acceptance or '（见任务原文）'}"),
                task_id=tid,
            )
            created.append({"task_id": tid, "op_id": r["id"], "url": r["url"]})
        except Exception as exc:
            failed.append({"task_id": tid, "error": f"{type(exc).__name__}: {str(exc)[:120]}"})
    return {"plan_id": plan_id, "project_id": project_id,
            "created": created, "failed": failed, "total": len(tasks)}


@router.post("/openproject/dispatch-epics")
def dispatch_op_epics(db: Session = Depends(get_db),
                      user: UserSession = Depends(require_supervisor)) -> dict:
    """OP 已批准 EPIC → 并行 Task（每个 EPIC 一整块，不拆碎、不串依赖）。

    这是"分几个人干"的入口：每个 EPIC 原文当 prompt（自带目标/范围/验收），
    建为独立 queued Task，按 agent_type 轮转派 slot，无 parent_task_id → 真并行。
    幂等：source_system='openproject' + source_id=工作项 id 已存在则跳过。
    """
    from sqlalchemy import text
    import re
    from ..common.models import Runner as _Runner

    state = get_state()
    if not state.cfg.openproject.enabled:
        raise AfsError("openproject source not enabled")
    if state.openproject is None:
        raise AfsError("openproject adapter not available")

    # ⚠️ 上游 fetch 的 status/project 过滤在中文状态名下失效，这里按 project_map 二次过滤
    all_items = state.openproject.fetch_work_items()
    mapped_projects = set(str(k) for k in state.cfg.openproject.project_map.keys())
    # 上游 status 过滤在中文状态名下失效（_links.status.title 取不到→None），
    # 按 project_map 只取已批准项目的工作包：project_ref 非空即映射到的项目。
    # 默认取 project_map 里的第一个 AFS 项目名；多项目部署时改成显式传参
    _mapped_afs = list(state.cfg.openproject.project_map.values())
    target_afs_project = _mapped_afs[0] if _mapped_afs else ""
    items = [it for it in all_items
             if str(it.raw.get("project_id", "")) in mapped_projects
             and it.project_ref == target_afs_project]
    # hostname -> runner_id（slot 按 runner_host 找对应机器）
    host_runner: dict[str, str] = {}
    for r in db.query(_Runner).all():
        host_runner.setdefault(r.hostname, r.runner_id)

    # ⚠️ 上游 fetch_work_items 把每个工作包写死 agent_type="qoder"，直接用会让 8 个
    # EPIC 全塞给 qoder。这里按"启用 slot 的 agent_type"轮转分配，实现真正的"分人干"。
    enabled_slots = state.slot_manager.list_slots(db)
    agent_pool: list[str] = []
    for s in enabled_slots:
        if s.get("enabled", True) and s.get("agent_type") and s["agent_type"] not in agent_pool:
            agent_pool.append(s["agent_type"])
    # 额度少的 agent（默认 qoder）排除在 EPIC 轮转外；排除后为空则兜底用全部
    exclude = set(getattr(state.cfg.planner, "epic_agent_exclude", []) or [])
    filtered = [a for a in agent_pool if a not in exclude]
    if filtered:
        agent_pool = filtered
    if not agent_pool:
        raise AfsError("没有启用的 slot，无法分配 EPIC（请先在工位总览启用 slot）")

    created, skipped = 0, 0
    dispatched = []
    for idx, item in enumerate(items):
        exists = db.execute(text(
            "SELECT id FROM tasks WHERE source_system=:s AND source_id=:i LIMIT 1"),
            {"s": item.source_system, "i": item.source_id}).fetchone()
        if exists:
            skipped += 1
            continue
        agent = agent_pool[idx % len(agent_pool)]
        chosen = state.slot_manager.pick_for_dispatch(agent, None, db)
        # 从 Epic 描述里抽 **验收**：段，转成 Markdown 勾选清单存进 Task.acceptance，
        # 供产品经理视图逐条打勾（不发明新表，复用现成字段）
        acc_match = re.search(r"\*\*验收\*\*[：:]\s*(.*?)(?=\n\*\*[^*]+\*\*|\Z)",
                              item.description or "", re.S)
        acc_md = ""
        if acc_match:
            raw_acc = acc_match.group(1).strip()
            # 按中文分号/换行/编号拆条；已含 - [ ] 的保持
            parts = re.split(r"[；;\n]|(?<=\d)[、.]", raw_acc)
            lines = [p.strip(" 。") for p in parts if p.strip(" 。")]
            acc_md = "\n".join(f"- [ ] {p}" for p in lines if not p.startswith("- ["))
        kwargs = dict(
            project=item.project_ref or "default",
            agent_type=agent,
            prompt=f"【OpenProject Epic #{item.source_id}】{item.subject}\n\n{item.description}".strip(),
            acceptance=acc_md or None,
            task_id=f"op-epic-{item.source_id}",
            source_system=item.source_system,
            source_id=item.source_id,
            actor=user.user,
            initial_state="queued",
        )
        if chosen:
            kwargs["slot_id"] = chosen["slot_id"]
            rid = host_runner.get(chosen.get("runner_host"))
            if rid:
                kwargs["assigned_runner"] = rid
        t = state.task_queue.submit(db, **kwargs)
        created += 1
        dispatched.append({"task_id": t.id, "agent": agent, "slot_id": t.slot_id,
                           "runner": t.assigned_runner, "epic": item.subject[:30]})
    return {"source": "openproject", "mode": "parallel-epics",
            "created": created, "skipped": skipped, "dispatched": dispatched,
            "total": len(items),
            "approval_gate": {"approved_status": getattr(state.cfg.openproject, "approved_status", "已批准"),
                              "rejected_unapproved": getattr(state.openproject, "last_rejected", [])}}


@router.post("/openproject/sync-as-plans")
def sync_openproject_as_plans(db: Session = Depends(get_db),
                              user: UserSession = Depends(require_supervisor)) -> dict:
    """OP 已批准工作项 → AFS Plan（每个工作项走 planner 拆解成多条任务）。

    与 /openproject/sync 的区别：旧端点把工作项直接建成一条 Task；
    本端点把工作项当作 Epic/目标，交给 planner 拆解成 plan + planned 任务，
    人审查后再派工。幂等：source_system='openproject' + source_wbs_id=工作项id。
    """
    from sqlalchemy import text

    state = get_state()
    if not state.cfg.openproject.enabled:
        raise AfsError("openproject source not enabled")
    if state.openproject is None or state.planner is None:
        raise AfsError("openproject/planner adapter not available")

    items = state.openproject.fetch_work_items()
    created, skipped, failed = 0, 0, []
    for item in items:
        exists = db.execute(text(
            "SELECT id FROM plans WHERE source_system=:s AND source_wbs_id=:i LIMIT 1"),
            {"s": item.source_system, "i": item.source_id}).fetchone()
        if exists:
            skipped += 1
            continue
        try:
            state.planner.create_goal(
                db,
                title=item.subject,
                description=(f"来源：OpenProject 工作项 #{item.source_id}\n"
                             f"链接：{item.url or ''}\n\n{item.description}").strip(),
                source_system=item.source_system,
                source_wbs_id=item.source_id,
                project=item.project_ref or "default",
                priority=item.priority if item.priority in ("normal", "high", "low") else "normal",
                actor=user.user,
            )
            created += 1
        except Exception as exc:
            failed.append({"id": item.source_id, "error": f"{type(exc).__name__}: {str(exc)[:120]}"})
    return {"source": "openproject", "mode": "plans", "created": created,
            "skipped": skipped, "failed": failed, "total": len(items),
            "approval_gate": {"approved_status": state.cfg.openproject.approved_status,
                              "rejected_unapproved": state.openproject.last_rejected}}


@router.post("/openproject/sync")
def sync_openproject(db: Session = Depends(get_db),
                     user: UserSession = Depends(require_supervisor)) -> dict:
    state = get_state()
    if not state.cfg.openproject.enabled:
        raise AfsError("openproject source not enabled (set openproject.enabled: true)")
    if state.openproject is None:
        raise AfsError("openproject adapter not available")
    result = state.source_sync.sync(db, state.openproject, actor=user.user)
    # 闸门留痕：被拦下的未批准工作包（正常情况下服务端已经过滤掉，这里是双保险）
    result["approval_gate"] = {
        "approved_status": state.cfg.openproject.approved_status,
        "rejected_unapproved": state.openproject.last_rejected,
    }
    return result


# ---------- P2-7.3：GitLab MR merged webhook → 任务状态 + 基线回同步 ----------


def _schedule_sync(task_id: str, agent_url: str | None, base_url: str) -> None:
    """后台执行基线回同步（clone/bundle/Runner 合并可能需要几十秒）。"""
    threading.Thread(target=_run_sync, args=(task_id, agent_url, base_url),
                     daemon=True).start()


def _run_sync(task_id: str, agent_url: str | None, base_url: str) -> None:
    from ..common.models import Task
    from ..database import get_session_factory

    db = get_session_factory()()
    try:
        task = db.get(Task, task_id)
        if not task:
            return
        cfg = get_state().cfg
        result = BaselineSync(cfg).sync(db, task, agent_url=agent_url, base_url=base_url)
        if result.get("ok"):
            task.warning = None
            db.commit()
            audit(db, "project.baseline_synced", actor="gitlab-webhook", task_id=task.id,
                  plan_id=task.plan_id, detail=f"head={result.get('head')}")
            if getattr(task, "phase", "code") == "design":
                try:
                    get_state().planner.on_design_merged(db, task)
                except Exception as exc:  # noqa: BLE001
                    print(f"[webhook] design decompose failed {task.id}: "
                          f"{type(exc).__name__}: {str(exc)[:200]}", flush=True)
        else:
            task.warning = (f"MR 已合并但基线未回同步（{result.get('reason')}）："
                            f"{result.get('detail') or ''}")[:500]
            db.commit()
            audit(db, "project.baseline_sync_failed", actor="gitlab-webhook", task_id=task.id,
                  plan_id=task.plan_id, detail=str(result)[:500])
    finally:
        db.close()


@router.post("/gitlab/webhook")
async def gitlab_webhook(request: Request, db: Session = Depends(get_db)) -> dict:
    """接收 GitLab Merge Request 事件；merged 的 afs/<task_id> 分支 → 更新任务并回同步基线。"""
    from ..common.models import Task

    cfg = get_state().cfg
    secret = cfg.gitlab.webhook_secret
    if not secret:
        raise ConfigError("gitlab webhook secret 未配置（AFS_GITLAB_WEBHOOK_SECRET）")
    token = request.headers.get("x-gitlab-token", "")
    if not hmac.compare_digest(token, secret):
        raise AuthError("invalid gitlab webhook token")
    try:
        body = await request.json()
    except Exception as exc:  # noqa: BLE001
        raise AfsError(f"invalid webhook json: {exc}") from exc

    if body.get("object_kind") != "merge_request":
        return {"ok": True, "ignored": "not_merge_request"}
    attr = body.get("object_attributes") or {}
    if attr.get("state") != "merged":
        return {"ok": True, "ignored": "not_merged"}

    source = str(attr.get("source_branch") or "")
    prefix = cfg.review.pr_branch_prefix
    if not source.startswith(prefix):
        return {"ok": True, "ignored": "not_afs_branch", "source_branch": source}
    task_id = source[len(prefix):]
    task = db.get(Task, task_id)
    if not task:
        return {"ok": True, "ignored": "task_not_found", "task_id": task_id}
    if (getattr(task, "merge_state", None) or "") == "merged":
        return {"ok": True, "duplicate": True, "task_id": task_id}

    detail = json.dumps({
        "branch": source,
        "mr": attr.get("url"),
        "merge_commit": attr.get("merge_commit_sha") or attr.get("sha"),
    }, ensure_ascii=False)
    task.merge_state = "merged"
    task.merge_detail = detail
    task.warning = None
    db.commit()
    audit(db, "review.pr_merged", actor="gitlab-webhook", task_id=task.id,
          plan_id=task.plan_id, detail=detail)

    agent_url = get_state().review._agent_url(db, task)
    _schedule_sync(task.id, agent_url, str(request.base_url).rstrip("/"))
    return {"ok": True, "task_id": task.id, "sync": "scheduled",
            "agent_url": bool(agent_url)}


@router.get("/gitlab/bundle/{token}")
def gitlab_bundle(token: str) -> Response:
    """一次性 bundle 下载（Runner 拉取基线用；token 短 TTL + 单次）。"""
    data = bundle_store.get(token)
    if not data:
        raise NotFoundError("bundle not found or expired")
    return Response(content=data, media_type="application/octet-stream")
