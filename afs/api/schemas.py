"""Pydantic 请求/响应 DTO（详设 §7.2 + v0.8 runner 端点）。"""

from __future__ import annotations

from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, Field

from ..common.enums import AgentType, TaskState, UserRole


class LoginIn(BaseModel):
    user: str
    password: str


class LoginOut(BaseModel):
    token: str
    user: str
    role: str


class MeOut(BaseModel):
    user: str
    role: str


class ProjectIn(BaseModel):
    name: str = Field(..., min_length=1)
    root: str = Field(..., min_length=1)  # 必填非空，否则派工时 Runner 找不到 repo 静默卡住
    git_url: str | None = None
    branch: str | None = None
    create_gitlab_repo: bool = False
    namespace: str | None = None


class ProjectVO(BaseModel):
    name: str
    root_path: str
    git_url: str | None
    branch: str
    gitlab_project_id: int | None = None
    # P2-7.1：项目级 SCM（token 只回显是否配置与末四位）
    scm_provider: str | None = None
    scm_api_base: str | None = None
    scm_username: str | None = None
    scm_token_set: bool = False
    scm_token_hint: str | None = None
    pr_workflow: bool | None = None  # None=跟随全局


class TaskIn(BaseModel):
    project: str
    agent_type: AgentType | str
    prompt: str
    slot_id: str | None = None
    timeout: int | None = None
    assigned_runner: str | None = None
    fanout: int = 1
    kind: str | None = None  # P0-4：biz|probe；不传按 prompt 规则识别
    # W5：断言命令（argv 数组的数组），Runner 完成后自动执行；任一非 0 → 任务失败
    acceptance_commands: list[list[str]] | None = None
    # W6：产出文件清单，派工前做文件级互斥校验
    outputs: list[str] | None = None
    inputs: list[str] | None = None  # P1-2：依赖的产物文件


class TaskVO(BaseModel):
    id: str
    project: str
    agent_type: str
    slot_id: str | None
    state: TaskState | str
    prompt: str
    created_at: datetime
    finished_at: datetime | None = None
    diff_path: str | None = None
    report_path: str | None = None
    exit_code: int | None = None
    note: str | None = None
    attempt: int = 0
    claimed_by: str | None = None
    acceptance: str | None = None   # 验收清单（Markdown - [x]/- [ ]）
    kind: str = "biz"                # P0-4：biz|probe
    warning: str | None = None       # P0-7：人工可见告警（merge 失败等）
    merge_state: str = "unknown"     # P0-7：unknown|pending|merged|failed|skipped|not_required
    failure_attribution: dict[str, Any] | None = None  # P0-2：失败归因
    ai_review: dict[str, Any] | None = None            # P0-6：AI 初审结论
    phase: str = "code"                                # P1-1：code|design
    inputs: list[str] | None = None                    # P1-2：依赖的产物文件
    fanout_group: str | None = None                    # P2-3：fan-out 对比组


class ClaimOut(BaseModel):
    id: str
    project: str
    agent_type: str
    slot_id: str | None
    prompt: str
    timeout: int
    attempt: int
    lease_token: str
    base_commit: str | None = None
    kind: str = "biz"
    # W5：断言命令；W6：产出清单；P1-2：依赖清单（Runner 执行/校验用）
    acceptance_commands: Any | None = None
    outputs: Any | None = None
    inputs: Any | None = None
    phase: str = "code"


class HeartbeatIn(BaseModel):
    task_id: str
    attempt: int
    lease_token: str
    progress: str | None = None


class ReleaseIn(BaseModel):
    task_id: str
    attempt: int
    lease_token: str
    reason: str | None = None


class ResultIn(BaseModel):
    task_id: str
    attempt: int
    lease_token: str
    runner_id: str
    diff_path: str | None = None
    report_path: str | None = None
    report_content: str | None = None
    deliverables: str | None = None   # 交付物 manifest JSON
    log_path: str | None = None
    exit_code: int
    memory_refs: list[dict] | None = None
    # P0-2 / P0-3：失败归因与跨机可读日志摘要（大文件留 Runner 本机）
    stdout_tail: str | None = None
    stderr_tail: str | None = None
    elapsed_seconds: float | None = None
    failure_attribution: dict[str, Any] | None = None
    # W5：断言执行结果；W7：执行该任务的 CLI 版本
    acceptance_result: list[dict] | None = None
    cli_version: str | None = None


class RunnerRegisterIn(BaseModel):
    runner_id: str
    hostname: str
    slots: list[str] = Field(default_factory=list)
    agent_types: list[str] = Field(default_factory=list)
    agent_status: list[dict] = Field(default_factory=list)  # 本机各 CLI 登录态（Runner 上报）
    os: str | None = None
    ip: str | None = None
    pubkey: str | None = None
    bootstrap_token: str


class RunnerStatusIn(BaseModel):
    """P0-1：Runner 周期状态上报（刷新 last_seen + agent_status，不写审计）。"""

    agent_status: list[dict] = Field(default_factory=list)


class RunnerRegisterOut(BaseModel):
    runner_id: str
    token: str
    token_ttl_minutes: int


class ReviewIn(BaseModel):
    task_id: str
    note: str | None = None


class RejectIn(BaseModel):
    task_id: str
    note: str


class MergeNotesIn(BaseModel):
    project: str
    content: str


class MemoryRefVO(BaseModel):
    id: str
    task_id: str
    kind: Literal["observation", "reasoning", "git"]
    ref: str
    summary: str
    created_at: datetime | None = None


class ErrorOut(BaseModel):
    code: str
    message: str
    detail: dict[str, Any] = Field(default_factory=dict)
