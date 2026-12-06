"""P2-5：ACP（Agent Client Protocol）客户端适配器。

stdio + 换行分隔 JSON-RPC：`initialize` → `session/new` → `session/prompt`，
流式收集 `session/update` 的文本块，自动批准/拒绝工具权限请求。
任何实现 ACP 的 agent 只需配置 `acp.agent_command`，不用再写 CLI 适配器。
"""

from __future__ import annotations

import json
import os
import queue
import shlex
import shutil
import subprocess
import threading
import time
from pathlib import Path

from ...common.errors import AfsError, CliNotAuthenticated
from ...common.enums import AgentType
from . import AdapterInput, AdapterResult, BaseAdapter


class AcpAdapter(BaseAdapter):
    name = AgentType.ACP

    def __init__(self, cfg=None) -> None:
        self.cfg = cfg

    @property
    def _acp(self):
        from ...common.config import AcpConfig

        return getattr(self.cfg, "acp", None) or AcpConfig()

    def build_command(self, inp: AdapterInput) -> list[str]:
        cmd = list(getattr(self._acp, "agent_command", []) or [])
        if not cmd:
            raw = (os.environ.get("AFS_ACP_COMMAND") or "").strip()
            if raw:
                cmd = shlex.split(raw)
        if not cmd:
            raise AfsError("ACP agent_command 未配置（config.acp.agent_command 或 AFS_ACP_COMMAND）")
        return [str(x) for x in cmd]

    def preflight(self, inp: AdapterInput) -> None:
        cmd = self.build_command(inp)
        exe = cmd[0]
        if not (Path(exe).exists() or shutil.which(exe)):
            raise CliNotAuthenticated("acp", inp.host)

    def run(self, inp: AdapterInput) -> AdapterResult:
        cmd = self.build_command(inp)
        env = os.environ.copy()
        env.pop("PYTHONPATH", None)
        if inp.env:
            env.update(inp.env)
        try:
            proc = subprocess.Popen(
                cmd, cwd=str(inp.worktree_path), env=env,
                stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                text=True, encoding="utf-8", errors="replace", bufsize=1,
                start_new_session=(os.name != "nt"),
            )
        except FileNotFoundError as exc:
            raise CliNotAuthenticated("acp", inp.host) from exc

        from ..process_monitor import (_kill_tree, register_active, sanitize_stderr,
                                       unregister_active)

        register_active(inp.task_id, proc)
        started = time.monotonic()
        stderr_box: list[str] = []
        text_parts: list[str] = []
        tool_titles: list[str] = []
        session_id: str | None = None
        stop_reason: str | None = None
        error: str | None = None
        auto_approve = bool(getattr(self._acp, "auto_approve", True))

        def _drain_err() -> None:
            try:
                for line in proc.stderr:
                    stderr_box.append(line)
            except Exception:  # noqa: BLE001
                pass

        threading.Thread(target=_drain_err, daemon=True).start()

        lines: queue.Queue = queue.Queue()

        def _drain_out() -> None:
            try:
                for line in proc.stdout:
                    lines.put(line)
            except Exception:  # noqa: BLE001
                pass
            lines.put(None)

        threading.Thread(target=_drain_out, daemon=True).start()

        def send(method: str, params: dict, req_id: int | None = None) -> None:
            msg: dict = {"jsonrpc": "2.0", "method": method, "params": params}
            if req_id is not None:
                msg["id"] = req_id
            proc.stdin.write(json.dumps(msg, ensure_ascii=False) + "\n")
            proc.stdin.flush()

        def respond(req_id, result: dict | None = None, error_obj: dict | None = None) -> None:
            msg: dict = {"jsonrpc": "2.0", "id": req_id}
            if error_obj is not None:
                msg["error"] = error_obj
            else:
                msg["result"] = result or {}
            proc.stdin.write(json.dumps(msg, ensure_ascii=False) + "\n")
            proc.stdin.flush()

        deadline = started + max(30, int(inp.timeout))
        init_id = 1
        new_id: int | None = None
        prompt_id: int | None = None
        phase = "init"

        send("initialize", {
            "protocolVersion": int(getattr(self._acp, "protocol_version", 1)),
            "clientCapabilities": {"fs": {"readTextFile": False, "writeTextFile": False},
                                   "terminal": False},
            "clientInfo": {"name": "afs-runner", "title": "AFS Runner", "version": "1.1"},
        }, init_id)

        try:
            while True:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    error = f"ACP timeout after {int(deadline - started)}s"
                    if session_id:
                        try:
                            send("session/cancel", {"sessionId": session_id})
                            stop_reason = self._drain_cancel(
                                lines, session_id, prompt_id, text_parts,
                                float(getattr(self._acp, "cancel_grace_seconds", 5)),
                                respond)
                        except Exception:  # noqa: BLE001
                            pass
                    break
                try:
                    line = lines.get(timeout=remaining)
                except queue.Empty:
                    continue
                if line is None:
                    error = error or "agent exited without a prompt response"
                    break
                line = line.strip()
                if not line:
                    continue
                try:
                    msg = json.loads(line)
                except json.JSONDecodeError:
                    continue
                method = msg.get("method")
                if method == "session/update":
                    self._collect_update(msg.get("params") or {}, text_parts, tool_titles)
                    continue
                if method == "session/request_permission":
                    respond(msg.get("id"),
                            self._permission_result(msg.get("params") or {}, auto_approve))
                    continue
                if method and "id" in msg:
                    respond(msg.get("id"),
                            error_obj={"code": -32601, "message": f"unsupported method: {method}"})
                    continue

                if msg.get("error"):
                    error = f"agent error: {json.dumps(msg['error'], ensure_ascii=False)[:300]}"
                    break

                rid = msg.get("id")
                if phase == "init" and rid == init_id:
                    result = msg.get("result") or {}
                    if result.get("protocolVersion") not in (None, int(getattr(self._acp, "protocol_version", 1))):
                        error = f"unsupported protocolVersion: {result.get('protocolVersion')}"
                        break
                    new_id = 2
                    phase = "new"
                    send("session/new", {"cwd": str(inp.worktree_path), "mcpServers": []}, new_id)
                elif phase == "new" and rid == new_id:
                    result = msg.get("result") or {}
                    session_id = result.get("sessionId")
                    if not session_id:
                        error = "session/new returned no sessionId"
                        break
                    prompt_id = 3
                    phase = "prompt"
                    send("session/prompt", {
                        "sessionId": session_id,
                        "prompt": [{"type": "text", "text": inp.prompt}],
                    }, prompt_id)
                elif phase == "prompt" and rid == prompt_id:
                    stop_reason = (msg.get("result") or {}).get("stopReason")
                    break
        finally:
            try:
                proc.stdin.close()
            except Exception:  # noqa: BLE001
                pass
            if proc.poll() is None:
                try:
                    proc.terminate()
                    proc.wait(timeout=5)
                except Exception:  # noqa: BLE001
                    _kill_tree(proc)
            unregister_active(inp.task_id)

        elapsed = time.monotonic() - started
        stderr = sanitize_stderr("".join(stderr_box))
        if error and error not in stderr:
            stderr = (stderr + f"\n[acp] {error}").strip()
        if stop_reason == "end_turn":
            exit_code = 0
        elif stop_reason == "cancelled":
            exit_code = 130
        else:
            exit_code = -9 if error and "timeout" in error else 1
        stdout = "".join(text_parts)
        if not stdout and tool_titles:
            stdout = "\n".join(t if t.startswith("[tool]") else f"[tool] {t}" for t in tool_titles)
        return AdapterResult(exit_code=exit_code, stdout=stdout, stderr=stderr,
                             elapsed_seconds=elapsed, log_path=None)

    # ---------- 内部 ----------

    @staticmethod
    def _collect_update(params: dict, text_parts: list[str], tool_titles: list[str]) -> None:
        update = params.get("update") or {}
        kind = update.get("sessionUpdate")
        if kind == "agent_message_chunk":
            content = update.get("content") or {}
            if content.get("type") == "text":
                text_parts.append(content.get("text") or "")
        elif kind == "tool_call":
            if update.get("title"):
                tool_titles.append(str(update["title"]))
        elif kind == "tool_call_update":
            for item in update.get("content") or []:
                inner = (item or {}).get("content") or {}
                if (item or {}).get("type") == "content" and inner.get("type") == "text":
                    text_parts.append(inner.get("text") or "")

    @staticmethod
    def _permission_result(params: dict, auto_approve: bool) -> dict:
        options = params.get("options") or []
        if not auto_approve:
            return {"outcome": {"outcome": "cancelled"}}
        for wanted in ("allow_once", "allow_always"):
            for opt in options:
                if opt.get("kind") == wanted and opt.get("optionId"):
                    return {"outcome": {"outcome": "selected", "optionId": opt["optionId"]}}
        for opt in options:
            if str(opt.get("kind", "")).startswith("reject") and opt.get("optionId"):
                return {"outcome": {"outcome": "selected", "optionId": opt["optionId"]}}
        return {"outcome": {"outcome": "cancelled"}}

    def _drain_cancel(self, lines: queue.Queue, session_id: str, prompt_id: int | None,
                      text_parts: list[str], grace: float, respond) -> str | None:
        """取消后短暂等待；期间继续收集文本并拒绝权限请求。"""
        end = time.monotonic() + max(0.5, grace)
        while True:
            remaining = end - time.monotonic()
            if remaining <= 0:
                return None
            try:
                line = lines.get(timeout=remaining)
            except queue.Empty:
                return None
            if line is None:
                return None
            try:
                msg = json.loads(line.strip())
            except Exception:  # noqa: BLE001
                continue
            if msg.get("method") == "session/update":
                self._collect_update(msg.get("params") or {}, text_parts, [])
                continue
            if msg.get("method") == "session/request_permission" and msg.get("id") is not None:
                try:
                    respond(msg.get("id"), {"outcome": {"outcome": "cancelled"}})
                except Exception:  # noqa: BLE001
                    pass
                continue
            if prompt_id is not None and msg.get("id") == prompt_id:
                return (msg.get("result") or {}).get("stopReason")
