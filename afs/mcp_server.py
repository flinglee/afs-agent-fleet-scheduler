"""P2-5：把 AFS 暴露为 MCP 工具服务器（stdio JSON-RPC）。

外部编排器（Claude Desktop / 其他 agent）可通过 MCP 调用：
项目列表、派单、任务查询/取消、评审列表/采纳/驳回、计划创建/查询/派工。
运行：`afsctl mcp-serve`（本地 stdio，不额外开端口）。
"""

from __future__ import annotations

import json
import sys
from typing import Any

from . import __version__

PROTOCOL_FALLBACK = "2024-11-05"


def _task_summary(t) -> dict:
    return {
        "id": t.id, "project": t.project, "agent_type": t.agent_type,
        "state": t.state, "kind": getattr(t, "kind", None) or "biz",
        "slot_id": t.slot_id, "attempt": t.attempt,
        "created_at": str(t.created_at) if t.created_at else None,
        "finished_at": str(t.finished_at) if t.finished_at else None,
        "exit_code": t.exit_code, "note": t.note,
        "merge_state": getattr(t, "merge_state", None),
        "warning": getattr(t, "warning", None),
        "ai_review": getattr(t, "ai_review", None),
        "failure_attribution": getattr(t, "failure_attribution", None),
    }


def _tool(name: str, description: str, properties: dict,
          required: list[str] | None = None) -> dict:
    return {
        "name": name,
        "description": description,
        "inputSchema": {
            "type": "object",
            "properties": properties,
            "required": required or [],
            "additionalProperties": False,
        },
    }


TOOLS = [
    _tool("afs_project_list", "列出 AFS 已登记项目", {}),
    _tool("afs_submit_task",
          "直接提交一个任务（单条，非 plan 拆解）；返回任务摘要",
          {
              "project": {"type": "string"},
              "agent_type": {"type": "string"},
              "prompt": {"type": "string"},
              "kind": {"type": "string", "enum": ["biz", "probe"]},
              "slot_id": {"type": "string"},
              "assigned_runner": {"type": "string"},
              "timeout": {"type": "integer"},
              "plan_id": {"type": "string"},
              "outputs": {"type": "array", "items": {"type": "string"}},
              "inputs": {"type": "array", "items": {"type": "string"}},
              "acceptance_commands": {"type": "array",
                                      "items": {"type": "array", "items": {"type": "string"}}},
          },
          ["project", "agent_type", "prompt"]),
    _tool("afs_task_get", "查询任务状态/评审/合并信息",
          {"task_id": {"type": "string"}}, ["task_id"]),
    _tool("afs_task_cancel", "取消排队或运行中的任务",
          {"task_id": {"type": "string"}}, ["task_id"]),
    _tool("afs_review_list", "列出待人工评审的任务",
          {"limit": {"type": "integer"}}),
    _tool("afs_review_accept", "采纳一个待评审任务（会触发 merge 或 PR）",
          {"task_id": {"type": "string"}, "note": {"type": "string"}}, ["task_id"]),
    _tool("afs_review_reject", "驳回一个待评审任务（必须给原因）",
          {"task_id": {"type": "string"}, "note": {"type": "string"}},
          ["task_id", "note"]),
    _tool("afs_plan_create", "创建一个计划（默认设计冻结：先生成 design 任务）",
          {"title": {"type": "string"}, "description": {"type": "string"},
           "project": {"type": "string"}, "design_first": {"type": "boolean"}},
          ["title"]),
    _tool("afs_plan_get", "查询计划详情（含任务/DAG/设计闸门）",
          {"plan_id": {"type": "string"}}, ["plan_id"]),
    _tool("afs_plan_dispatch", "派发计划中已批准的任务",
          {"plan_id": {"type": "string"},
           "task_ids": {"type": "array", "items": {"type": "string"}}},
          ["plan_id"]),
]


class ToolError(Exception):
    pass


