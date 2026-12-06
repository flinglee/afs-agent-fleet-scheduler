"""GitLab 建项目客户端（详设 §18.6，FR-1.5）。

专用最小权限 token（仅建仓），按 namespace+path 幂等，审计 project id。
token 从配置的环境变量名读取，绝不写日志/配置明文/git。
"""

from __future__ import annotations

import httpx
from sqlalchemy.orm import Session

from ..common.config import AFSConfig
from ..common.errors import AfsError
from ..scheduler.audit import audit


class GitlabClient:
    def __init__(self, cfg: AFSConfig) -> None:
        self.cfg = cfg
        self.base = cfg.gitlab.api_base.rstrip("/")
        self._token = cfg.gitlab.token

    def available(self) -> bool:
        return bool(self._token)

    def _headers(self) -> dict[str, str]:
        if not self._token:
            raise AfsError("gitlab token not configured (env %s)" % self.cfg.gitlab.token_env)
        return {"PRIVATE-TOKEN": self._token, "Content-Type": "application/json"}

    def find_project(self, namespace: str, path: str) -> int | None:
        """按完整路径查仓库是否存在，存在返回 id（幂等）。"""
        full = f"{namespace}/{path}"
        r = httpx.get(
            f"{self.base}/projects/{httpx.URL(full).path.lstrip('/')}",
            headers=self._headers(), timeout=10,
        )
        if r.status_code == 200:
            return r.json().get("id")
        if r.status_code == 404:
            return None
        raise AfsError(f"gitlab lookup failed: HTTP {r.status_code}")

    def create_project(
        self, db: Session, *, path: str, namespace: str | None = None,
        visibility: str = "private", actor: str | None = None,
    ) -> tuple[int, bool]:
        """建仓库：返回 (project_id, created)；已存在则复用（created=False）。不写 token 日志。"""
        ns = namespace or self.cfg.gitlab.default_namespace
        existing = self.find_project(ns, path)
        if existing is not None:
            audit(db, "gitlab.project_reused", actor=actor, target=f"{ns}/{path}",
                  detail=f"gitlab_project_id={existing}")
            return existing, False

        r = httpx.post(
            f"{self.base}/projects",
            headers=self._headers(),
            json={
                "name": path,
                "path": path,
                "namespace_id": self._resolve_namespace_id(ns),
                "visibility": visibility,
                "initialize_with_readme": True,
            },
            timeout=15,
        )
        if r.status_code == 201:
            pid = r.json()["id"]
            audit(db, "gitlab.project_created", actor=actor, target=f"{ns}/{path}",
                  detail=f"gitlab_project_id={pid}")
            return pid, True
        raise AfsError(f"gitlab create failed: HTTP {r.status_code}: {r.text[:200]}")

    def _resolve_namespace_id(self, namespace: str) -> int | None:
        """namespace 传路径时先查 id；纯数字直接用。查不到则返回 None（GitLab 用当前用户命名空间）。"""
        if namespace.isdigit():
            return int(namespace)
        r = httpx.get(f"{self.base}/namespaces/{namespace}", headers=self._headers(), timeout=10)
        if r.status_code == 200:
            return r.json().get("id")
        return None

    def create_merge_request(self, project_id: int, *, source_branch: str,
                             target_branch: str, title: str,
                             description: str = "") -> dict:
        """P2-7：为已推送分支创建 MR；返回 GitLab 响应（含 web_url）。"""
        r = httpx.post(
            f"{self.base}/projects/{project_id}/merge_requests",
            headers=self._headers(),
            json={
                "source_branch": source_branch,
                "target_branch": target_branch,
                "title": title,
                "description": description,
                "remove_source_branch": True,
            },
            timeout=20,
        )
        if r.status_code in (200, 201):
            return r.json()
        raise AfsError(f"gitlab merge_request failed: HTTP {r.status_code}: {r.text[:200]}")
