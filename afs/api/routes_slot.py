"""工位路由：列表、释放锁、agents/config UI。"""

from __future__ import annotations

import json
import httpx
from fastapi import APIRouter, Depends
from sqlalchemy.orm import Session

from ..common.auth import UserSession, assert_owned_or_forbidden
from ..common.enums import AgentType
from ..common.errors import NotFoundError
from ..database import get_db
from .deps import current_user, get_state, require_supervisor
from .schemas import TaskVO

router = APIRouter(tags=["slot"])


@router.get("/api/slot/list")
def list_slots(db: Session = Depends(get_db),
               user: UserSession = Depends(current_user)) -> list[dict]:
    return get_state().slot_manager.list_slots(db)


@router.post("/api/slot/parse-text")
def parse_slot_text(body: dict, user: UserSession = Depends(require_supervisor)) -> dict:
    """自然语言描述 → 解析成 slot 参数预览（经 llm-gateway）；不创建，前端确认后调 /create。"""
    import re
    text = str(body.get("text", "")).strip()
    if not text:
        return {"error": "text required"}
    # 从描述里抽机器 IP（100.x / 192.168.x），生成登录台 URL
    ipm = re.search(r"\b(100\.\d+\.\d+\.\d+|192\.168\.\d+\.\d+|\d{1,3}(?:\.\d{1,3}){3})\b", text)
    agent_url = f"http://{ipm.group(1)}:8050" if ipm else None
    cfg = get_state().cfg
    gw = cfg.llm_gateway
    known_hosts = [s.runner_host for s in cfg.slots] or ["PC-A", "PC-B"]
    fallback = {"slot_id": "", "runner_host": known_hosts[0], "label": text[:40],
                "caps": ["code"], "agent_type": "qoder", "group": "default",
                "agent_url": agent_url}
    if not gw.enabled:
        return {**fallback, "source": "fallback"}
    try:
        system = (
            "你是 AFS 工位管理员。把用户的中文描述解析为工位(JSON)，只输出 JSON 对象，字段："
            "slot_id(英文短名如 slot-06), runner_host(机器名如 PC-A/PC-B/01-Asus，取用户提到的), "
            "label(中文显示名), caps(数组 code|test|doc|ops), agent_type(qoder|qwen_code|codebuddy|doubao_api), group。"
            "不要输出其它文字。"
        )
        headers = {"Content-Type": "application/json"}
        if gw.token:
            headers["Authorization"] = f"Bearer {gw.token}"
        r = httpx.post(
            f"{gw.base_url.rstrip('/')}/v1/chat/completions", headers=headers,
            json={"model": gw.decompose_model,
                  "messages": [{"role": "system", "content": system}, {"role": "user", "content": text}],
                  "temperature": 0.2}, timeout=gw.timeout_seconds)
        r.raise_for_status()
        content = r.json()["choices"][0]["message"]["content"]
        content = content.strip().removeprefix("```json").removeprefix("```").removesuffix("```").strip()
        d = json.loads(content)
        allowed_agents = {"qoder", "qwen_code", "codebuddy", "doubao_api"}
        at = str(d.get("agent_type", "qoder")).lower()
        return {
            "slot_id": str(d.get("slot_id", "")).strip(),
            "runner_host": str(d.get("runner_host") or known_hosts[0]),
            "label": str(d.get("label") or text[:40]),
            "caps": [c for c in (d.get("caps") or ["code"]) if c in ("code", "test", "doc", "ops")],
            "agent_type": at if at in allowed_agents else "qoder",
            "group": str(d.get("group") or "default"),
            "agent_url": agent_url or str(d.get("agent_url") or "").strip() or None,
            "source": "gateway",
        }
    except Exception:
        return {**fallback, "source": "fallback"}


@router.post("/api/slot/create")
def create_slot(body: dict, db: Session = Depends(get_db),
                user: UserSession = Depends(require_supervisor)) -> dict:
    return get_state().slot_manager.create_slot(
        db, slot_id=body.get("slot_id", ""), runner_host=body.get("runner_host", "unassigned"),
        caps=body.get("caps"), group=body.get("group", "default"),
        agent_type=body.get("agent_type"), label=body.get("label"),
        agent_url=body.get("agent_url"), actor=user.user)


@router.put("/api/slot/{slot_id}/rename")
def rename_slot(slot_id: str, body: dict, db: Session = Depends(get_db),
                user: UserSession = Depends(require_supervisor)) -> dict:
    return get_state().slot_manager.rename_slot(
        db, slot_id=slot_id, label=body.get("label", ""), actor=user.user)


@router.put("/api/slot/{slot_id}/enabled")
def set_slot_enabled(slot_id: str, body: dict, db: Session = Depends(get_db),
                     user: UserSession = Depends(require_supervisor)) -> dict:
    """派单开关：禁用/启用某工位（额度耗尽时禁用，派单自动跳过）。"""
    return get_state().slot_manager.set_enabled(
        db, slot_id=slot_id, enabled=bool(body.get("enabled", True)), actor=user.user)


@router.delete("/api/slot/{slot_id}")
def delete_slot(slot_id: str, db: Session = Depends(get_db),
                user: UserSession = Depends(require_supervisor)) -> dict:
    return get_state().slot_manager.delete_slot(db, slot_id=slot_id, actor=user.user)


@router.post("/api/slot/release-lock")
def release_lock(body: dict, db: Session = Depends(get_db),
                 user: UserSession = Depends(require_supervisor)) -> dict:
    slot_id = body.get("slot_id")
    if not slot_id:
        raise NotFoundError("slot_id required")
    state = get_state()
    # 精确清理协作锁 → 再清主锁（§5.1.1）
    task_id = state.slot_manager._task_ids.get(slot_id)
    state.lock_coordinator.reclaim(slot_id, task_id, "manual_unlock")
    state.slot_manager.reset(slot_id)
    return {"slot_id": slot_id, "released": True}


@router.get("/api/agents")
def list_agents(user: UserSession = Depends(current_user)) -> list[dict]:
    return [
        {"agent_type": a.value, "label": a.value.replace("_", " ").title()}
        for a in AgentType
    ]


@router.get("/api/config/ui")
def config_ui(user: UserSession = Depends(current_user)) -> dict:
    cfg = get_state().cfg
    from ..common.auth import role_view
    return {
        "slots": [{"slot_id": s.slot_id, "runner_host": s.runner_host} for s in cfg.slots],
        "roles": {"supervisors": cfg.supervisors, "workers": cfg.workers},
        "view": role_view(user.role),  # 当前角色镜头：导航可见性 + 数据范围
        "can_execute": user.role == "supervisor",  # 写操作权限：只有 supervisor
        "limits": {
            "max_concurrent_per_runner": cfg.max_concurrent_per_runner,
            "memory_mb_per_agent": cfg.memory_mb_per_agent,
            "task_timeout_seconds": cfg.task_timeout_seconds,
        },
    }
