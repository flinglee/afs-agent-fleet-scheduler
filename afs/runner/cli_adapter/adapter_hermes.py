"""Hermes Agent CLI 适配器（走 llm-gateway，无需单独登录）。

Hermes（NousResearch）非交互用 -z <prompt>；工作目录用 --in <dir>。
模型/provider 在 ~/.hermes/config.yaml 里配成自定义 provider（afs-gateway）。
"""
from __future__ import annotations

from ...common.enums import AgentType
from . import AdapterInput, BaseAdapter


class HermesAdapter(BaseAdapter):
    name = AgentType.HERMES

    def __init__(self) -> None:
        self.exe = "hermes"

    def build_command(self, inp: AdapterInput) -> list[str]:
        # v2.39+ 移除了 --in；工作目录由 Runner 的 subprocess cwd 提供。
        return [self.exe, "-z", inp.prompt]

    def auth_probe_command(self) -> list[str] | None:
        # 走 llm-gateway，无独立登录态。用 --version 瞬时探活：
        # 早期用 `-z "reply OK"` 会真的调模型，20s 超时被 preflight 误判为未登录（exit=127）。
        return [self.exe, "--version"]
