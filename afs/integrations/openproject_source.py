"""OpenProject 任务来源适配器（详设 §15.2）。

REST API v3：GET /api/v3/work_packages，服务端过滤 project + status。
- **审批闸门**：只拉取 status == cfg.openproject.approved_status（默认「已批准」）的 Epic；
  未批准的一律不进 AFS，避免 AI 草稿直接开干。服务端过滤 + 客户端二次校验双保险。
- 字段映射：subject→标题、description→正文、project→AFS 项目（project_map）、priority→priority、dueDate→超时参考
- 幂等：由调用方按 (source_system='openproject', source_id) upsert（FR-13.5）
- token 走环境变量，不落明文；OP API token 用 Basic `apikey:<token>`
"""

from __future__ import annotations

import base64
import json
from datetime import datetime, timezone

import httpx

from ..common.config import AFSConfig
from .work_item_source import ExternalWorkItem, WorkItemSource


class OpenProjectSource(WorkItemSource):
    name = "openproject"

    def __init__(self, cfg: AFSConfig) -> None:
        self.cfg = cfg
        self.op = cfg.openproject
        self.base = self.op.base_url.rstrip("/")
        self._token = self.op.token
        self._status_ids: dict[str, str] = {}
        self.last_rejected: list[dict] = []   # 未批准而被拦下的工作包（审计用）

    # ---------- HTTP ----------
    def _headers(self) -> dict:
        h = {"Content-Type": "application/json", "Accept": "application/json"}
        if self._token:
            if getattr(self.op, "auth_mode", "basic") == "bearer":
                h["Authorization"] = f"Bearer {self._token}"
            else:
                raw = base64.b64encode(f"apikey:{self._token}".encode()).decode()
                h["Authorization"] = f"Basic {raw}"
        return h

    def _status_id(self, name: str) -> str | None:
        if not self._status_ids:
            r = httpx.get(f"{self.base}/api/v3/statuses", headers=self._headers(), timeout=15)
            r.raise_for_status()
            for el in r.json().get("_embedded", {}).get("elements", []):
                self._status_ids[str(el.get("name"))] = str(el.get("id"))
        return self._status_ids.get(name)

    # ---------- 拉取 ----------
    def fetch_work_items(self, since: datetime | None = None) -> list[ExternalWorkItem]:
        self.last_rejected = []
        if not self.op.enabled:
            return []

        filters: list[dict] = []
        project_ids = list(getattr(self.op, "project_ids", []) or list(self.op.project_map.keys()))
        if project_ids:
            filters.append({"project": {"operator": "=", "values": [str(p) for p in project_ids]}})

        approved = getattr(self.op, "approved_status", "已批准")
        sid = self._status_id(approved)
        if sid:
            filters.append({"status": {"operator": "=", "values": [sid]}})
        # 解析不到状态 id 时不加 status 过滤，但下面的二次校验仍然会拦住未批准的

        if since:
            filters.append({"updatedAt": {
                "operator": ">=",
                "values": [since.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")],
            }})

        params: dict = {"pageSize": 100}
        if filters:
            params["filters"] = json.dumps(filters)   # OP 要求 filters 是 JSON 字符串

        r = httpx.get(f"{self.base}/api/v3/work_packages",
                      headers=self._headers(), params=params, timeout=20)
        r.raise_for_status()

        items: list[ExternalWorkItem] = []
        for wp in r.json().get("_embedded", {}).get("elements", []):
            status_title = (((wp.get("_links") or {}).get("status") or {}).get("title")) or ""
            if status_title and status_title != approved:
                self.last_rejected.append({"id": wp.get("id"), "status": status_title,
                                           "subject": wp.get("subject", "")})
                continue
            link = (wp.get("_links") or {}).get("self", {}).get("href", "")
            pid = str(((wp.get("_links") or {}).get("project") or {}).get("href", "").rstrip("/").split("/")[-1])
            raw_desc = (wp.get("description") or {})
            desc = raw_desc.get("raw", "") if isinstance(raw_desc, dict) else str(raw_desc)
            due = wp.get("dueDate")
            items.append(ExternalWorkItem(
                source_system=self.name,
                source_id=str(wp["id"]),
                subject=wp.get("subject", ""),
                description=desc,
                project_ref=self.op.project_map.get(pid),
                agent_type="qoder",
                priority=(wp.get("priority") or "normal"),
                due_date=datetime.fromisoformat(due) if due else None,
                url=f"{self.base}/work_packages/{wp['id']}" if not link else f"{self.base}{link}",
                raw={"id": wp["id"], "project_id": pid, "status": status_title},
            ))
        return items
