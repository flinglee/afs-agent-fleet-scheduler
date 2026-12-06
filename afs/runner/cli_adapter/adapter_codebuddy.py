"""CodeBuddy CLI 适配器（codebuddy / cbc）。

实测（本机 2026-11-18）：codebuddy v2.185.0
- `-p/--print` 非交互；`-o text` 文本输出；
- `--permission-mode acceptEdits`（驼峰，注意 qoder 是 accept_edits 下划线）；
- `-w/--worktree` 是"新建 worktree 并在其中启动"——AFS runner 已用 create_worktree()
  建好并把 cwd 切进 worktree，故这里**不传 -w**，避免嵌套建 worktree。
- 登录态在 runner 本机，AFS 不碰凭据（C-21）。
"""

from __future__ import annotations

from ...common.config import AFSConfig
from ...common.enums import AgentType
from . import AdapterInput, BaseAdapter


class CodeBuddyAdapter(BaseAdapter):
    name = AgentType.CODEBUDDY

    def __init__(self, cfg: AFSConfig | None = None) -> None:
        self.exe = "codebuddy"

    def build_command(self, inp: AdapterInput) -> list[str]:
        # 不传 -w：runner 已 create_worktree 且 cwd=worktree_path。
        # 实测（v2.185.0）：-o 不可用，必须用完整 --output-format text。
        return [
            self.exe, "-p",
            "--permission-mode", "acceptEdits",
            "--output-format", "text",
            inp.prompt,
        ]

    def auth_probe_command(self) -> list[str] | None:
        # -p 非交互探测；未登录时 CLI 会输出 auth/login 相关提示，
        # 由 BaseAdapter._looks_unauthenticated 识别并抛 CliNotAuthenticated
        return [self.exe, "-p", "who are you? reply OK only", "--output-format", "text"]
