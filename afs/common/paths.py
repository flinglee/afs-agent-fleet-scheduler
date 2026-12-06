"""路径构造、隔离校验与双视图映射（详设 §5.5、§18.4）。

- ensure_within：所有 worktree 路径访问前校验，越界抛 PathViolation（FR-8）。
- to_control / to_exec：同一 NAS 的容器视图与执行视图互转（M-3）。
- normalize_git_remote：git remote URL 归一化用于 C-17 身份判定（去协议/host/凭据）。
"""

from __future__ import annotations

import re
from pathlib import Path, PurePosixPath, PureWindowsPath

from .config import AFSConfig
from .errors import PathViolation


def ensure_within(base: str | Path, target: str | Path) -> Path:
    """target 必须位于 base 之内（含 base 本身），否则抛 PathViolation。"""
    b = Path(base).resolve()
    t = Path(target).resolve()
    try:
        t.relative_to(b)
    except ValueError as exc:
        raise PathViolation(f"path {t} escapes base {b}") from exc
    return t


def _rel_parts(path: str) -> list[str]:
    """把任意平台路径拆为纯组件列表（去盘符/根）。"""
    s = path.replace("\\", "/")
    return [p for p in s.split("/") if p and not re.fullmatch(r"[A-Za-z]:", p)]


def to_control(path: str, cfg: AFSConfig) -> str:
    """执行面路径（Z:\\agent-projects\\...）→ 控制面路径（/mnt/nas/agent-projects/...）。"""
    rel = _rel_parts(path)
    prefix = _rel_parts(cfg.nas_prefix)
    if rel[: len(prefix)] == prefix:
        rel = rel[len(prefix) :]
    return str(PurePosixPath(cfg.nas_mount_in_container, *rel))


def to_exec(path: str, cfg: AFSConfig) -> str:
    """控制面路径 → 执行面路径。"""
    rel = _rel_parts(path)
    prefix = _rel_parts(cfg.nas_mount_in_container)
    if rel[: len(prefix)] == prefix:
        rel = rel[len(prefix) :]
    # 返回 Windows 风格执行视图
    return str(PureWindowsPath(cfg.nas_prefix, *rel))


def normalize_git_remote(url: str) -> str:
    """归一化 git remote：去协议、凭据、端口差异，保留 host/path（C-17）。

    http://git.example.com/team/demo.git 与 git@git.example.com:team/demo.git → git.example.com/team/demo
    """
    u = url.strip().rstrip("/")
    if u.startswith("git@"):
        u = u[4:].replace(":", "/", 1)
    else:
        u = re.sub(r"^[a-zA-Z][\w+.-]*://", "", u)
        u = re.sub(r"[^/@]+@", "", u)  # 去 user:pass@
    u = re.sub(r"\.git$", "", u)
    return u
