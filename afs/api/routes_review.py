"""评审路由。"""

from __future__ import annotations

from pathlib import Path

from fastapi import APIRouter, Depends
from sqlalchemy import text
from sqlalchemy.orm import Session

from ..common.auth import UserSession
from ..common.enums import TaskState
from ..common.errors import NotFoundError
from ..database import get_db
from ..scheduler.audit import audit
from .deps import current_user, get_state, require_supervisor
from .schemas import MergeNotesIn, RejectIn, ReviewIn, TaskVO

router = APIRouter(prefix="/api/review", tags=["review"])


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
    )


def _writeback(state, db: Session, task, action: str, actor: str | None, note: str | None) -> None:
    """OpenProject 看板回写（旁路，失败不影响评审）。"""
    if not task.source_system == "openproject" or not state.openproject_writer:
        return
    try:
        rows = db.execute(text(
            "SELECT state FROM tasks WHERE source_system='openproject' AND source_id=:i"
        ), {"i": task.source_id}).fetchall()
        total = len(rows) or 1
        done = sum(1 for r in rows if r.state == "accepted")
        percent = int(100 * done / total)
        state.openproject_writer.report_review(
            task.source_id, task_id=task.id, action=action, actor=actor,
            note=note, percent=percent,
        )
    except Exception:  # noqa: BLE001
        pass


@router.get("/deliverables/{task_id}")
def review_deliverables(task_id: str, db: Session = Depends(get_db),
                        user: UserSession = Depends(current_user)) -> dict:
    """读取任务的交付物清单（归档在 Runner 本机，回传时存 manifest JSON）。"""
    row = db.execute(text(
        "SELECT deliverables FROM task_results WHERE task_id=:t "
        "ORDER BY received_at DESC LIMIT 1"), {"t": task_id}).fetchone()
    if not row or not row[0]:
        return {"task_id": task_id, "found": False, "files": []}
    try:
        import json
        m = json.loads(row[0])
    except Exception:
        m = {"raw": row[0]}
    return {"task_id": task_id, "found": True, **m}


@router.put("/acceptance/{task_id}")
def update_acceptance(task_id: str, body: dict, db: Session = Depends(get_db),
                      user: UserSession = Depends(require_supervisor)) -> dict:
    """更新任务的验收清单（Markdown - [x]/- [ ] 文本），任意状态可改，独立于状态机/note。"""
    from ..common.models import Task
    from ..common.errors import NotFoundError

    t = db.get(Task, task_id)
    if not t:
        raise NotFoundError(f"task {task_id} not found")
    text = str(body.get("acceptance", "") or "")
    t.acceptance = text
    db.commit()
    return {"task_id": task_id, "acceptance": text, "ok": True}


@router.get("/report/{task_id}")
def review_report(task_id: str, db: Session = Depends(get_db),
                  user: UserSession = Depends(current_user)) -> dict:
    """读取任务的 agent 报告内容（task_results.report_content），供评审页展示。"""
    row = db.execute(text(
        "SELECT report_content, exit_code, received_at FROM task_results "
        "WHERE task_id=:t ORDER BY received_at DESC LIMIT 1"), {"t": task_id}).fetchone()
    if not row:
        return {"task_id": task_id, "content": "", "found": False}
    return {"task_id": task_id, "content": row[0] or "", "exit_code": row[1],
            "received_at": str(row[2]), "found": True}


@router.get("/logs/{task_id}")
def review_logs(task_id: str, db: Session = Depends(get_db),
                user: UserSession = Depends(current_user)) -> dict:
    """P0-3：跨机可读的日志尾与失败归因（Runner 回传的摘要，大文件仍在 Runner 本机）。"""
    from ..common.models import Task

    row = db.execute(text(
        "SELECT stdout_tail, stderr_tail, elapsed_seconds, exit_code, received_at, "
        "acceptance_result, cli_version "
        "FROM task_results WHERE task_id=:t ORDER BY received_at DESC LIMIT 1"),
        {"t": task_id}).fetchone()
    task = db.get(Task, task_id)
    attribution = getattr(task, "failure_attribution", None) if task else None
    if not row:
        return {"task_id": task_id, "found": False, "stdout_tail": "", "stderr_tail": "",
                "elapsed_seconds": None, "exit_code": None, "failure_attribution": attribution,
                "acceptance_result": [], "cli_version": None}
    return {"task_id": task_id, "found": True,
            "stdout_tail": row[0] or "", "stderr_tail": row[1] or "",
            "elapsed_seconds": row[2], "exit_code": row[3],
            "received_at": str(row[4]), "failure_attribution": attribution,
            "acceptance_result": row[5] or [], "cli_version": row[6]}