class AfsMcpServer:
    def __init__(self, cfg=None) -> None:
        from .common.config import load_config

        self.cfg = cfg or load_config()

    # ---------- JSON-RPC 分发 ----------

    def handle(self, msg: dict) -> dict | None:
        method = msg.get("method")
        msg_id = msg.get("id")
        if method == "notifications/initialized":
            return None
        if method == "initialize":
            params = msg.get("params") or {}
            return self._ok(msg_id, {
                "protocolVersion": params.get("protocolVersion") or PROTOCOL_FALLBACK,
                "capabilities": {"tools": {"listChanged": False}},
                "serverInfo": {"name": "afs", "title": "Agent Fleet Scheduler",
                               "version": __version__},
                "instructions": "AFS 多机 AI 任务调度：用 afs_submit_task 派单，"
                                "afs_review_* 做验收，afs_plan_* 走设计冻结流程。",
            })
        if method == "ping":
            return self._ok(msg_id, {})
        if method == "tools/list":
            return self._ok(msg_id, {"tools": TOOLS})
        if method == "tools/call":
            return self._call_tool(msg_id, msg.get("params") or {})
        if msg_id is None:
            return None
        return self._err(msg_id, -32601, f"method not found: {method}")

    def _call_tool(self, msg_id, params: dict) -> dict:
        name = str(params.get("name") or "")
        args = params.get("arguments") or {}
        db = self._session()
        try:
            result = self._dispatch(name, args, db)
            return self._ok(msg_id, {"content": [{"type": "text",
                                                  "text": json.dumps(result, ensure_ascii=False,
                                                                     indent=2)}],
                                     "isError": False})
        except Exception as exc:  # noqa: BLE001 — 工具错误回给调用方
            return self._ok(msg_id, {"content": [{"type": "text",
                                                  "text": f"{type(exc).__name__}: {exc}"}],
                                     "isError": True})
        finally:
            db.close()

    def _dispatch(self, name: str, args: dict, db) -> Any:
        if name == "afs_project_list":
            from .common.models import Project

            return [{"name": p.name, "git_url": p.git_url, "branch": p.branch}
                    for p in db.query(Project).all()]
        if name == "afs_submit_task":
            return self._submit(db, args)
        if name == "afs_task_get":
            from .common.models import Task

            t = db.get(Task, self._need(args, "task_id"))
            if not t:
                raise ToolError("task not found")
            return {**_task_summary(t), "prompt": t.prompt}
        if name == "afs_task_cancel":
            return _task_summary(self._state().task_queue.cancel(
                db, self._need(args, "task_id"), actor="mcp"))
        if name == "afs_review_list":
            from .scheduler.review import HUMAN_REVIEW_STATES

            limit = int(args.get("limit") or 20)
            from .common.models import Task

            rows = db.query(Task).filter(Task.state.in_(HUMAN_REVIEW_STATES)) \
                .order_by(Task.created_at).limit(limit).all()
            return [_task_summary(t) for t in rows]
        if name == "afs_review_accept":
            return _task_summary(self._state().review.accept(
                db, self._need(args, "task_id"), note=args.get("note"), actor="mcp"))
        if name == "afs_review_reject":
            return _task_summary(self._state().review.reject(
                db, self._need(args, "task_id"), note=self._need(args, "note"), actor="mcp"))
        if name == "afs_plan_create":
            plan = self._state().planner.create_goal(
                db, title=self._need(args, "title"),
                description=str(args.get("description") or ""),
                project=str(args.get("project") or "default"),
                actor="mcp", design_first=args.get("design_first"))
            return {"plan_id": plan.id, "title": plan.title, "state": plan.state,
                    "design_task_id": getattr(plan, "design_task_id", None)}
        if name == "afs_plan_get":
            return self._state().planner.get_plan(db, self._need(args, "plan_id"))
        if name == "afs_plan_dispatch":
            return self._state().planner.dispatch(
                db, self._need(args, "plan_id"), task_ids=args.get("task_ids"), actor="mcp")
        raise ToolError(f"unknown tool: {name}")

    def _submit(self, db, args: dict) -> dict:
        from .api.routes_task import _bind_biz_runner, _check_active_outputs
        from .common.kind_rules import classify_kind
        from .common.models import Project

        project = self._need(args, "project")
        if not db.get(Project, project):
            raise ToolError(f"project {project} not found")
        prompt = self._need(args, "prompt")
        kind = classify_kind(prompt, args.get("kind"))
        assigned = _bind_biz_runner(db, self.cfg, kind, args.get("assigned_runner"))
        outputs = args.get("outputs")
        _check_active_outputs(db, project, outputs)
        task = self._state().task_queue.submit(
            db, project=project, agent_type=self._need(args, "agent_type"),
            prompt=prompt, slot_id=args.get("slot_id"), timeout=args.get("timeout"),
            assigned_runner=assigned, actor="mcp", kind=kind,
            plan_id=args.get("plan_id"), acceptance_commands=args.get("acceptance_commands"),
            outputs=outputs, inputs=args.get("inputs"),
        )
        return _task_summary(task)

    # ---------- 基础设施 ----------

    def _session(self):
        from . import database

        return database.get_session_factory()()

    def _state(self):
        from .api.deps import get_state, init_state

        try:
            return get_state()
        except RuntimeError:
            return init_state(self.cfg)

    @staticmethod
    def _need(args: dict, key: str) -> str:
        val = args.get(key)
        if val is None or str(val).strip() == "":
            raise ToolError(f"missing required argument: {key}")
        return str(val)

    @staticmethod
    def _ok(msg_id, result: dict) -> dict:
        return {"jsonrpc": "2.0", "id": msg_id, "result": result}

    @staticmethod
    def _err(msg_id, code: int, message: str) -> dict:
        return {"jsonrpc": "2.0", "id": msg_id, "error": {"code": code, "message": message}}


