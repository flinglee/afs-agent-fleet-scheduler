"""P2-5：A2A 服务端（v0.2.4 JSON-RPC）。

一期：Agent Card + message/send + tasks/get + tasks/cancel；
二期：message/stream + tasks/resubscribe（SSE，轮询 AFS 任务状态）；
三期：tasks/pushNotificationConfig/* + 后台回调投递。

A2A Task 与 AFS Task 1:1 映射；Bearer 鉴权复用 AFS 用户 token；
`input-required` 的 follow-up 用 DataPart action=accept|reject 走现有人工评审。
"""

from __future__ import annotations

import asyncio
import json
import logging
import threading
import time
import uuid
from datetime import datetime, timezone

from fastapi import APIRouter, Depends, Request
from fastapi.responses import JSONResponse, StreamingResponse
from sqlalchemy.orm import Session

from . import __version__
from .api.deps import current_user, get_state
from .common.auth import UserSession
from .common.errors import AfsError, ForbiddenError, NotFoundError
from .common.models import A2aPushConfig, A2aTask, Project, Task
from .database import get_db
from .scheduler.review import HUMAN_REVIEW_STATES

log = logging.getLogger(__name__)

router = APIRouter(tags=["a2a"])

STATE_MAP = {
    "planned": "submitted",
    "queued": "submitted",
    "running": "working",
    "review_ai": "input-required",
    "review": "input-required",
    "review_human": "input-required",
    "accepted": "completed",
    "rejected": "rejected",
    "cancelled": "canceled",
    "failed": "failed",
}
TERMINAL = {"completed", "rejected", "canceled", "failed"}
# 只有这些状态值得主动回调外部编排器（working/submitted 不再重复推送）
PUSH_STATES = {"input-required"} | TERMINAL

POLL_SECONDS = 1.0            # SSE 轮询间隔（单测可 monkeypatch）
KEEPALIVE_SECONDS = 15        # SSE 无事件时的心跳间隔
PUSH_INTERVAL_SECONDS = 15    # push 回调巡检周期


def _iso(value: datetime | None) -> str | None:
    if not value:
        return None
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")


def _ok(msg_id, result) -> dict:
    return {"jsonrpc": "2.0", "id": msg_id, "result": result}


def _err(msg_id, code: int, message: str) -> dict:
    return {"jsonrpc": "2.0", "id": msg_id, "error": {"code": code, "message": message}}


def _part_kind(part: dict) -> str:
    return str(part.get("kind") or part.get("type") or "")


def _status_message(task: Task) -> str:
    if task.state in HUMAN_REVIEW_STATES:
        review = task.ai_review if isinstance(task.ai_review, dict) else {}
        bits = []
        if review.get("verdict"):
            bits.append(f"AI 初审 {review['verdict']}（风险 {review.get('risk_level', '-')}）")
        reasons = review.get("reasons") or []
        if reasons:
            bits.append("；".join(str(x) for x in reasons[:3]))
        return "等待人工评审：" + (" · ".join(bits) if bits else "请在 AFS 评审页拍板")
    if task.state == "failed":
        attr = task.failure_attribution if isinstance(task.failure_attribution, dict) else {}
        cls = attr.get("exit_class") or "unknown"
        return f"执行失败（{cls}）：{task.note or ''}".strip()
    if task.state == "rejected":
        return f"已驳回：{task.note or ''}".strip()
    return ""


def _status_block(task: Task) -> dict:
    state = STATE_MAP.get(task.state, "unknown")
    status: dict = {"state": state}
    ts = _iso(task.finished_at or task.created_at)
    if ts:
        status["timestamp"] = ts
    text = _status_message(task)
    if text:
        ctx = task.plan_id or task.project
        status["message"] = {
            "role": "agent", "parts": [{"kind": "text", "text": text}],
            "messageId": f"{task.id}-status", "taskId": task.id, "contextId": ctx,
        }
    return status


def _artifact(task: Task) -> dict | None:
    if task.state != "accepted":
        return None
    parts = [{"kind": "text", "text": task.report_content or "（无报告）"}]
    parts.append({"kind": "data", "data": {
        "task_id": task.id, "project": task.project, "exit_code": task.exit_code,
        "merge_state": getattr(task, "merge_state", None),
        "merge_detail": getattr(task, "merge_detail", None),
        "ai_review": getattr(task, "ai_review", None),
    }})
    return {"artifactId": f"{task.id}-result", "name": "result", "parts": parts}


