"""SSE 事件流（详设 §5.7 / M-7）。

连接推 snapshot，事件带 seq 可补发，15s keepalive。
"""

from __future__ import annotations

import asyncio
import json
from datetime import datetime, timezone

from fastapi import APIRouter, Header, Query, Request
from fastapi.responses import StreamingResponse

from ..common.auth import UserSession
from ..scheduler.event_broker import FleetEvent, broker
from .deps import current_user, get_state

router = APIRouter(tags=["stream"])


def _sse_user(authorization, token) -> UserSession:
    """EventSource 无法设置 Header，支持 ?token= 回退；两条链路仍统一到 TokenStore。"""
    if authorization and authorization.lower().startswith("bearer "):
        raw = authorization.split(None, 1)[1].strip()
    elif token:
        raw = token
    else:
        from ..common.errors import AuthError
        raise AuthError("missing token")
    return get_state().token_store.resolve(raw)


@router.get("/api/stream/events")
async def stream(
    request: Request,
    last_seq: int = Query(default=0),
    token: str | None = Query(default=None),
    authorization: str | None = Header(default=None),
):
    user = _sse_user(authorization, token)
    async def gen():
        q = broker.subscribe(user.user)
        try:
            # snapshot
            snapshot = FleetEvent(
                type="snapshot", ts=datetime.now(timezone.utc).isoformat(),
                payload={"slots": get_slots_snapshot()},
            )
            yield broker.sse_frame(snapshot)
            for e in broker.replay_since(last_seq):
                yield broker.sse_frame(e)
            while True:
                if await request.is_disconnected():
                    break
                try:
                    event = await asyncio.wait_for(q.get(), timeout=15)
                    yield broker.sse_frame(event)
                except asyncio.TimeoutError:
                    yield ": keepalive\n\n"
        finally:
            broker.unsubscribe(user.user)

    return StreamingResponse(gen(), media_type="text/event-stream",
                             headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})


def get_slots_snapshot() -> list[dict]:
    """SSE 首帧工位快照。

    必须带 db：否则只回静态配置（runner_online=False / agent_status=[]），
    前端合并快照后会把 API 拿到的在线状态覆盖成离线（P0-1 回归）。
    """
    from ..database import get_session_factory
    from .deps import get_state

    db = get_session_factory()()
    try:
        return get_state().slot_manager.list_slots(db)
    finally:
        db.close()