def serve_stdio(cfg=None) -> None:
    """MCP stdio 主循环：一行一个 JSON-RPC；日志只写 stderr。"""
    from . import database
    from .common.config import load_config

    cfg = cfg or load_config()
    try:
        database.get_session_factory()
    except RuntimeError:
        database.configure(cfg)
    server = AfsMcpServer(cfg)
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        try:
            msg = json.loads(line)
        except json.JSONDecodeError:
            resp = {"jsonrpc": "2.0", "id": None,
                    "error": {"code": -32700, "message": "parse error"}}
        else:
            try:
                resp = server.handle(msg)
            except Exception as exc:  # noqa: BLE001
                resp = {"jsonrpc": "2.0", "id": msg.get("id") if isinstance(msg, dict) else None,
                        "error": {"code": -32603, "message": f"{type(exc).__name__}: {exc}"}}
        if resp is not None:
            sys.stdout.write(json.dumps(resp, ensure_ascii=False) + "\n")
            sys.stdout.flush()


if __name__ == "__main__":
    serve_stdio()


# ---------- HTTP 传输（控制面 /api/mcp，复用 Web Bearer 鉴权） ----------

from fastapi import APIRouter, Depends  # noqa: E402
from fastapi.responses import JSONResponse, Response  # noqa: E402

from .api.deps import current_user  # noqa: E402

router = APIRouter(prefix="/api/mcp", tags=["mcp"])


@router.post("")
def mcp_http(message: dict, _user=Depends(current_user)) -> Response:
    """无状态 Streamable HTTP：单条 JSON-RPC 进、单条 JSON 出；通知返回 202。"""
    from .api.deps import get_state

    resp = AfsMcpServer(get_state().cfg).handle(message)
    if resp is None:
        return Response(status_code=202)
    return JSONResponse(resp)


@router.get("")
def mcp_http_info() -> Response:
    return Response(status_code=405, headers={"Allow": "POST"},
                    content="MCP HTTP endpoint: POST JSON-RPC (Bearer token required)")
