"""验收断言执行（W5）。

任务可声明 acceptance_commands（argv 数组的数组）。Runner 在 agent 完成后逐条执行，
记录每条的结果；控制面据此判定「断言通过」而不是「文件数 > 0」。

安全：严格遵守 command_policy 白名单（argv 前缀匹配），不放行任意命令；
白名单外或执行超时都记为失败（不能静默通过）。
"""

from __future__ import annotations

from typing import Any

STDOUT_TAIL_CHARS = 2000


def _allowed(cmd: list[str], policy) -> bool:
    allow = getattr(policy, "allow", None) or []
    return any(cmd[:len(p)] == list(p) for p in allow)


def run_acceptance(commands: Any, *, cwd, policy) -> list[dict]:
    """逐条执行断言命令，返回 [{cmd, allowed, exit_code, stdout_tail}]。"""
    from .process_monitor import run as proc_run

    if not isinstance(commands, list):
        return []
    timeout = int(getattr(policy, "timeout_seconds", 600) or 600)
    enabled = bool(getattr(policy, "enabled", True))
    out: list[dict] = []
    for raw in commands:
        if not isinstance(raw, (list, tuple)) or not raw:
            out.append({"cmd": raw, "allowed": False, "exit_code": 2,
                        "stdout_tail": "invalid command format"})
            continue
        cmd = [str(x) for x in raw]
        if not enabled or not _allowed(cmd, policy):
            out.append({"cmd": cmd, "allowed": False, "exit_code": 2,
                        "stdout_tail": "command not in allowlist (command_policy)"})
            continue
        try:
            r = proc_run(cmd, cwd=cwd, timeout=timeout)
            out.append({"cmd": cmd, "allowed": True, "exit_code": r.exit_code,
                        "stdout_tail": ((r.stdout or "") + (r.stderr or ""))[-STDOUT_TAIL_CHARS:],
                        "elapsed_seconds": round(r.elapsed_seconds, 2)})
        except Exception as exc:  # noqa: BLE001 — 断言执行异常也计为失败
            out.append({"cmd": cmd, "allowed": True, "exit_code": 1,
                        "stdout_tail": f"{type(exc).__name__}: {str(exc)[:200]}"})
    return out
