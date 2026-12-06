"""一次性 bundle 分发（P2-7.3）。

控制面把 GitLab main 打成 git bundle，用随机 token 暴露给执行机下载；
token 短 TTL、单次使用，避免把仓库 token 下发到 Runner。
"""

from __future__ import annotations

import secrets
import threading
import time

_TTL_SECONDS = 600
_STORE: dict[str, tuple[bytes, float]] = {}
_LOCK = threading.Lock()


def put(data: bytes, ttl_seconds: int = _TTL_SECONDS) -> str:
    token = secrets.token_urlsafe(24)
    with _LOCK:
        _expire_locked()
        _STORE[token] = (data, time.time() + max(30, ttl_seconds))
    return token


def get(token: str) -> bytes | None:
    with _LOCK:
        _expire_locked()
        item = _STORE.get(token)
    if not item:
        return None
    data, expires = item
    return data if time.time() < expires else None


def discard(token: str) -> None:
    with _LOCK:
        _STORE.pop(token, None)


def _expire_locked() -> None:
    now = time.time()
    for key in [k for k, (_, exp) in _STORE.items() if exp <= now]:
        _STORE.pop(key, None)
