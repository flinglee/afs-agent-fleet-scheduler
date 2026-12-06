"""Qoder CLI 适配器（qoderclicn）。"""

from __future__ import annotations

from ...common.config import AFSConfig
from ...common.enums import AgentType
from . import AdapterInput, BaseAdapter


class QoderAdapter(BaseAdapter):
    name = AgentType.QODER

    def __init__(self, cfg: AFSConfig | None = None) -> None:
        self.exe = "qoderclicn"

    def build_command(self, inp: AdapterInput) -> list[str]:
        # spike 实测：-p/--print 非交互；-w 指定 cwd；--permission-mode accept_edits 免交互确认
        return [
            self.exe, "-p", "-w", str(inp.worktree_path),
            "--permission-mode", "accept_edits",
            "-o", "text",
            inp.prompt,
        ]

    def auth_probe_command(self) -> list[str] | None:
        return [self.exe, "-p", "who are you? reply OK only"]