@router.get("/fanout")
def fanout_groups(db: Session = Depends(get_db),
                  user: UserSession = Depends(current_user)) -> list[dict]:
    """P2-3：列出 fan-out 对比组（同 prompt 派多 agent）。"""
    rows = db.execute(text(
        "SELECT fanout_group, count(*) AS n, "
        "sum(CASE WHEN state='accepted' THEN 1 ELSE 0 END) AS accepted "
        "FROM tasks WHERE fanout_group IS NOT NULL GROUP BY fanout_group "
        "ORDER BY max(created_at) DESC LIMIT 50")).fetchall()
    return [{"group": r[0], "tasks": int(r[1]), "accepted": int(r[2])} for r in rows]


@router.get("/fanout/{group}")
def fanout_detail(group: str, db: Session = Depends(get_db),
                  user: UserSession = Depends(current_user)) -> dict:
    """P2-3：一个对比组的全部方案（含交付物清单、报告、日志尾），供并排审阅。"""
    from ..common.models import Task

    tasks = db.query(Task).filter(Task.fanout_group == group) \
        .order_by(Task.created_at).all()
    out = []
    for t in tasks:
        drow = db.execute(text(
            "SELECT deliverables, stdout_tail, stderr_tail, acceptance_result, cli_version "
            "FROM task_results WHERE task_id=:t ORDER BY received_at DESC LIMIT 1"),
            {"t": t.id}).fetchone()
        files = []
        if drow and drow[0]:
            try:
                import json
                files = list(json.loads(drow[0]).get("files") or [])
            except Exception:
                files = []
        out.append({
            "id": t.id, "agent_type": t.agent_type, "state": t.state,
            "exit_code": t.exit_code, "note": t.note,
            "merge_state": t.merge_state, "ai_review": t.ai_review,
            "report": (t.report_content or "")[:6000],
            "files": files,
            "stdout_tail": (drow[1] or "")[-2000:] if drow else "",
            "stderr_tail": (drow[2] or "")[-2000:] if drow else "",
            "acceptance_result": (drow[3] or []) if drow else [],
            "cli_version": drow[4] if drow else None,
        })
    return {"group": group, "count": len(out), "options": out}


@router.post("/fanout/{group}/accept")
def fanout_accept(group: str, body: dict, db: Session = Depends(get_db),
                  user: UserSession = Depends(require_supervisor)) -> dict:
    """P2-3：采纳对比组中的一个方案，其余方案自动清理（驳回/取消）。"""
    from ..common.errors import NotFoundError
    from ..common.models import Task
    from ..scheduler.state_machine import transition_task

    chosen_id = str(body.get("task_id") or "")
    note = str(body.get("note") or "") or None
    tasks = db.query(Task).filter(Task.fanout_group == group).all()
    if not tasks:
        raise NotFoundError(f"fanout group {group} not found")
    chosen = next((t for t in tasks if t.id == chosen_id), None)
    if not chosen:
        raise NotFoundError(f"task {chosen_id} not in group {group}")
    state = get_state()
    accepted = state.review.accept(db, chosen_id, note=note, actor=user.user)
    cleaned = []
    for t in tasks:
        if t.id == chosen_id:
            continue
        cur = db.get(Task, t.id)
        try:
            if cur.state in (TaskState.REVIEW.value, TaskState.REVIEW_HUMAN.value):
                state.review.reject(db, t.id, note=f"fan-out 落选，已采纳 {chosen_id}",
                                    actor=user.user)
            elif cur.state == TaskState.REVIEW_AI.value:
                transition_task(db, t.id, TaskState.CANCELLED,
                                from_set={TaskState.REVIEW_AI.value})
            elif cur.state in (TaskState.QUEUED.value, TaskState.RUNNING.value):
                state.task_queue.cancel(db, t.id, actor=user.user)
            else:
                continue
            cleaned.append(t.id)
        except Exception:  # noqa: BLE001 — 清理失败不影响采纳结果
            continue
    audit(db, "review.fanout_accepted", actor=user.user, task_id=chosen_id,
          plan_id=accepted.plan_id, detail=f"group={group} cleaned={cleaned}")
    return {"group": group, "accepted": accepted.id, "cleaned": cleaned}


