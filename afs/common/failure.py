"""失败归因（改进方案 v2.1 P0-2）。

exit_class 取值：
  timeout       任务硬超时被强杀
  killed        被信号/人工杀死（非超时）
  auth          CLI 未登录 / 凭据失效
  cli_crash     CLI 自身异常退出
  merge_skipped 验收合入主仓失败（由控制面 review 写，不由 Runner 判定）
  assertion_failed  验收断言（acceptance_commands）执行失败（W5）
  assertion_missing 任务声明了断言但 Runner 未回传结果（W5，防静默通过）
"""

from __future__ import annotations

from typing import Any

TIMEOUT = "timeout"
KILLED = "killed"
AUTH = "auth"
CLI_CRASH = "cli_crash"
MERGE_SKIPPED = "merge_skipped"
# W5：验收断言
ASSERTION_FAILED = "assertion_failed"
ASSERTION_MISSING = "assertion_missing"

_KILLED_CODES = {130, 137, 143, -15}
_AUTH_MARKERS = (
    "not logged in", "please log in", "login required", "authentication required",
    "please use /login", "unauthorized", "please sign in", "auth required",
    "登录", "login_required",
)
_TIMEOUT_MARKER = "[process_monitor] TIMEOUT"

STDERR_TAIL_CHARS = 4000


def classify_failure(exit_code: int | None, stderr: str | None = "") -> str:
    """按退出码与 stderr 判定失败类别；成功（exit 0）返回空串。"""
    if exit_code == 0:
        return ""
    err = (stderr or "").lower()
    if exit_code == -9 or _TIMEOUT_MARKER.lower() in err:
        return TIMEOUT
    if exit_code in _KILLED_CODES:
        return KILLED
    if exit_code == 127 or any(m in err for m in _AUTH_MARKERS):
        return AUTH
    return CLI_CRASH


def build_attribution(*, exit_code: int | None, stderr: str | None = "",
                      self_report: str | None = "", exit_class: str | None = None) -> dict[str, Any]:
    """组装 failure_attribution{exit_class, stderr_tail, self_report}。"""
    cls = exit_class or classify_failure(exit_code, stderr)
    if not cls:
        return {}
    return {
        "exit_class": cls,
        "exit_code": exit_code,
        "stderr_tail": (stderr or "")[-STDERR_TAIL_CHARS:],
        "self_report": (self_report or "")[:1000],
    }


def summarize(attribution: dict[str, Any] | None) -> str:
    """一行归因摘要（写 task.note，保证 failed 任务的 note 不再为空）。"""
    if not attribution:
        return ""
    cls = attribution.get("exit_class") or "unknown"
    tail = (attribution.get("stderr_tail") or "").strip().splitlines()
    hint = tail[-1][:200] if tail else ""
    return f"[{cls}] exit={attribution.get('exit_code')} {hint}".strip()
