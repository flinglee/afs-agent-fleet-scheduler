"""本机 CLI 登录态探测（改进方案 v2.1 P0-1）。

从 local_service 的闭包提取为模块级函数，供两处复用：
1. Runner 本机服务 `/agents`（页面按需查询）；
2. Runner 主循环的 AgentStatusProbe 后台线程（register/status 上报，60s 缓存）。

只读探测：执行各 CLI 的 status/探活命令，不读取任何凭据内容。
"""

from __future__ import annotations

import os
import shutil
import subprocess
import threading
from datetime import datetime, timezone
from pathlib import Path

# agent_type -> (login 命令, 登录态验证命令, 判定"未登录"的关键字)
LOGIN_CMDS: dict[str, tuple[list[str], list[str], tuple[str, ...]]] = {
    "qoder": (["qoderclicn", "login"], ["qoderclicn", "status"],
              ("not logged in", "please log in", "login required")),
    "qwen_code": (["qwen"], ["qwen", "-p", "who are you?"],
                  ("/auth", "not logged in", "login required")),
    "codebuddy": (["codebuddy"], ["codebuddy", "-p", "who are you?"],
                  ("authentication required", "please use /login", "not logged in")),
    "doubao_api": (["doubao", "login"], ["doubao", "auth", "status"],
                   ("login_required", "未登录", "not logged in")),
    # hermes 走 llm-gateway，无账号登录态：--version 退出码 0 即视为可用
    "hermes": (["hermes", "login"], ["hermes", "--version"], ()),
}
OK_MARKERS = ("ok", "登录成功", "logged in", "pong")

# W7：各 CLI 的版本命令（用于环境漂移追溯与 doctor 版本钉住）
VERSION_CMDS: dict[str, list[str]] = {
    "qoder": ["qoderclicn", "--version"],
    "qwen_code": ["qwen", "--version"],
    "codebuddy": ["codebuddy", "--version"],
    "doubao_api": ["doubao", "--version"],
    "hermes": ["hermes", "--version"],
}


def cli_version(agent_type: str, *, timeout: int = 6) -> str | None:
    """读取 CLI 版本首行（失败返回 None，不影响任务执行）。"""
    cmd = VERSION_CMDS.get(agent_type)
    if not cmd:
        return None
    exe = resolve_exe(cmd[0])
    if not exe:
        return None
    try:
        r = subprocess.run([exe, *cmd[1:]], capture_output=True, text=True,
                           encoding="utf-8", errors="replace", timeout=timeout,
                           env=os.environ.copy())
        text = (r.stdout or r.stderr or "").strip()
        if not text:
            return None
        return text.splitlines()[0][:120]
    except Exception:
        return None


def resolve_exe(exe: str) -> str | None:
    """解析 CLI 可执行文件；服务进程 PATH 常不含用户目录，按 USERPROFILE 推导后重试。"""
    found = shutil.which(exe, path=os.environ.get("PATH"))
    if found:
        return found
    profile = os.environ.get("USERPROFILE") or ""
    local = os.environ.get("LOCALAPPDATA") or ""
    if not (profile and local):
        return None
    root = os.environ.get("SystemRoot", r"C:\Windows")
    for d in (str(Path(root) / "system32"),
              r"C:\Program Files\Git\cmd", r"C:\Program Files\nodejs",
              str(Path(local) / "codebuddy" / "Data" / "versions"),
              str(Path(profile) / "AppData" / "Local" / "hermes" / "hermes-agent" / "venv" / "Scripts"),
              str(Path(profile) / "AppData" / "Roaming" / "npm"),
              str(Path(profile) / ".qoder-cn" / "bin" / "qoderclicn"),
              str(Path(profile) / ".qwen" / "bin" / "qwen")):
        if not Path(d).is_dir():
            continue
        os.environ["PATH"] = os.environ.get("PATH", "") + os.pathsep + d
        found = shutil.which(exe, path=os.environ["PATH"])
        if found:
            return found
    return None


_VERIFY_CACHE: dict[str, list[str]] = {}


def _verify_command(agent_type: str) -> list[str] | None:
    """探活命令：优先用适配器的 auth_probe_command（qwen 走网关时必须带 --auth-type）。

    结果按 agent_type 缓存：适配器探测（如 `qwen --help` 判版本）每次都起子进程，
    不缓存会让 60s 周期的探测白跑一遍。
    """
    cfg = LOGIN_CMDS.get(agent_type)
    if not cfg:
        return None
    if agent_type in _VERIFY_CACHE:
        return list(_VERIFY_CACHE[agent_type])
    cmd = list(cfg[1])
    try:
        from .cli_adapter import get_adapter

        probe = get_adapter(agent_type).auth_probe_command()
        if probe:
            cmd = list(probe)
    except Exception:  # noqa: BLE001 — 适配器不可用时退回内置命令
        pass
    _VERIFY_CACHE[agent_type] = cmd
    return list(cmd)


