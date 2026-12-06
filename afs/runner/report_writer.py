"""progress.md 报告解析与兜底生成（详设 §5.4）。

agent 已写且含必需字段 → 解析；缺失/格式不符 → 兜底生成 is_fallback=True。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path

REQUIRED_FIELDS = ("implemented", "pending", "tests", "risks", "review_focus")


@dataclass
class ProgressReport:
    task_id: str
    agent_type: str
    implemented: str = ""
    pending: str = ""
    tests: str = ""
    risks: str = ""
    review_focus: str = ""
    is_fallback: bool = False
    raw: str = ""


TEMPLATE = """# Progress Report
- task_id: {task_id}
- agent_type: {agent_type}

## implemented
{implemented}

## pending
{pending}

## tests
{tests}

## risks
{risks}

## review_focus
{review_focus}
"""


def read_or_fallback(task_id: str, agent_type: str, worktree_path: str | Path,
                     *, prompt: str = "") -> tuple[ProgressReport, Path]:
    wt = Path(worktree_path)
    src = wt / "progress.md"
    target = wt / ".afs-logs" / "progress.md"
    target.parent.mkdir(parents=True, exist_ok=True)

    if src.exists():
        text = src.read_text(encoding="utf-8", errors="replace")
        parsed = _parse(text, task_id, agent_type)
        if parsed:
            target.write_text(text, encoding="utf-8")
            return parsed, target

    fallback = ProgressReport(
        task_id=task_id, agent_type=agent_type,
        implemented="（agent 未生成）", pending="（agent 未生成）",
        tests="（agent 未生成）", risks="（agent 未生成）",
        review_focus=prompt[:300] or "（agent 未生成）",
        is_fallback=True, raw="",
    )
    target.write_text(
        TEMPLATE.format(**{k: getattr(fallback, k) for k in
                           ("task_id", "agent_type", "implemented", "pending", "tests", "risks", "review_focus")}),
        encoding="utf-8",
    )
    return fallback, target


def _parse(text: str, task_id: str, agent_type: str) -> ProgressReport | None:
    import re

    sections: dict[str, str] = {}
    for field_name in REQUIRED_FIELDS:
        m = re.search(rf"##\s+{field_name}\s*\n(.*?)(?=\n##\s|\Z)", text, re.S)
        if m:
            sections[field_name] = m.group(1).strip()
    if not all(sections.get(f) for f in REQUIRED_FIELDS):
        return None
    return ProgressReport(task_id=task_id, agent_type=agent_type, raw=text, **sections)