@router.post("/retry-merge/{task_id}")
def retry_merge(task_id: str, db: Session = Depends(get_db),
                user: UserSession = Depends(require_supervisor)) -> dict:
    """P0-7：已采纳但基线未落地的任务重跑合入（把「accepted 未落地」清零）。"""
    return get_state().review.retry_merge(db, task_id, actor=user.user)


@router.get("/plain-summary/{task_id}")
def plain_summary(task_id: str, db: Session = Depends(get_db),
                  user: UserSession = Depends(current_user)) -> dict:
    """人话版报告摘要：把 agent 五章节技术报告压成老板/产品经理能读的要点。

    用规则抽取（不调 LLM）：稳定、零成本、离线可用；失败降级为原文前 300 字。
    """
    row = db.execute(text(
        "SELECT report_content FROM task_results WHERE task_id=:t "
        "ORDER BY received_at DESC LIMIT 1"), {"t": task_id}).fetchone()
    content = (row[0] if row and row[0] else "") or ""
    sections: dict[str, str] = {}
    cur = None
    for line in content.splitlines():
        if line.startswith("## "):
            cur = line[3:].strip().lower()
            sections[cur] = []
        elif cur and line.strip():
            sections[cur].append(line.strip())
    sections = {k: " ".join(v) for k, v in sections.items()}

    def _brief(key: str, limit: int = 160) -> str:
        return sections.get(key, "")[:limit]

    if not sections:
        return {"task_id": task_id, "found": bool(content),
                "summary": content[:300], "fallback": True}

    lines = []
    if _brief("implemented"):
        lines.append(f"做了什么：{_brief('implemented')}")
    if _brief("pending"):
        lines.append(f"还剩什么：{_brief('pending')}")
    if _brief("tests"):
        lines.append(f"验证情况：{_brief('tests')}")
    if _brief("risks"):
        lines.append(f"风险：{_brief('risks')}")
    if _brief("review_focus"):
        lines.append(f"评审重点：{_brief('review_focus')}")
    return {"task_id": task_id, "found": True, "summary": "\n".join(lines),
            "plain": True, "sections": list(sections)}


@router.get("/list", response_model=list[TaskVO])
def review_list(db: Session = Depends(get_db),
                user: UserSession = Depends(current_user)) -> list[TaskVO]:
    return [_to_vo(t) for t in get_state().review.list_pending(db)]


@router.post("/accept", response_model=TaskVO)
def accept(body: ReviewIn, db: Session = Depends(get_db),
           user: UserSession = Depends(require_supervisor)) -> TaskVO:
    state = get_state()
    task = state.review.accept(db, body.task_id, note=body.note, actor=user.user)
    _writeback(state, db, task, "已采纳", user.user, body.note)
    return _to_vo(task)


@router.post("/reject", response_model=TaskVO)
def reject(body: RejectIn, db: Session = Depends(get_db),
           user: UserSession = Depends(require_supervisor)) -> TaskVO:
    state = get_state()
    task = state.review.reject(db, body.task_id, note=body.note, actor=user.user)
    _writeback(state, db, task, "已驳回", user.user, body.note)
    return _to_vo(task)


@router.put("/merge-notes")
def merge_notes(body: MergeNotesIn, db: Session = Depends(get_db),
                user: UserSession = Depends(require_supervisor)) -> dict:
    content = get_state().review.write_merge_notes(db, project=body.project,
                                                    content=body.content, actor=user.user)
    p = get_state().project_manager.get(db, body.project)
    target = Path(p.root_path) / "merge_notes.md"
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(content, encoding="utf-8")
    return {"ok": True, "path": str(target)}