def auth_status(agent_type: str, *, timeout: int = 40) -> dict:
    """探测单个 CLI 的登录态：{agent_type, logged_in, reason}。

    timeout 40s：codebuddy 冷启动、qwen 走网关首轮应答都可能 >20s（实测 qwen 约 14s，
    并发探测时更慢），超时会被误判 probe_unknown。
    """
    cfg = LOGIN_CMDS.get(agent_type)
    if not cfg:
        return {"agent_type": agent_type, "logged_in": False, "reason": "unsupported"}
    neg = cfg[2]
    verify = _verify_command(agent_type) or list(cfg[1])
    exe = resolve_exe(verify[0])
    if not exe:
        return {"agent_type": agent_type, "logged_in": False, "reason": "cli_not_installed"}
    try:
        r = subprocess.run([exe, *verify[1:]], capture_output=True, text=True,
                           encoding="utf-8", errors="replace", timeout=timeout,
                           env=os.environ.copy())
        text = (r.stdout + r.stderr).lower()
        if any(m in text for m in neg):
            return {"agent_type": agent_type, "logged_in": False, "reason": "not_logged_in"}
        # 探活命令无输出但退出码 0（如 qwen -p 空响应）也视为已登录
        if r.returncode == 0:
            return {"agent_type": agent_type, "logged_in": True, "reason": "probe_ok"}
        return {"agent_type": agent_type, "logged_in": False, "reason": "probe_failed"}
    except subprocess.TimeoutExpired:
        # CLI 装了但探活命令挂起（如 qwen -p 触发模型）：状态未知，不误判未登录
        return {"agent_type": agent_type, "logged_in": False, "reason": "probe_unknown"}
    except Exception as exc:
        return {"agent_type": agent_type, "logged_in": False, "reason": type(exc).__name__}


class AgentStatusProbe:
    """后台线程周期探测本机 CLI 登录态；snapshot() 供 register/status 上报。

    探测在后台跑（每个 CLI 最多 8s），不阻塞 Runner 的 claim 循环。
    """

    def __init__(self, agent_types: list[str] | None = None, interval_seconds: int = 60) -> None:
        self._agent_types = [a for a in (agent_types or list(LOGIN_CMDS)) if a in LOGIN_CMDS]
        if not self._agent_types:
            self._agent_types = list(LOGIN_CMDS)
        self._interval = max(10, int(interval_seconds))
        self._lock = threading.Lock()
        self._snapshot: list[dict] = []
        self._checked_at: str | None = None
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    def refresh(self) -> list[dict]:
        # 并发探测：单个 CLI 最坏 20s，串行会把 60s 周期拖垮
        from concurrent.futures import ThreadPoolExecutor

        with ThreadPoolExecutor(max_workers=len(self._agent_types) or 1) as pool:
            base = list(pool.map(lambda a: auth_status(a), self._agent_types))
        rows = []
        for st in base:
            st["version"] = cli_version(st["agent_type"])  # W7：随登录态一起上报，供 doctor 比对
            rows.append(st)
        with self._lock:
            self._snapshot = rows
            self._checked_at = datetime.now(timezone.utc).isoformat()
        return rows

    def snapshot(self) -> list[dict]:
        """最近一次探测结果（未探测过则为空列表）。"""
        with self._lock:
            return [dict(r) for r in self._snapshot]

    @property
    def checked_at(self) -> str | None:
        with self._lock:
            return self._checked_at

    def _loop(self) -> None:
        while not self._stop.is_set():
            try:
                self.refresh()
            except Exception:
                pass  # 探测失败不影响 Runner 主循环
            self._stop.wait(self._interval)

    def start(self) -> None:
        if self._thread and self._thread.is_alive():
            return
        self._stop.clear()
        self._thread = threading.Thread(target=self._loop, name="afs-agent-probe", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()


def probe_once(agent_types: list[str] | None = None) -> list[dict]:
    """同步探测一次（供本机服务 /agents 与测试使用）。"""
    types = [a for a in (agent_types or list(LOGIN_CMDS)) if a in LOGIN_CMDS] or list(LOGIN_CMDS)
    return [auth_status(a) for a in types]
