"""MR 合并后的基线回同步（P2-7.3）。

控制面 clone GitLab 目标分支 → 生成 git bundle → 用一次性 token URL 交给执行机
`POST /repo/sync` 拉取并合并；不把 GitLab token 下发到 Runner。
"""

from __future__ import annotations

import os
import shutil
import subprocess
import tempfile
from pathlib import Path

import httpx

from ..common.models import Project
from . import bundle_store, scm


class BaselineSync:
    def __init__(self, cfg) -> None:
        self.cfg = cfg

    def sync(self, db, task, *, agent_url: str | None, base_url: str) -> dict:
        project = db.get(Project, task.project)
        if not project or not (project.git_url or "").strip():
            return {"ok": False, "reason": "no_git_url"}
        if not agent_url:
            return {"ok": False, "reason": "no_agent_url"}
        cred = scm.resolve_credential(self.cfg, project)
        if cred is not None and not cred.token:
            return {"ok": False, "reason": "no_scm_token"}

        target = (self.cfg.review.pr_target_branch or project.branch or "main").strip()
        work = Path(tempfile.mkdtemp(prefix="afs-sync-"))
        token: str | None = None
        try:
            env = os.environ.copy()
            env["GIT_TERMINAL_PROMPT"] = "0"
            url, env = scm.git_auth(cred, project.git_url or "", work, env)
            repo = work / "repo"
            r = self._git(["clone", "--quiet", "--branch", target, url, str(repo)],
                          cwd=work, env=env, timeout=300)
            if r.returncode != 0:
                return {"ok": False, "reason": "clone_failed", "detail": self._tail(r)}
            bundle = work / "main.bundle"
            r = self._git(["bundle", "create", str(bundle), target],
                          cwd=repo, env=env, timeout=300)
            if r.returncode != 0 or not bundle.is_file():
                return {"ok": False, "reason": "bundle_failed", "detail": self._tail(r)}

            token = bundle_store.put(bundle.read_bytes())
            download_url = f"{base_url.rstrip('/')}/api/integration/gitlab/bundle/{token}"
            try:
                resp = httpx.post(f"{agent_url.rstrip('/')}/repo/sync",
                                  json={"bundle_url": download_url, "branch": target},
                                  timeout=300)
                out = (resp.json() if resp.status_code == 200
                       else {"ok": False, "reason": f"http_{resp.status_code}",
                             "detail": resp.text[:300]})
            except Exception as exc:  # noqa: BLE001
                out = {"ok": False, "reason": type(exc).__name__, "detail": str(exc)[:300]}
            return out
        finally:
            if token:
                bundle_store.discard(token)
            shutil.rmtree(work, ignore_errors=True)

    @staticmethod
    def _git(args: list[str], *, cwd: Path, env: dict, timeout: int):
        return subprocess.run(["git", *args], cwd=str(cwd), env=env, capture_output=True,
                              text=True, encoding="utf-8", errors="replace", timeout=timeout)

    @staticmethod
    def _tail(r: subprocess.CompletedProcess) -> str:
        return ((r.stderr or "") or (r.stdout or "")).strip()[-800:]
