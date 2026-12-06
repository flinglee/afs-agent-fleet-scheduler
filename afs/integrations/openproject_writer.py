"""OpenProject 回写器：把 AFS 的任务流转写回 OP 看板（EPIC #89）。

- 采纳/驳回 → 在 Epic 上留一条评论（谁审的、结果、耗时/说明）
- 采纳 → percentDone 按"该 Epic 下已采纳任务 / 全部任务"的比例回写
- 失败一律吞掉并记 warning：回写故障不能影响任务执行与评审（重试由调用方决定）
"""

from __future__ import annotations

import base64
import logging

import httpx

from ..common.config import AFSConfig

log = logging.getLogger(__name__)


class OpenProjectWriter:
    def __init__(self, cfg: AFSConfig) -> None:
        self.cfg = cfg
        self.op = cfg.openproject
        self.base = self.op.base_url.rstrip("/")
        self._token = self.op.token
        self._status_ids: dict[str, str] | None = None

    def _headers(self) -> dict:
        h = {"Content-Type": "application/json", "Accept": "application/json"}
        if self._token:
            if getattr(self.op, "auth_mode", "basic") == "bearer":
                h["Authorization"] = f"Bearer {self._token}"
            else:
                raw = base64.b64encode(f"apikey:{self._token}".encode()).decode()
                h["Authorization"] = f"Basic {raw}"
        return h

    @property
    def enabled(self) -> bool:
        return bool(self.op.enabled and getattr(self.op, "writeback", True))

    def create_work_package(self, *, project_id: str, subject: str, description: str,
                            task_id: str | None = None) -> dict:
        """在 OP 项目下新建一个 work package（Task 类型），用于把 AFS 拆解任务推回需求侧看板。

        失败抛异常（由调用方决定吞不吞）；成功返回 {"id":..., "url":...}。
        """
        if not self.enabled:
            raise RuntimeError("openproject writer not enabled")
        payload = {
            "subject": subject,
            "description": {"format": "markdown", "raw": description},
            "_links": {
                "project": {"href": f"/api/v3/projects/{project_id}"},
                "type": {"href": "/api/v3/types/1"},   # 1 = Task（OP 默认）
            },
        }
        r = httpx.post(f"{self.base}/api/v3/work_packages", json=payload,
                       headers=self._headers(), timeout=20)
        r.raise_for_status()
        d = r.json()
        return {"id": str(d.get("id")),
                "subject": d.get("subject"),
                "url": f"{self.base}/work_packages/{d.get('id')}"}

    def status_id(self, name: str) -> str | None:
        if self._status_ids is None:
            r = httpx.get(f"{self.base}/api/v3/statuses", headers=self._headers(), timeout=15)
            r.raise_for_status()
            self._status_ids = {str(el.get("name")): str(el.get("id"))
                                for el in r.json().get("_embedded", {}).get("elements", [])}
        return self._status_ids.get(name)

    def patch_work_package(self, wp_id: str | int, *, percent: int | None = None,
                           comment: str | None = None, status: str | None = None) -> dict:
        """改写单个工作包；返回 {ok, http, error}。"""
        if not self.enabled:
            return {"ok": False, "http": None, "error": "writeback disabled"}
        try:
            cur = httpx.get(f"{self.base}/api/v3/work_packages/{wp_id}",
                            headers=self._headers(), timeout=15)
            cur.raise_for_status()
            body: dict = {"lockVersion": cur.json().get("lockVersion", 0)}
            if percent is not None:
                body["percentageDone"] = max(0, min(100, int(percent)))
            if comment:
                body["comment"] = {"raw": comment}
            if status:
                sid = self.status_id(status)
                if not sid:
                    return {"ok": False, "http": None, "error": f"status not found: {status}"}
                body.setdefault("_links", {})["status"] = {"href": f"/api/v3/statuses/{sid}"}
            r = httpx.patch(f"{self.base}/api/v3/work_packages/{wp_id}",
                            headers=self._headers(), json=body, timeout=20)
            ok = r.status_code in (200, 201)
            return {"ok": ok, "http": r.status_code,
                    "error": None if ok else r.text[:300]}
        except Exception as e:  # noqa: BLE001 —— 回写是旁路，不能抛出影响主流程
            log.warning("openproject writeback failed wp=%s: %s", wp_id, e)
            return {"ok": False, "http": None, "error": str(e)}

    def report_review(self, wp_id: str, *, task_id: str, action: str,
                      actor: str | None = None, note: str | None = None,
                      percent: int | None = None) -> dict:
        """评审结果回写：accepted / rejected / 其它动作。"""
        prefix = getattr(self.op, "comment_prefix", "[AFS]")
        who = actor or "supervisor"
        text = f"{prefix} 任务 `{task_id}` {action}，审阅人：{who}"
        if note:
            text += f"，意见：{note[:300]}"
        return self.patch_work_package(wp_id, percent=percent, comment=text)
