"""豆包 CLI 适配器（doubao，字节跳动），实测 2026-11-20。

参数与 qoder 不同：
- 工作目录用 -C <dir>（必须放在 -p 之前），不用 -w
- 权限模式 ask_risky（风险操作确认）/ ask_always（始终确认）；非交互用 ask_risky
- 输出 --output-format text
- 登录探测用 `doubao auth status`（成功输出"登录成功"、退出码 0）
"""

from __future__ import annotations

from ...common.config import AFSConfig
from ...common.enums import AgentType
from . import AdapterInput, BaseAdapter


class DoubaoAdapter(BaseAdapter):
    name = AgentType.DOUBAO

    def __init__(self, cfg: AFSConfig | None = None) -> None:
        self.exe = "doubao"

    def build_command(self, inp: AdapterInput) -> list[str]:
        # -C 必须在 -p 之前；cwd 已是 worktree，显式 -C 双保险
        cmd = [
            self.exe, "-C", str(inp.worktree_path),
            "-p", inp.prompt,
            "--output-format", "text",
        ]
        # 部分版本/账号的 ask_risky 不可用（报"所选权限模式不可用"），
        # 默认不指定走 CLI 默认；需要时用 AFS_DOUBAO_PERMISSION_MODE 覆盖。
        import os
        mode = os.environ.get("AFS_DOUBAO_PERMISSION_MODE", "").strip()
        if mode:
            cmd += ["--permission-mode", mode]
        return cmd

    def auth_probe_command(self) -> list[str] | None:
        return [self.exe, "auth", "status"]
