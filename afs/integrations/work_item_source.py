"""任务来源抽象（详设 §15.1）。

Web 端是编排台，任务来源可插拔。新增工具只需实现该接口并注册。
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from datetime import datetime


@dataclass
class ExternalWorkItem:
    source_system: str
    source_id: str
    subject: str
    description: str = ""
    project_ref: str | None = None      # 外部项目标识（id/name）
    agent_type: str = "qoder"
    priority: str = "normal"
    due_date: datetime | None = None
    url: str | None = None
    raw: dict = field(default_factory=dict)


class WorkItemSource(ABC):
    name: str

    @abstractmethod
    def fetch_work_items(self, since: datetime | None = None) -> list[ExternalWorkItem]:
        """拉取自 since 以来更新的工作项。"""

    def to_task_kwargs(self, item: ExternalWorkItem) -> dict:
        """映射为 TaskQueue.submit 的 kwargs（可由子类覆盖）。"""
        return {
            "project": item.project_ref or "default",
            "agent_type": item.agent_type,
            "prompt": f"{item.subject}\n\n{item.description}".strip(),
            "task_id": f"{item.source_system}-{item.source_id}",
            "source_system": item.source_system,
            "source_id": item.source_id,
        }