def _history(task: Task, limit: int) -> list[dict]:
    if limit <= 0:
        return []
    ctx = task.plan_id or task.project
    items = [{
        "role": "user", "parts": [{"kind": "text", "text": task.prompt}],
        "messageId": f"{task.id}-prompt", "taskId": task.id, "contextId": ctx,
    }]
    if task.report_content:
        items.append({
            "role": "agent", "parts": [{"kind": "text", "text": task.report_content[:4000]}],
            "messageId": f"{task.id}-report", "taskId": task.id, "contextId": ctx,
        })
    return items[-limit:]


def _to_a2a(task: Task, *, history_length: int = 20) -> dict:
    ctx = task.plan_id or task.project
    out: dict = {
        "id": task.id, "contextId": ctx, "status": _status_block(task), "kind": "task",
        "metadata": {"afs": {"project": task.project, "agent_type": task.agent_type,
                             "kind": getattr(task, "kind", "biz"),
                             "merge_state": getattr(task, "merge_state", None)}},
    }
    artifact = _artifact(task)
    if artifact:
        out["artifacts"] = [artifact]
    history = _history(task, history_length)
    if history:
        out["history"] = history
    return out


# ---------------------------------------------------------------- SSE（二期）

def _sse(payload: dict) -> str:
    return f"data: {json.dumps(payload, ensure_ascii=False)}\n\n"


def _status_event(task: Task, final: bool) -> dict:
    # v0.2.4 用 taskId；同时带 id 兼容按 Task.id 读取的客户端
    return {
        "taskId": task.id, "id": task.id,
        "contextId": task.plan_id or task.project,
        "status": _status_block(task), "final": final,
    }


def _artifact_event(task: Task) -> dict | None:
    artifact = _artifact(task)
    if not artifact:
        return None
    return {
        "taskId": task.id, "id": task.id,
        "contextId": task.plan_id or task.project,
        "artifact": artifact, "lastChunk": True,
    }


