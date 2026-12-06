"""任务类型判定（改进方案 v2.1 P0-4）。

探针任务（探测环境/链路/压测）不计入交付指标，跑完自动 cancelled。
判定口径（v2.1 §2.0）：显式 kind 优先；否则按 prompt 规则识别。
"""

from __future__ import annotations

import re

BIZ = "biz"
PROBE = "probe"
KINDS = (BIZ, PROBE)

# 规则口径与 migrations/008_p0_observability.sql 的历史回填保持一致
_PROBE_PATTERNS = (
    r"docs/probe",
    r"CHAIN-",
    r"压测",
    r"探针",
    r"\bstress\b",
    r"\bsmoke\b",
    r"300\s*行",
)
_PROBE_RE = re.compile("|".join(_PROBE_PATTERNS), re.IGNORECASE)


def classify_kind(prompt: str | None, explicit: str | None = None) -> str:
    """返回 biz|probe。explicit 合法时优先；否则按 prompt 规则判定。"""
    if explicit:
        val = str(explicit).strip().lower()
        if val in KINDS:
            return val
    if prompt and _PROBE_RE.search(prompt):
        return PROBE
    return BIZ
