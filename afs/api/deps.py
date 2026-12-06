"""FastAPI 依赖注入：应用状态 + 双链路鉴权（详设 §5.8）。

- Web 用户链路：Bearer 用户 token → UserSession → require_role。
- Runner 服务链路：Bearer 短期签名 token → RunnerIdentity → scope 校验。
两条链路凭据互不通用（§5.8 / C-23）。
"""

from __future__ import annotations

from dataclasses import dataclass, field

from fastapi import Depends, Header, Request

from ..common.auth import TokenStore, UserSession, verify_runner_token, require_role as _require_role
from ..common.config import AFSConfig
from ..common.enums import RunnerScope
from ..common.errors import AfsError, AuthError, ForbiddenError
from ..database import get_db
from ..scheduler.event_broker import broker
from ..scheduler.lock_coordinator import LockCoordinator
from ..scheduler.lock_manager import LockManager
from ..scheduler.memorix_stub import MemorixClientStub
from ..scheduler.project_manager import ProjectManager
from ..scheduler.result_collector import ResultCollector
from ..scheduler.review import Review
from ..scheduler.slot_manager import SlotManager
from ..scheduler.source_sync import SourceSync
from ..scheduler.task_queue import TaskQueue
from ..integrations.openproject_source import OpenProjectSource
from ..integrations.openproject_writer import OpenProjectWriter
from ..integrations.memorix_client import MemorixHTTPClient
from ..planner import PlannerService
from ..planner.ai_reviewer import AIReviewer
from ..planner.decomposer import Decomposer
from ..planner.dispatcher import Dispatcher
from ..planner.reporter import Reporter


@dataclass
class AppState:
    cfg: AFSConfig
    token_store: TokenStore
    task_queue: TaskQueue
    slot_manager: SlotManager
    project_manager: ProjectManager
    result_collector: ResultCollector
    review: Review
    source_sync: SourceSync
    lock_manager: LockManager
    lock_coordinator: LockCoordinator
    memorix: MemorixClientStub | MemorixHTTPClient
    openproject: OpenProjectSource | None = None
    openproject_writer: OpenProjectWriter | None = None
    planner: PlannerService | None = None  # v1.1 FR-14
    revoked_jti: set[str] = field(default_factory=set)


_state: AppState | None = None


def init_state(cfg: AFSConfig) -> AppState:
    global _state
    # v1.1 FR-12：按 enabled 切换真实 HTTP MCP 客户端（失败全降级，不阻断）
    memorix = MemorixHTTPClient(cfg.memorix) if cfg.memorix.enabled else MemorixClientStub(enabled=False)
    fleet = LockManager(cfg)
    from ..database import get_session_factory

    coord = LockCoordinator(cfg, fleet, memorix if cfg.memorix.enabled else None,
                            db_factory=get_session_factory)
    state = AppState(
        cfg=cfg,
        token_store=TokenStore(cfg.web.token_ttl_hours),
        task_queue=TaskQueue(cfg),
        slot_manager=SlotManager(cfg),
        project_manager=ProjectManager(cfg),
        result_collector=ResultCollector(cfg),
        review=Review(cfg),
        source_sync=SourceSync(),
        openproject=OpenProjectSource(cfg),
        openproject_writer=OpenProjectWriter(cfg),
        lock_manager=fleet,
        lock_coordinator=coord,
        memorix=memorix,
    )
    # v1.1 FR-14：planner 同进程注入（不另起服务、不走 HTTP 自调用）
    state.planner = PlannerService(
        task_queue=state.task_queue, slot_manager=state.slot_manager,
        decomposer=Decomposer(cfg), dispatcher=Dispatcher(state.task_queue),
        ai_reviewer=AIReviewer(cfg), reporter=Reporter(), memorix=memorix,
    )
    _state = state
    return _state


def get_state() -> AppState:
    if _state is None:
        raise RuntimeError("app state not initialized")
    return _state


def get_cfg() -> AFSConfig:
    return get_state().cfg


def _bearer(authorization: str | None) -> str:
    if not authorization or not authorization.lower().startswith("bearer "):
        raise AuthError("missing bearer token")
    return authorization.split(None, 1)[1].strip()


def current_user(authorization: str | None = Header(default=None)) -> UserSession:
    token = _bearer(authorization)
    return get_state().token_store.resolve(token)


def require_supervisor(user: UserSession = Depends(current_user)) -> UserSession:
    _require_role(user, "supervisor")
    return user


def require_runner(
    authorization: str | None = Header(default=None),
    scope: RunnerScope | None = None,
) -> object:
    """Runner 服务链路：解析短期签名 token + scope + 吊销。"""
    token = _bearer(authorization)
    state = get_state()
    identity = verify_runner_token(
        state.cfg, token, required_scope=scope,
        is_revoked=lambda jti: jti in state.revoked_jti,
    )
    return identity