def _sse_response(request: Request, msg_id, task_id: str) -> StreamingResponse:
    """一条 SSE：先完整 Task，再状态/产物事件，终态或超时后关闭。"""

    async def gen():
        from .database import get_session_factory

        sf = get_session_factory()
        db = sf()
        try:
            task = db.get(Task, task_id)
            timeout = int(getattr(task, "timeout", 0) or 1800) if task else 1800
        finally:
            db.close()
        if not task:
            yield _sse(_err(msg_id, -32001, f"task not found: {task_id}"))
            return

        state = STATE_MAP.get(task.state, "unknown")
        yield _sse(_ok(msg_id, _to_a2a(task)))
        if state in TERMINAL:
            if state == "completed":
                frame = _artifact_event(task)
                if frame:
                    yield _sse(_ok(msg_id, frame))
            yield _sse(_ok(msg_id, _status_event(task, True)))
            return

        # 任务自身 timeout 之外再留 2 分钟余量；上限 1 小时，避免连接永久占用
        deadline = time.monotonic() + min(max(timeout, 180), 3600) + 120
        last_emit = time.monotonic()
        while True:
            if await request.is_disconnected():
                return
            if time.monotonic() >= deadline:
                yield _sse(_ok(msg_id, _status_event(task, True)))
                return
            await asyncio.sleep(POLL_SECONDS)
            db = sf()
            try:
                task = db.get(Task, task_id)
            finally:
                db.close()
            if not task:
                yield _sse(_err(msg_id, -32001, f"task not found: {task_id}"))
                return
            new_state = STATE_MAP.get(task.state, "unknown")
            if new_state == state:
                if time.monotonic() - last_emit >= KEEPALIVE_SECONDS:
                    yield ": keepalive\n\n"
                    last_emit = time.monotonic()
                continue
            state = new_state
            if state == "completed":
                frame = _artifact_event(task)
                if frame:
                    yield _sse(_ok(msg_id, frame))
            yield _sse(_ok(msg_id, _status_event(task, state in TERMINAL)))
            last_emit = time.monotonic()
            if state in TERMINAL:
                return

    return StreamingResponse(
        gen(), media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


# ------------------------------------------------------- Push（三期）

def _push_view(row: A2aPushConfig) -> dict:
    config: dict = {"url": row.url}
    if row.token:
        config["token"] = row.token
    return {"id": row.config_id, "taskId": row.a2a_task_id,
            "pushNotificationConfig": config}


def _push_task_id(params: dict) -> str:
    return str(params.get("id") or params.get("taskId") or params.get("task_id") or "").strip()


def _push_set(db: Session, user: UserSession, msg_id, params: dict):
    task_id = _push_task_id(params)
    pnc = params.get("pushNotificationConfig") or params
    url = str(pnc.get("url") or "").strip()
    if not (task_id and url):
        return _err(msg_id, -32602, "pushNotificationConfig requires id + url")
    if user.role != "supervisor":
        raise ForbiddenError("配置回调需要 supervisor 角色")
    if not db.get(Task, task_id):
        return _err(msg_id, -32001, f"task not found: {task_id}")
    row = (db.query(A2aPushConfig)
             .filter(A2aPushConfig.a2a_task_id == task_id, A2aPushConfig.url == url).first())
    if not row:
        row = A2aPushConfig(config_id=f"pnc-{uuid.uuid4().hex[:12]}",
                            a2a_task_id=task_id, url=url)
        db.add(row)
    row.token = str(pnc["token"]) if pnc.get("token") else None
    db.commit()
    return _ok(msg_id, _push_view(row))


def _push_get(db: Session, user: UserSession, msg_id, params: dict):
    if user.role != "supervisor":
        raise ForbiddenError("查看回调配置需要 supervisor 角色")
    task_id = _push_task_id(params)
    if not task_id:
        return _err(msg_id, -32602, "pushNotificationConfig/get requires id")
    config_id = params.get("pushNotificationConfigId") or params.get("configId")
    query = db.query(A2aPushConfig).filter(A2aPushConfig.a2a_task_id == task_id)
    if config_id:
        query = query.filter(A2aPushConfig.config_id == str(config_id))
    row = query.first()
    if not row:
        return _err(msg_id, -32001, f"push config not found: {task_id}")
    return _ok(msg_id, _push_view(row))


def _push_list(db: Session, user: UserSession, msg_id, params: dict):
    if user.role != "supervisor":
        raise ForbiddenError("查看回调配置需要 supervisor 角色")
    task_id = _push_task_id(params)
    if not task_id:
        return _err(msg_id, -32602, "pushNotificationConfig/list requires id")
    rows = (db.query(A2aPushConfig)
              .filter(A2aPushConfig.a2a_task_id == task_id)
              .order_by(A2aPushConfig.created_at).all())
    return _ok(msg_id, [_push_view(r) for r in rows])


def _push_delete(db: Session, user: UserSession, msg_id, params: dict):
    if user.role != "supervisor":
        raise ForbiddenError("删除回调配置需要 supervisor 角色")
    task_id = _push_task_id(params)
    config_id = params.get("pushNotificationConfigId") or params.get("configId")
    if not (task_id and config_id):
        return _err(msg_id, -32602,
                    "pushNotificationConfig/delete requires id + pushNotificationConfigId")
    row = (db.query(A2aPushConfig)
             .filter(A2aPushConfig.a2a_task_id == task_id,
                     A2aPushConfig.config_id == str(config_id)).first())
    if not row:
        return _err(msg_id, -32001, f"push config not found: {config_id}")
    db.delete(row)
    db.commit()
    return _ok(msg_id, None)


def _post_push(url: str, token: str | None, payload: dict, timeout: int = 5) -> bool:
    try:
        import httpx

        headers = {"Content-Type": "application/json"}
        if token:
            headers["X-A2A-Notification-Token"] = token
        resp = httpx.post(url, json=payload, headers=headers, timeout=timeout)
        return 200 <= resp.status_code < 300
    except Exception as exc:  # noqa: BLE001 — 回调失败不阻塞调度
        log.warning("a2a push failed url=%s: %s", url, str(exc)[:120])
        return False


def _deliver_pending(cfg, session_factory=None) -> int:
    """扫一遍未通知的状态变化并回调；返回成功投递数（单测直接调用）。"""
    from .database import get_session_factory

    sf = session_factory or get_session_factory()
    db = sf()
    sent = 0
    try:
        for row in db.query(A2aPushConfig).all():
            task = db.get(Task, row.a2a_task_id)
            if not task:
                continue
            state = STATE_MAP.get(task.state, "unknown")
            if state == row.last_state:
                continue
            if state in PUSH_STATES:
                if not _post_push(row.url, row.token, _to_a2a(task)):
                    continue  # 失败保留 last_state，下轮重试
                sent += 1
            row.last_state = state
            db.commit()
        return sent
    finally:
        db.close()


def start_push_dispatcher(interval_seconds: int = PUSH_INTERVAL_SECONDS) -> threading.Thread:
    def loop():
        while True:
            try:
                cfg = get_state().cfg
                if cfg.a2a.enabled and cfg.a2a.push_notifications:
                    _deliver_pending(cfg)
            except Exception as exc:  # noqa: BLE001
                log.warning("a2a push tick failed: %s", str(exc)[:120])
            time.sleep(interval_seconds)

    t = threading.Thread(target=loop, name="afs-a2a-push", daemon=True)
    t.start()
    return t


# ---------------------------------------------------------------- Card

def _card(request: Request) -> dict:
    cfg = get_state().cfg
    if not cfg.a2a.enabled:
        raise NotFoundError("a2a disabled")
    base = (cfg.a2a.public_base_url or str(request.base_url)).rstrip("/")
    return {
        "name": "AFS Agent Fleet Scheduler",
        "description": "组织级多机 AI 任务调度：提交任务、查询结果、人工评审闸门。",
        "url": f"{base}/a2a",
        "version": __version__,
        "protocolVersion": "0.2.4",
        "preferredTransport": "JSONRPC",
        "capabilities": {
            "streaming": bool(cfg.a2a.streaming),
            "pushNotifications": bool(cfg.a2a.push_notifications),
            "stateTransitionHistory": True,
        },
        "defaultInputModes": ["text/plain", "application/json"],
        "defaultOutputModes": ["text/plain", "application/json"],
        "skills": [
            {"id": "submit_task", "name": "提交执行任务",
             "description": "把一段需求交给 AFS 选择 agent 执行", "tags": ["code", "doc"]},
            {"id": "query_task", "name": "查询任务",
             "description": "按 taskId 查询状态与结果", "tags": ["ops"]},
            {"id": "review_task", "name": "评审任务",
             "description": "对 input-required 任务采纳/驳回", "tags": ["review"]},
            {"id": "submit_plan", "name": "创建计划",
             "description": "按设计冻结流程创建 plan 并拆解", "tags": ["plan"]},
        ],
        "securitySchemes": {
            "bearer": {"type": "http", "scheme": "bearer", "bearerFormat": "JWT"},
        },
        "security": [{"bearer": []}],
    }


@router.get("/.well-known/agent.json")
def agent_card(request: Request) -> dict:
    return _card(request)


@router.get("/.well-known/agent-card.json")
def agent_card_v1(request: Request) -> dict:
    return _card(request)


@router.post("/a2a")
def a2a_endpoint(request: Request, body: dict, db: Session = Depends(get_db),
                 user: UserSession = Depends(current_user)):
    cfg = get_state().cfg
    if not cfg.a2a.enabled:
        raise NotFoundError("a2a disabled")
    msg_id = body.get("id")
    method = body.get("method")
    params = body.get("params") or {}
    try:
        if method == "message/send":
            return _message_send(db, user, msg_id, params)
        if method == "message/stream":
            if not cfg.a2a.streaming:
                return _err(msg_id, -32004, "streaming is disabled")
            resp = _message_send(db, user, msg_id, params)
            if "error" in resp:
                return JSONResponse(resp)
            return _sse_response(request, msg_id, resp["result"]["id"])
        if method == "tasks/resubscribe":
            if not cfg.a2a.streaming:
                return _err(msg_id, -32004, "streaming is disabled")
            task_id = params.get("id") or params.get("taskId")
            if not task_id:
                return _err(msg_id, -32602, "tasks/resubscribe requires id")
            if not db.get(Task, str(task_id)):
                return _err(msg_id, -32001, f"task not found: {task_id}")
            return _sse_response(request, msg_id, str(task_id))
        if method == "tasks/get":
            task_id = params.get("id")
            if not task_id:
                return _err(msg_id, -32001, "tasks/get requires id")
            task = db.get(Task, str(task_id))
            if not task:
                return _err(msg_id, -32001, f"task not found: {task_id}")
            return _ok(msg_id, _to_a2a(task, history_length=int(params.get("historyLength", 20))))
        if method == "tasks/cancel":
            return _cancel(db, user, msg_id, params)
        if method.startswith("tasks/pushNotificationConfig/"):
            if not cfg.a2a.push_notifications:
                return _err(msg_id, -32004, "push notifications are disabled")
            sub = method.rsplit("/", 1)[-1]
            handler = {
                "set": _push_set, "get": _push_get,
                "list": _push_list, "delete": _push_delete,
            }.get(sub)
            if not handler:
                return _err(msg_id, -32601, f"method not found: {method}")
            return handler(db, user, msg_id, params)
        if msg_id is None:
            return JSONResponse({"ok": True})
        return _err(msg_id, -32601, f"method not found: {method}")
    except ForbiddenError:
        raise
    except AfsError as exc:
        if msg_id is None:
            raise
        return _err(msg_id, -32602, exc.message)


def _message_send(db: Session, user: UserSession, msg_id, params: dict):
    message = params.get("message") or {}
    parts = message.get("parts") or []
    text = "\n".join(str(p.get("text") or "") for p in parts
                     if _part_kind(p) == "text").strip()
    data: dict = {}
    for p in parts:
        if _part_kind(p) == "data" and isinstance(p.get("data"), dict):
            data.update(p["data"])
    meta = params.get("metadata") or {}
    if isinstance(meta.get("afs"), dict):
        for key, value in meta["afs"].items():
            data.setdefault(key, value)

    task_id = message.get("taskId") or message.get("task_id")
    if task_id:
        return _followup(db, user, msg_id, str(task_id), data, text)

    message_id = message.get("messageId") or message.get("message_id")
    if not message_id:
        return _err(msg_id, -32602, "message.messageId required")
    existing = db.query(A2aTask).filter(A2aTask.message_id == str(message_id)).first()
    if existing:
        task = db.get(Task, existing.afs_task_id)
        return _ok(msg_id, _to_a2a(task)) if task else _err(msg_id, -32001, "task missing")

    if user.role != "supervisor":
        raise ForbiddenError("提交任务需要 supervisor 角色")
    project_name = str(data.get("project") or "").strip()
    agent_type = str(data.get("agent_type") or "").strip()
    if not (project_name and agent_type and text):
        return _err(msg_id, -32602,
                    "需要 text part + data.project + data.agent_type")
    if not db.get(Project, project_name):
        return _err(msg_id, -32602, f"project not found: {project_name}")

    from .api.routes_task import _bind_biz_runner, _check_active_outputs
    from .common.kind_rules import classify_kind

    state = get_state()
    kind = classify_kind(text, data.get("kind"))
    assigned = _bind_biz_runner(db, state.cfg, kind, data.get("assigned_runner"))
    outputs = data.get("outputs")
    _check_active_outputs(db, project_name, outputs)
    task = state.task_queue.submit(
        db, project=project_name, agent_type=agent_type, prompt=text,
        slot_id=data.get("slot_id"), timeout=data.get("timeout"),
        assigned_runner=assigned, actor=f"a2a:{user.user}", kind=kind,
        plan_id=data.get("plan_id"), acceptance_commands=data.get("acceptance_commands"),
        outputs=outputs, inputs=data.get("inputs"),
    )
    ctx = message.get("contextId") or task.plan_id or task.project
    db.add(A2aTask(a2a_task_id=task.id, afs_task_id=task.id, context_id=ctx,
                   message_id=str(message_id)))
    db.commit()
    return _ok(msg_id, _to_a2a(task))


def _followup(db: Session, user: UserSession, msg_id, task_id: str,
              data: dict, text: str):
    task = db.get(Task, task_id)
    if not task:
        return _err(msg_id, -32001, f"task not found: {task_id}")
    if task.state not in HUMAN_REVIEW_STATES:
        return _err(msg_id, -32004,
                    f"task {task_id} is {task.state}; only input-required can accept follow-up")
    if user.role != "supervisor":
        raise ForbiddenError("评审需要 supervisor 角色")
    action = str(data.get("action") or "").strip().lower()
    note = str(data.get("note") or text or "").strip() or None
    state = get_state()
    if action == "accept":
        updated = state.review.accept(db, task_id, note=note, actor=f"a2a:{user.user}")
    elif action == "reject":
        if not note:
            return _err(msg_id, -32602, "reject requires note")
        updated = state.review.reject(db, task_id, note=note, actor=f"a2a:{user.user}")
    else:
        return _err(msg_id, -32004, "input-required task expects action=accept|reject")
    return _ok(msg_id, _to_a2a(updated))


def _cancel(db: Session, user: UserSession, msg_id, params: dict):
    task_id = params.get("id")
    if not task_id:
        return _err(msg_id, -32001, "tasks/cancel requires id")
    task = db.get(Task, str(task_id))
    if not task:
        return _err(msg_id, -32001, f"task not found: {task_id}")
    if STATE_MAP.get(task.state) in TERMINAL:
        return _err(msg_id, -32002, f"task {task_id} is already {task.state}")
    if user.role != "supervisor":
        raise ForbiddenError("取消任务需要 supervisor 角色")
    updated = get_state().task_queue.cancel(db, task.id, actor=f"a2a:{user.user}")
    return _ok(msg_id, _to_a2a(updated))
