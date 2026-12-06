"""Qwen Code CLI 适配器（qwen）。

spike 实测：qwen 命令与 qoderclicn 同构（-p/--print、-w/--cwd、--permission-mode），
无 --no-tui 参数。
"""

from __future__ import annotations

import os

from ...common.enums import AgentType
from . import AdapterInput, BaseAdapter


class QwenCodeAdapter(BaseAdapter):
    name = AgentType.QWEN_CODE

    def __init__(self) -> None:
        self.exe = "qwen"
        self._auth_type_supported: bool | None = None

    def _supports_auth_type(self) -> bool:
        """W7：不同 qwen 版本参数不同（1.0.0-preview 不认 --auth-type，0.28 认）。

        只探测一次并缓存，避免每任务多一次子进程；探测失败按「不支持」处理。
        """
        if self._auth_type_supported is not None:
            return self._auth_type_supported
        import shutil
        import subprocess

        exe = shutil.which(self.exe) or self.exe
        try:
            r = subprocess.run([exe, "--help"], capture_output=True, text=True,
                               encoding="utf-8", errors="replace", timeout=10)
            self._auth_type_supported = "--auth-type" in (r.stdout or "") + (r.stderr or "")
        except Exception:
            self._auth_type_supported = False
        return self._auth_type_supported

    def build_command(self, inp: AdapterInput) -> list[str]:
        # 新版 qwen（0.28+）移除 -w/--permission-mode，工作目录由 Runner 的 cwd 提供；
        # OpenAI 兼容模式（走 llm-gateway）从环境变量读 base/key，避免各机器单独登录。
        cmd = [self.exe, "-p", inp.prompt]
        extra: list[str] = []
        if os.environ.get("OPENAI_BASE_URL") and self._supports_auth_type():
            extra += ["--auth-type", "openai"]
            model = os.environ.get("AFS_QWEN_MODEL", "")
            if model:
                extra += ["--model", model]
        if self._legacy:
            cmd = [self.exe, "-p", "-w", str(inp.worktree_path),
                   "--permission-mode", "accept_edits", "-o", "text", inp.prompt]
        return cmd + extra

    @property
    def _legacy(self) -> bool:
        return os.environ.get("AFS_QWEN_LEGACY", "").lower() in ("1", "true", "yes")

    def auth_probe_command(self) -> list[str] | None:
        # OpenAI 兼容模式必须带 --auth-type，否则 probe 因无 auth 失败；
        # 新版本不支持该参数时用裸 -p 探活（版本差异见 _supports_auth_type）。
        probe = [self.exe, "-p", "who are you? reply OK only"]
        if os.environ.get("OPENAI_BASE_URL") and self._supports_auth_type():
            probe += ["--auth-type", "openai"]
            model = os.environ.get("AFS_QWEN_MODEL", "")
            if model:
                probe += ["--model", model]
        return probe
