"""AFS 领域错误类型。

错误分类对应详设 §6.1；带 HTTP 语义的字段便于 API 层统一映射。
"""

from __future__ import annotations


class AfsError(Exception):
    """所有 AFS 业务错误基类。"""

    code = "afs_error"
    http_status = 500

    def __init__(self, message: str = "", *, detail: dict | None = None) -> None:
        self.message = message
        self.detail = detail or {}
        super().__init__(message or self.code)


class AuthError(AfsError):
    code = "unauthorized"
    http_status = 401


class ForbiddenError(AfsError):
    code = "forbidden"
    http_status = 403


class ConflictError(AfsError):
    code = "conflict"
    http_status = 409


class NotFoundError(AfsError):
    code = "not_found"
    http_status = 404


class ValidationError(AfsError):
    code = "validation_error"
    http_status = 422


class ConfigError(AfsError):
    """服务端配置缺失（如 webhook secret 未设置），调用方重试也不会成功。"""

    code = "config_error"
    http_status = 503


class LockConflict(ConflictError):
    code = "lock_conflict"


class StaleLeaseError(ConflictError):
    """fencing 失败：attempt/lease_token 不匹配（旧 attempt 迟到）。"""

    code = "stale_lease"


class InvalidTransition(AfsError):
    code = "invalid_transition"
    http_status = 409


class PathViolation(ForbiddenError):
    code = "path_violation"


class CliNotAuthenticated(AfsError):
    """CLI 登录态缺失：请开发者在本机重新登录对应 agent。"""

    code = "cli_not_authenticated"

    def __init__(self, agent: str, host: str) -> None:
        self.agent = agent
        self.host = host
        super().__init__(
            f"请在 {host} 重新登录 {agent}",
            detail={"agent": agent, "host": host},
        )
