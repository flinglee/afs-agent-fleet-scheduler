"""SCM 平台适配（P2-7.1）。

项目级凭据优先于全局 `gitlab.token`；目前实现 GitLab（clone/push/MR），
GitHub/Gitee 预留同一接口（`SUPPORTED_PROVIDERS` 控制）。
凭据明文只在请求内使用，不落日志。
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import quote, urlparse

import httpx

from ..common.crypto import decrypt_text
from ..common.errors import AfsError

SUPPORTED_PROVIDERS = ("gitlab",)
ALL_PROVIDERS = ("gitlab", "github", "gitee")


@dataclass
class ScmCredential:
    provider: str
    api_base: str
    token: str
    username: str = ""


def default_api_base(cfg, provider: str) -> str:
    if provider == "gitlab":
        return getattr(cfg.gitlab, "api_base", "") or ""
    if provider == "github":
        return "https://api.github.com"
    if provider == "gitee":
        return "https://gitee.com/api/v5"
    return ""


def resolve_credential(cfg, project) -> ScmCredential | None:
    """项目配置优先；未配置时回退全局 GitLab token（兼容旧部署）。"""
    provider = (getattr(project, "scm_provider", None) or "").strip().lower()
    if not provider:
        token = getattr(cfg.gitlab, "token", "")
        if not token:
            return None
        return ScmCredential("gitlab", getattr(cfg.gitlab, "api_base", ""), token, "oauth2")

    token = ""
    enc = getattr(project, "scm_token_enc", None)
    if enc:
        try:
            token = decrypt_text(enc)
        except AfsError:
            token = ""
    if not token and provider == "gitlab":
        token = getattr(cfg.gitlab, "token", "")
    api_base = (getattr(project, "scm_api_base", None) or "").strip() \
        or default_api_base(cfg, provider)
    username = (getattr(project, "scm_username", None) or "").strip() \
        or ("oauth2" if provider == "gitlab" else "x-access-token")
    return ScmCredential(provider, api_base, token, username)


def is_remote(git_url: str) -> bool:
    return (git_url or "").strip().startswith(("http://", "https://", "git@", "ssh://"))


def split_git_path(git_url: str) -> tuple[str, str]:
    """git@host:group/repo.git 或 http(s)://host/group/repo.git → (group, repo)。"""
    s = (git_url or "").strip()
    if s.endswith(".git"):
        s = s[:-4]
    if "://" not in s and ":" in s:
        s = s.split(":", 1)[1]
    else:
        s = urlparse(s).path
    s = s.strip("/")
    if "/" not in s:
        return "", s
    return tuple(s.rsplit("/", 1))  # type: ignore[return-value]


def http_base(api_base: str) -> str:
    parsed = urlparse((api_base or "").rstrip("/"))
    if not (parsed.scheme and parsed.netloc):
        return ""
    netloc = parsed.netloc
    if netloc.startswith("api.github.com"):
        netloc = "github.com"
    return f"{parsed.scheme}://{netloc}"


def clone_url(cred: ScmCredential, git_url: str) -> str:
    ns, name = split_git_path(git_url)
    base = http_base(cred.api_base)
    if not (ns and name and base):
        return git_url
    return f"{base}/{ns}/{name}.git"


def git_auth(cred: ScmCredential | None, git_url: str, work: Path,
             env: dict) -> tuple[str, dict]:
    """有 token 且是远端仓库时改走 HTTPS + askpass；token 不进 argv。"""
    if cred is None or not cred.token or not is_remote(git_url):
        return git_url, env
    askpass = Path(work) / "askpass.sh"
    askpass.write_text(
        '#!/bin/sh\ncase "$1" in\n  Username*) echo "$AFS_SCM_USER" ;;\n'
        '  *) echo "$AFS_SCM_TOKEN" ;;\nesac\n', encoding="utf-8")
    try:
        os.chmod(askpass, 0o700)
    except OSError:
        pass
    return clone_url(cred, git_url), {
        **env, "GIT_ASKPASS": str(askpass),
        "AFS_SCM_USER": cred.username or "oauth2",
        "AFS_SCM_TOKEN": cred.token, "GIT_TERMINAL_PROMPT": "0",
    }


def _headers(cred: ScmCredential) -> dict:
    if cred.provider == "gitlab":
        return {"PRIVATE-TOKEN": cred.token, "Content-Type": "application/json"}
    if cred.provider == "github":
        return {"Authorization": f"Bearer {cred.token}", "Accept": "application/vnd.github+json"}
    if cred.provider == "gitee":
        return {"Authorization": f"token {cred.token}", "Content-Type": "application/json"}
    raise AfsError(f"不支持的 SCM 平台：{cred.provider}")


def _require_supported(cred: ScmCredential) -> None:
    if cred.provider not in SUPPORTED_PROVIDERS:
        raise AfsError(f"SCM 平台 {cred.provider} 暂未实现（当前支持：{', '.join(SUPPORTED_PROVIDERS)}）")


def find_project(cred: ScmCredential, namespace: str, name: str) -> int | None:
    _require_supported(cred)
    full = f"{namespace}/{name}"
    r = httpx.get(f"{cred.api_base.rstrip('/')}/projects/{quote(full, safe='')}",
                  headers=_headers(cred), timeout=10)
    if r.status_code == 200:
        return r.json().get("id")
    if r.status_code == 404:
        return None
    raise AfsError(f"SCM 查询失败：HTTP {r.status_code}")


def create_change_request(cred: ScmCredential, project_id: int, *, source_branch: str,
                          target_branch: str, title: str, description: str = "") -> dict:
    _require_supported(cred)
    r = httpx.post(
        f"{cred.api_base.rstrip('/')}/projects/{project_id}/merge_requests",
        headers=_headers(cred),
        json={"source_branch": source_branch, "target_branch": target_branch,
              "title": title, "description": description, "remove_source_branch": True},
        timeout=20,
    )
    if r.status_code in (200, 201):
        return r.json()
    raise AfsError(f"SCM 创建 MR 失败：HTTP {r.status_code}: {r.text[:200]}")


def test_connection(cred: ScmCredential, git_url: str) -> dict:
    """校验平台 API 可达且项目可见（不碰 git push）。"""
    _require_supported(cred)
    if not cred.token:
        return {"ok": False, "detail": "token 未配置"}
    ns, name = split_git_path(git_url)
    if not (ns and name):
        return {"ok": False, "detail": "无法从 git_url 解析 namespace/repo"}
    pid = find_project(cred, ns, name)
    if not pid:
        return {"ok": False, "detail": f"项目 {ns}/{name} 不可见或无权限"}
    return {"ok": True, "project_id": pid, "provider": cred.provider,
            "api_base": cred.api_base}
