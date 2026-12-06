"""Memorix 真实 HTTP MCP 客户端（SRS v1.1 FR-12 / 详设 §13）。

接口与 scheduler/memorix_stub.py 的 MemorixClientStub 对齐，可在 deps.py 中按
cfg.memorix.enabled 无缝替换。所有网络失败只降级、不抛异常，保证记忆服务不可达
不阻断派单/评审主流程（FR-12.7 / NFR-11）；连续失败触发 60s 熔断（NFR-11）。
"""

from __future__ import annotations

import json
import logging
import time
from itertools import count

import httpx

from ..common.config import MemorixConfig

logger = logging.getLogger(__name__)


class MemorixHTTPClient:
    """同步 httpx 版 Memorix HTTP MCP 客户端，失败一律降级。"""

    _BREAK_SECONDS = 60.0
    _BRIEF_LIMIT = 8000

    def __init__(self, cfg: MemorixConfig) -> None:
        self.cfg = cfg
        self.enabled = cfg.enabled
        self.endpoint = cfg.endpoint
        self.health_url = cfg.health_url
        self.last_error: str | None = None
        self._ids = count(1)
        self._failures = 0
        self._opened_at: float | None = None

    # ---------- 熔断 ----------
    def _breaker_open(self) -> bool:
        if self._opened_at is None:
            return False
        if time.monotonic() - self._opened_at >= self._BREAK_SECONDS:
            self._opened_at = None
            self._failures = 0
            return False
        return True

    def _record_failure(self, msg: str) -> None:
        self.last_error = msg
        self._failures += 1
        if self._failures >= max(1, self.cfg.circuit_breaker_threshold):
            if self._opened_at is None:
                logger.warning("Memorix 连续失败 %d 次，熔断 %.0fs", self._failures, self._BREAK_SECONDS)
            self._opened_at = time.monotonic()

    def _record_success(self) -> None:
        self._failures = 0
        self._opened_at = None
        self.last_error = None

    def _max_attempts(self) -> int:
        return max(1, self.cfg.retry_max + 1)

    # ---------- 公共契约（与 MemorixClientStub 一致） ----------
    def healthy(self) -> bool:
        attempts = self._max_attempts()
        for attempt in range(attempts):
            if self._breaker_open():
                return False
            try:
                with httpx.Client(timeout=self.cfg.timeout_seconds) as client:
                    resp = client.get(self.health_url, headers=self._headers())
                if not 200 <= resp.status_code < 300:
                    raise RuntimeError(f"health HTTP {resp.status_code}")
                data = resp.json()
                if not isinstance(data, dict):
                    raise ValueError("health 响应不是 JSON 对象")
                self._record_success()
                return data.get("status") != "unavailable"
            except Exception as exc:
                self._record_failure(f"health: {exc}")
                if attempt < attempts - 1:
                    time.sleep(0.2 * (2 ** attempt))
        return False

    def health(self) -> dict:
        if not self.healthy():
            return {
                "status": "unavailable", "healthy": False, "enabled": self.enabled,
                "endpoint": self.endpoint, "last_error": self.last_error,
            }
        try:
            with httpx.Client(timeout=self.cfg.timeout_seconds) as client:
                resp = client.get(self.health_url, headers=self._headers())
            data = resp.json()
            if not isinstance(data, dict):
                data = {"status": str(data)}
        except Exception as exc:
            self._record_failure(f"health body: {exc}")
            return {
                "status": "unavailable", "healthy": False, "enabled": self.enabled,
                "endpoint": self.endpoint, "last_error": str(exc),
            }
        data.setdefault("healthy", True)
        data.setdefault("endpoint", self.endpoint)
        return data

    def team_lock(self, slot_id: str, task_id: str, *, ttl_minutes: int = 15) -> str | None:
        """best-effort 协作锁；失败返回 None，绝不阻断主锁。"""
        text = self._call_tool("team_file_lock", {
            "slotId": slot_id, "taskId": task_id, "ttlMinutes": ttl_minutes,
        })
        return self._token_from_text(text)

    def team_unlock(self, slot_id: str, token_or_task: str) -> None:
        self._call_tool("team_file_unlock", {"slotId": slot_id, "tokenOrTask": token_or_task})

    # ---------- FR-12.5 / 12.6 / 12.16 ----------
    def session_start(self, project_root: str, agent: str = "afs") -> bool:
        return self._call_tool("memorix_session_start", {
            "projectRoot": project_root, "agent": agent,
        }) is not None

    def project_context(self, task: str) -> str:
        text = self._call_tool("memorix_project_context", {"task": task})
        return text[: self._BRIEF_LIMIT] if text else ""

    def store(self, observation: dict) -> bool:
        return self._call_tool("memorix_store", observation) is not None

    def session_context(self, limit: int = 3) -> str:
        return self._call_tool("memorix_session_context", {"limit": limit}) or ""

    # ---------- HTTP MCP ----------
    def _headers(self) -> dict[str, str]:
        return {
            "Authorization": f"Bearer {self.cfg.auth_token}",
            "Content-Type": "application/json",
            "Accept": "application/json, text/event-stream",
        }

    def _call_tool(self, name: str, arguments: dict) -> str | None:
        body = {
            "jsonrpc": "2.0", "id": next(self._ids), "method": "tools/call",
            "params": {"name": name, "arguments": arguments},
        }
        attempts = self._max_attempts()
        for attempt in range(attempts):
            if self._breaker_open():
                return None
            try:
                with httpx.Client(timeout=self.cfg.timeout_seconds) as client:
                    resp = client.post(self.cfg.endpoint, headers=self._headers(), json=body)
                if not 200 <= resp.status_code < 300:
                    raise RuntimeError(f"{name} HTTP {resp.status_code}")
                text = self._extract_text(resp)
                self._record_success()
                return text
            except Exception as exc:
                self._record_failure(f"{name}: {exc}")
                if attempt < attempts - 1:
                    time.sleep(0.2 * (2 ** attempt))
        return None

    @staticmethod
    def _extract_text(resp: httpx.Response) -> str:
        ctype = resp.headers.get("content-type", "")
        if "text/event-stream" in ctype:
            payload = None
            for line in resp.text.splitlines():
                if not line.startswith("data:"):
                    continue
                chunk = line[5:].strip()
                if not chunk:
                    continue
                try:
                    payload = json.loads(chunk)
                except json.JSONDecodeError:
                    continue
            if payload is None:
                raise ValueError("SSE 响应无有效 data JSON")
        else:
            payload = resp.json()

        if not isinstance(payload, dict):
            raise ValueError("MCP 响应不是 JSON 对象")
        if payload.get("error"):
            raise RuntimeError(str(payload["error"]))

        result = payload.get("result")
        content = result.get("content") if isinstance(result, dict) else None
        if not isinstance(content, list):
            content = payload.get("content") if isinstance(payload.get("content"), list) else []
        if content and isinstance(content[0], dict) and "text" in content[0]:
            return str(content[0]["text"])
        return json.dumps(result if result is not None else payload, ensure_ascii=False)

    @staticmethod
    def _token_from_text(text: str | None) -> str | None:
        if not text or not text.strip():
            return None
        raw = text.strip()
        try:
            obj = json.loads(raw)
        except json.JSONDecodeError:
            return raw
        if isinstance(obj, str):
            return obj or None
        if isinstance(obj, dict):
            for key in ("token", "lockToken", "lock_token", "id"):
                value = obj.get(key)
                if isinstance(value, str) and value:
                    return value
        return raw
