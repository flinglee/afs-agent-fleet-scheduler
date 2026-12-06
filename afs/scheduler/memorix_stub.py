"""Memorix 协作锁/记忆客户端降级桩（阶段 1）。

阶段 1 memorix.enabled=false：全部 no-op，协作锁永远失败 → LockCoordinator 自动降级为
"无协作记忆的单机执行"（C-13）。阶段 2 以 integrations/memorix_client.py 的 HTTP MCP 版替换。
"""

from __future__ import annotations


class MemorixClientStub:
    def __init__(self, enabled: bool = False) -> None:
        self.enabled = enabled

    def healthy(self) -> bool:
        return False

    def team_lock(self, slot_id: str, task_id: str, *, ttl_minutes: int = 15) -> str | None:
        return None

    def team_unlock(self, slot_id: str, token_or_task: str) -> None:
        return None

    def health(self) -> dict:
        return {"healthy": False, "enabled": self.enabled, "endpoint": None}
