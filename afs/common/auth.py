"""鉴权基础：用户 token、bcrypt 口令、Runner 服务身份短期签名 token（§5.8 / §18.2）。

三类凭据严格隔离（C-20）：
1. AFS 用户 token —— 本模块签发，内存字典，Web 用。
2. AI CLI 登录态 —— AFS 不碰（Runner 侧适配器直接使用本机登录态）。
3. Git 凭证 —— 系统 credential，AFS 不碰。
"""

from __future__ import annotations

import secrets
import time
import uuid
from dataclasses import dataclass

import bcrypt
import jwt

from .config import AFSConfig
from .enums import RunnerScope
from .errors import AuthError, ForbiddenError, StaleLeaseError

ALGORITHM = "HS256"
AUDIENCE = "afs-scheduler"


def hash_password(password: str) -> str:
    return bcrypt.hashpw(password.encode("utf-8"), bcrypt.gensalt()).decode("utf-8")


def verify_password(password: str, password_hash: str) -> bool:
    try:
        return bcrypt.checkpw(password.encode("utf-8"), password_hash.encode("utf-8"))
    except (ValueError, TypeError):
        return False


@dataclass
class UserSession:
    user: str
    role: str
    expire_at: float


class TokenStore:
    """用户 token 内存字典（阶段 1 可接受，重启需重新登录；详设 §4.5）。"""

    def __init__(self, ttl_hours: int = 8) -> None:
        self._ttl = ttl_hours * 3600
        self._tokens: dict[str, UserSession] = {}

    def issue(self, user: str, role: str) -> str:
        token = secrets.token_urlsafe(32)
        self._tokens[token] = UserSession(user, role, time.time() + self._ttl)
        return token

    def resolve(self, token: str) -> UserSession:
        sess = self._tokens.get(token)
        if not sess:
            raise AuthError("invalid token")
        if time.time() > sess.expire_at:
            self._tokens.pop(token, None)
            raise AuthError("token expired")
        return sess

    def revoke(self, token: str) -> None:
        self._tokens.pop(token, None)


def require_role(session: UserSession, *allowed: str) -> None:
    if session.role not in allowed:
        raise ForbiddenError(f"role {session.role} not in {allowed}")


# 角色镜头（README「一个引擎多角色视图」）：
# - supervisor：唯一有执行权限的角色（派单/采纳/驳回/系统管理）。
# - 其余角色都是只读镜头：决定「能看到什么」与「数据过滤范围」，不提升执行权限。
#   写操作统一由 require_supervisor 守门，镜头角色天然被拒。
EXEC_ROLES = frozenset({"supervisor"})
VIEW_ROLES = frozenset({"boss", "manager", "pm", "architect", "dev", "ops"})
ALL_ROLES = EXEC_ROLES | VIEW_ROLES | frozenset({"worker"})

# 镜头可见导航（前端据此过滤；后端仅用它做数据过滤，不控制写操作）
ROLE_VIEWS: dict[str, dict] = {
    "supervisor": {"nav": ["dashboard", "plans", "tasks", "review", "slots", "projects", "manage"],
                   "scope": "all", "label": "SUPERVISOR"},
    "boss": {"nav": ["dashboard", "review"], "scope": "all", "label": "老板"},
    "manager": {"nav": ["dashboard", "plans", "review", "slots", "projects"], "scope": "all", "label": "项目经理"},
    "pm": {"nav": ["plans", "review"], "scope": "all", "label": "产品经理"},
    "architect": {"nav": ["dashboard", "plans", "review"], "scope": "all", "label": "架构"},
    "dev": {"nav": ["review", "slots", "tasks"], "scope": "all", "label": "开发/测试"},
    "ops": {"nav": ["dashboard", "slots", "manage"], "scope": "all", "label": "运维"},
    "worker": {"nav": ["slots"], "scope": "owned", "label": "WORKER"},
}


def can_view_all(role: str) -> bool:
    """是否可查看全部数据（镜头角色可看；worker 只能看自己领取的）。"""
    return ROLE_VIEWS.get(role, ROLE_VIEWS["worker"])["scope"] == "all"


def role_view(role: str) -> dict:
    return ROLE_VIEWS.get(role, ROLE_VIEWS["worker"])


def assert_owned_or_forbidden(
    session: UserSession, *, owner: str | None, task_id: str | None = None, slot_id: str | None = None
) -> None:
    """资源归属校验（FR-8.6）：执行/镜头角色可看全部，worker 仅本人资源。"""
    if can_view_all(session.role):
        return
    if owner is None or owner != session.user:
        target = task_id or slot_id or "resource"
        raise ForbiddenError(f"user {session.user} does not own {target}")


def issue_runner_token(cfg: AFSConfig, runner_id: str, epoch: int = 1, ttl_minutes: int | None = None) -> str:
    """签发 Runner 短期签名 token（claims: sub/aud/scope/jti/kid/iat/exp/epoch）。"""
    key = cfg.runner.token_signing_key
    if not key:
        raise RuntimeError("runner token signing key not configured (env: %s)" % cfg.runner.token_signing_key_env)
    now = int(time.time())
    ttl = (ttl_minutes or cfg.runner.token_ttl_minutes) * 60
    payload = {
        "sub": runner_id,
        "aud": AUDIENCE,
        "scope": [s.value for s in RunnerScope],
        "jti": uuid.uuid4().hex,
        "kid": "v1",
        "iat": now,
        "exp": now + ttl,
        "epoch": epoch,
    }
    return jwt.encode(payload, key, algorithm=ALGORITHM)


@dataclass
class RunnerIdentity:
    runner_id: str
    scope: set[str]
    jti: str
    kid: str
    epoch: int


def verify_runner_token(
    cfg: AFSConfig, token: str, *, required_scope: RunnerScope | None = None, is_revoked=None
) -> RunnerIdentity:
    """校验 Runner token：签名/受众/过期/吊销/scope；失败抛 AuthError/ForbiddenError。"""
    key = cfg.runner.token_signing_key
    if not key:
        raise RuntimeError("runner token signing key not configured")
    try:
        payload = jwt.decode(token, key, algorithms=[ALGORITHM], audience=AUDIENCE)
    except jwt.ExpiredSignatureError as exc:
        raise AuthError("runner token expired") from exc
    except jwt.InvalidTokenError as exc:
        raise AuthError("invalid runner token") from exc

    jti = payload.get("jti", "")
    if is_revoked is not None and is_revoked(jti):
        raise AuthError("runner token revoked")
    scope = set(payload.get("scope", []))
    if required_scope and required_scope.value not in scope:
        raise ForbiddenError(f"runner scope missing: {required_scope.value}")
    return RunnerIdentity(
        runner_id=payload["sub"],
        scope=scope,
        jti=jti,
        kid=payload.get("kid", "v1"),
        epoch=int(payload.get("epoch", 1)),
    )


def check_fencing(task, *, runner_id: str, attempt: int, lease_token: str) -> None:
    """fencing 校验（§5.3）：claimed_by/attempt/lease_token 全匹配，否则拒绝旧 attempt。"""
    if (
        task.claimed_by != runner_id
        or task.attempt != attempt
        or task.lease_token != lease_token
    ):
        raise StaleLeaseError(
            "stale lease or attempt",
            detail={
                "task_id": getattr(task, "id", None),
                "expected_attempt": task.attempt,
                "got_attempt": attempt,
            },
        )
