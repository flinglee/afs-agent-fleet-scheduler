"""CLI 适配器注册表（详设 §5.6）。

CLI spike 实测（2026-11-17）：qoderclicn 与 qwen 均支持 -p/--print 非交互、
-w/--cwd、-o/--output-format、--permission-mode、--worktree；
qwen 无 --no-tui 参数（详设 v1.0 §5.6 示意命令据此修正为 -p）。
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass
from pathlib import Path

from ...common.enums import AgentType
from ...common.errors import AfsError, CliNotAuthenticated


@dataclass
class AdapterInput:
    agent_type: AgentType
    repo_root: Path
    worktree_path: Path
    prompt: str
    timeout: int
    branch: str
    env: dict[str, str] | None = None
    host: str = "localhost"
    task_id: str = ""  # P2-4：用于本机 /task/kill 定位在跑的进程


@dataclass
class AdapterResult:
    exit_code: int
    stdout: str
    stderr: str
    elapsed_seconds: float
    log_path: str | None = None


class BaseAdapter(ABC):
    name: AgentType

    @abstractmethod
    def build_command(self, inp: AdapterInput) -> list[str]: ...

    def run(self, inp: AdapterInput) -> AdapterResult:
        from ..process_monitor import run as proc_run

        self.preflight(inp)
        cmd = self.build_command(inp)
        log_dir = Path(inp.worktree_path) / ".afs-logs"
        pr = proc_run(cmd, cwd=inp.worktree_path, timeout=inp.timeout,
                      env=inp.env, log_dir=log_dir, key=inp.task_id or None)
        return AdapterResult(
            exit_code=pr.exit_code, stdout=pr.stdout, stderr=pr.stderr,
            elapsed_seconds=pr.elapsed_seconds, log_path=str(log_dir),
        )

    def preflight(self, inp: AdapterInput) -> None:
        """CLI 登录态预检（C-21）：未登录抛 CliNotAuthenticated，不读凭据内容。"""
        import os
        import shutil
        import subprocess
        import json

        exe = self.build_command(inp)[0]
        resolved_exe = shutil.which(exe)
        if resolved_exe is None and os.name == "nt":
            # 计划任务/service 启动的 PATH 常缺 %APPDATA%\npm（codebuddy/doubao 都装在这）
            npm_dir = os.path.join(os.environ.get("APPDATA", ""), "npm")
            if npm_dir and os.path.isdir(npm_dir):
                for ext in (".cmd", ".exe", ".ps1", ".bat", ""):
                    cand = os.path.join(npm_dir, exe + ext)
                    if os.path.isfile(cand):
                        resolved_exe = cand
                        break
        if resolved_exe is None:
            print(json.dumps({
                "preflight_fail": self.name.value,
                "APPDATA": os.environ.get("APPDATA"),
                "which": shutil.which(exe),
                "npm_dir_exists": os.path.isdir(os.path.join(os.environ.get("APPDATA", ""), "npm")),
            }, ensure_ascii=False), flush=True)
            raise CliNotAuthenticated(self.name.value, inp.host)
        probe = self.auth_probe_command()
        if probe:
            # Windows npm CLI 可能是 .ps1（如 doubao）：subprocess 不能直接执行，
            # 必须用 powershell -File 包装，否则 preflight 误判未登录（exit=127）。
            if resolved_exe.lower().endswith(".ps1"):
                probe_argv = ["powershell", "-NoProfile", "-File", resolved_exe, *probe[1:]]
            else:
                probe_argv = [resolved_exe, *probe[1:]]
            try:
                # .CMD 内部常调 node 等子进程：显式用自愈后的 PATH，避免服务环境缺 nodejs 导致挂起超时。
                from ..runner import _ensure_cli_path
                _ensure_cli_path()
                probe_env = os.environ.copy()
                probe_env.pop("PYTHONPATH", None)  # 防 Python 系 CLI 被 AFS 的包路径污染
                r = subprocess.run(probe_argv, capture_output=True, text=True,
                                   encoding="utf-8", errors="replace", timeout=20,
                                   env=probe_env)
                if _looks_unauthenticated(r.stdout + r.stderr, r.returncode):
                    print(json.dumps({
                        "probe_unauth": self.name.value, "argv": probe_argv,
                        "rc": r.returncode, "out": (r.stdout + r.stderr)[:300],
                    }, ensure_ascii=False), flush=True)
                    raise CliNotAuthenticated(self.name.value, inp.host)
            except subprocess.TimeoutExpired:
                # 探活超时 ≠ 未登录（服务账号下联网/更新检查可能很慢）。
                # 放行让实际执行暴露真实错误，避免误判把可用 CLI 挡在门外。
                print(json.dumps({"probe_timeout_pass": self.name.value, "argv": probe_argv,
                                  "LOCALAPPDATA": os.environ.get("LOCALAPPDATA"),
                                  "USERPROFILE": os.environ.get("USERPROFILE")},
                                 ensure_ascii=False), flush=True)

    def auth_probe_command(self) -> list[str] | None:
        return None


def _looks_unauthenticated(text: str, code: int) -> bool:
    low = text.lower()
    markers = ("not logged in", "please log in", "authentication required", "unauthorized",
               "please sign in", "auth required", "登录")
    return code != 0 and any(m in low for m in markers)


from .adapter_qoder import QoderAdapter  # noqa: E402
from .adapter_qwen_code import QwenCodeAdapter  # noqa: E402
from .adapter_codebuddy import CodeBuddyAdapter  # noqa: E402
from .adapter_doubao import DoubaoAdapter  # noqa: E402
from .adapter_hermes import HermesAdapter  # noqa: E402
from .adapter_acp import AcpAdapter  # noqa: E402

_REGISTRY: dict[AgentType, BaseAdapter] = {
    AgentType.QODER: QoderAdapter(),
    AgentType.QWEN_CODE: QwenCodeAdapter(),
    AgentType.CODEBUDDY: CodeBuddyAdapter(),
    AgentType.DOUBAO: DoubaoAdapter(),
    AgentType.HERMES: HermesAdapter(),
}


def get_adapter(agent_type: AgentType | str, cfg=None) -> BaseAdapter:
    try:
        at = agent_type if isinstance(agent_type, AgentType) else AgentType(str(agent_type))
    except ValueError as exc:
        raise AfsError(f"unknown agent_type: {agent_type}") from exc
    if at == AgentType.ACP:
        return AcpAdapter(cfg)
    if at not in _REGISTRY:
        raise AfsError(f"no adapter registered for {at.value}")
    return _REGISTRY[at]


def list_adapters() -> list[dict]:
    entries = [{"agent_type": a.value, "label": a.value.replace("_", " ").title()}
               for a in _REGISTRY]
    entries.append({"agent_type": AgentType.ACP.value,
                    "label": "ACP (config.acp.agent_command)"})
    return entries
