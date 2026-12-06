"""P2-7：PR 工作流——采纳后推分支并开 MR，不直接合入主仓。

控制面从执行机取归档 patch（`GET /merge/patch`），在临时 clone 中应用、提交并推送
`afs/<task_id>` 分支，再调 GitLab API 建 MR。全程不碰执行机的工作区，也不把 token
写进日志。任何一步失败都返回结构化结果，由 Review 落库为 merge_state，不阻断验收。
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import tempfile
from pathlib import Path

import httpx
from sqlalchemy.orm import Session

from ..common.models import Project, Task
from ..integrations import scm


class PrPublisher:
    def __init__(self, cfg) -> None:
        self.cfg = cfg

    @property
    def _rc(self):
        from ..common.config import ReviewConfig

        return getattr(self.cfg, "review", None) or ReviewConfig()

    def publish(self, db: Session, task: Task, *, agent_url: str | None,
                actor: str | None = None) -> dict:
        """返回 {"state": pr_open|failed|skipped, "detail": str}。"""
        if not agent_url:
            return {"state": "skipped", "detail": "no agent_url for slot"}
        project = db.get(Project, task.project)
        if not project or not (project.git_url or "").strip():
            return {"state": "skipped", "detail": f"project {task.project} has no git_url"}
        cred = scm.resolve_credential(self.cfg, project)
        if cred is not None and not cred.token:
            return {"state": "failed",
                    "detail": f"项目 SCM token 未配置（{cred.provider}）"}

        patch = self._fetch_patch(agent_url, task.id)
        if not patch:
            return {"state": "failed", "detail": "no archived patch on runner"}
        patch = self._filter_patch(patch)
        if not patch.strip():
            return {"state": "failed", "detail": "patch only contains AFS runtime files"}

        target = (self._rc.pr_target_branch or project.branch or "main").strip()
        branch = self._branch_name(task.id)
        work = Path(tempfile.mkdtemp(prefix="afs-pr-"))
        clone = work / "repo"
        patch_file = work / "task.patch"
        try:
            patch_file.write_text(patch, encoding="utf-8")
            env = self._git_env()
            timeout = max(30, int(self._rc.pr_timeout_seconds))
            remote_url, env = scm.git_auth(cred, project.git_url or "", work, env)

            r = self._git(["clone", "--quiet", "--depth", "1",
                           "--branch", target, remote_url, str(clone)],
                          cwd=work, env=env, timeout=timeout)
            if r.returncode != 0:
                return {"state": "failed", "detail": f"clone failed: {self._tail(r)}"}

            r = self._git(["checkout", "-q", "-b", branch], cwd=clone, env=env, timeout=timeout)
            if r.returncode != 0:
                return {"state": "failed", "detail": f"branch failed: {self._tail(r)}"}

            r = self._git(["apply", "--check", str(patch_file)], cwd=clone, env=env, timeout=timeout)
            if r.returncode != 0:
                return {"state": "failed", "detail": f"apply_check_failed: {self._tail(r)}"}
            r = self._git(["apply", str(patch_file)], cwd=clone, env=env, timeout=timeout)
            if r.returncode != 0:
                return {"state": "failed", "detail": f"apply_failed: {self._tail(r)}"}

            self._git(["add", "-A"], cwd=clone, env=env, timeout=timeout)
            msg = f"afs: {task.id} {(task.prompt or '')[:60]}".strip()
            r = self._git(["-c", "user.name=AFS", "-c", "user.email=afs@local",
                           "commit", "-m", msg, "--no-verify"],
                          cwd=clone, env=env, timeout=timeout)
            if r.returncode != 0:
                return {"state": "failed", "detail": f"commit failed: {self._tail(r)}"}
            sha = self._git(["rev-parse", "HEAD"], cwd=clone, env=env, timeout=timeout).stdout.strip()

            r = self._git(["push", "--quiet", "origin", f"HEAD:refs/heads/{branch}"],
                          cwd=clone, env=env, timeout=timeout)
            if r.returncode != 0:
                hint = ("（HTTP 仓库需配置推送凭据；SSH 仓库需 review.pr_ssh_key 或系统默认密钥）"
                        if "Authentication failed" in (r.stderr or "") or "Permission denied" in (r.stderr or "")
                        else "")
                return {"state": "failed", "detail": f"push failed{hint}: {self._tail(r)}"}

            detail = {"branch": branch, "target": target, "commit": sha}
            mr_error = self._create_mr(db, task, project, cred, branch=branch, target=target)
            if mr_error:
                detail["mr_error"] = mr_error
            return {"state": "pr_open", "detail": json.dumps(detail, ensure_ascii=False)}
        except Exception as exc:  # noqa: BLE001 — PR 失败只记录，不影响验收
            return {"state": "failed", "detail": f"{type(exc).__name__}: {str(exc)[:400]}"}
        finally:
            shutil.rmtree(work, ignore_errors=True)

    # ---------- 内部 ----------

    def _fetch_patch(self, agent_url: str, task_id: str) -> str:
        try:
            resp = httpx.get(f"{agent_url.rstrip('/')}/merge/patch",
                             params={"task_id": task_id}, timeout=30)
            if resp.status_code != 200:
                return ""
            data = resp.json()
            return str(data.get("patch") or "") if data.get("found") else ""
        except Exception:  # noqa: BLE001 — 取不到 patch 交给上层记 failed
            return ""

    def _create_mr(self, db: Session, task: Task, project: Project,
                   cred: scm.ScmCredential | None, *, branch: str, target: str) -> str | None:
        """返回空串表示成功/未启用，非空为失败原因（分支已推送，MR 缺失需可见）。"""
        if cred is None:
            return "SCM 凭据未配置，仅推送分支"
        try:
            pid = project.gitlab_project_id
            if not pid:
                ns, name = scm.split_git_path(project.git_url or "")
                pid = scm.find_project(cred, ns, name) if (ns and name) else None
            if not pid:
                return "未找到 SCM 项目，仅推送分支"
            mr = scm.create_change_request(
                cred, pid, source_branch=branch, target_branch=target,
                title=f"AFS {task.id}: {(task.prompt or '')[:60]}",
                description=f"AFS 采纳任务 `{task.id}`（plan={task.plan_id or '-'}，"
                            f"agent={task.agent_type}）。请审阅后合并。")
            return "" if mr.get("web_url") else "MR 创建响应缺少 web_url"
        except Exception as exc:  # noqa: BLE001 — MR 失败不影响分支推送
            return f"{type(exc).__name__}: {str(exc)[:300]}"

    def _branch_name(self, task_id: str) -> str:
        return self._rc.pr_branch_prefix + re.sub(r"[^A-Za-z0-9._/-]", "-", task_id)

    @staticmethod
    def _filter_patch(patch: str) -> str:
        """剔除 AFS 运行日志类改动（.afs-logs/*、根 progress.md），只保留真实交付物。

        归档 diff 由 worktree 全量导出，包含 Runner 自己写的日志/报告；这些文件在
        主仓里每轮都变，直接 apply 必然冲突，也不是 PR 该带的改动。
        """
        parts = re.split(r"(?m)^(?=diff --git )", patch or "")
        kept = []
        for part in parts:
            if not part.startswith("diff --git "):
                continue
            m = re.match(r"diff --git a/(.+?) b/", part)
            path = m.group(1) if m else ""
            if path == "progress.md" or path.startswith(".afs-logs/"):
                continue
            kept.append(part)
        return "".join(kept)

    def _git_env(self) -> dict:
        env = os.environ.copy()
        env["GIT_TERMINAL_PROMPT"] = "0"
        key = (self._rc.pr_ssh_key or "").strip()
        if key:
            env["GIT_SSH_COMMAND"] = (
                f"ssh -i {key} -o IdentitiesOnly=yes -o StrictHostKeyChecking=accept-new")
        return env

    @staticmethod
    def _git(args: list[str], *, cwd: Path, env: dict, timeout: int) -> subprocess.CompletedProcess:
        return subprocess.run(["git", *args], cwd=str(cwd), env=env, capture_output=True,
                              text=True, encoding="utf-8", errors="replace", timeout=timeout)

    @staticmethod
    def _tail(r: subprocess.CompletedProcess) -> str:
        return ((r.stderr or "") or (r.stdout or "")).strip()[-600:]
