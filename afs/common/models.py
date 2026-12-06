"""SQLAlchemy ORM 模型（详设 §4.5）。

表结构：tasks / task_results / users / audit_log / projects / runners / revoked_tokens / plans（v1.1）。
类型用方言变体：PG 用 TIMESTAMPTZ + JSONB，SQLite 降级用 DateTime + JSON（仅单测）。
默认值放 Python 侧，避免 PG 专有 server_default 破坏 SQLite 建表。
领域 VO（Pydantic）在 afs.api.schemas。
"""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

from sqlalchemy import TIMESTAMP, BigInteger, Boolean, Float, Index, Integer, String, Text
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column
from sqlalchemy.types import DateTime, JSON, TypeDecorator

from .enums import TaskState


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


class TSType(TypeDecorator):
    """跨方言时间戳：PG=TIMESTAMPTZ，其它=DateTime。"""

    impl = DateTime
    cache_ok = True

    def load_dialect_impl(self, dialect):
        if dialect.name == "postgresql":
            return dialect.type_descriptor(TIMESTAMP(timezone=True))
        return dialect.type_descriptor(DateTime())


class JSONType(TypeDecorator):
    """跨方言 JSON：PG=JSONB，其它=JSON。"""

    impl = JSON
    cache_ok = True

    def load_dialect_impl(self, dialect):
        if dialect.name == "postgresql":
            return dialect.type_descriptor(JSONB())
        return dialect.type_descriptor(JSON())


class Base(DeclarativeBase):
    pass


class Task(Base):
    __tablename__ = "tasks"

    id: Mapped[str] = mapped_column(String, primary_key=True)
    project: Mapped[str] = mapped_column(String, nullable=False)
    agent_type: Mapped[str] = mapped_column(String, nullable=False)
    slot_id: Mapped[str | None] = mapped_column(String, nullable=True)
    state: Mapped[str] = mapped_column(String, nullable=False, default=TaskState.QUEUED.value)
    prompt: Mapped[str] = mapped_column(Text, nullable=False)
    timeout: Mapped[int] = mapped_column(Integer, nullable=False, default=1800)
    created_at: Mapped[datetime] = mapped_column(TSType(), nullable=False, default=_utcnow)
    finished_at: Mapped[datetime | None] = mapped_column(TSType(), nullable=True)
    diff_path: Mapped[str | None] = mapped_column(Text, nullable=True)
    report_path: Mapped[str | None] = mapped_column(Text, nullable=True)
    report_content: Mapped[str | None] = mapped_column(Text, nullable=True)
    log_path: Mapped[str | None] = mapped_column(Text, nullable=True)
    exit_code: Mapped[int | None] = mapped_column(Integer, nullable=True)
    base_commit: Mapped[str | None] = mapped_column(Text, nullable=True)
    note: Mapped[str | None] = mapped_column(Text, nullable=True)
    memory_refs: Mapped[Any] = mapped_column(JSONType(), nullable=False, default=list)
    assigned_runner: Mapped[str | None] = mapped_column(String, nullable=True)
    claimed_by: Mapped[str | None] = mapped_column(String, nullable=True)
    attempt: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    lease_owner: Mapped[str | None] = mapped_column(String, nullable=True)
    lease_token: Mapped[str | None] = mapped_column(String, nullable=True)
    lease_expires_at: Mapped[datetime | None] = mapped_column(TSType(), nullable=True)
    last_heartbeat: Mapped[datetime | None] = mapped_column(TSType(), nullable=True)
    source_system: Mapped[str | None] = mapped_column(String, nullable=True)
    source_id: Mapped[str | None] = mapped_column(String, nullable=True)
    # v1.1 FR-14：三级分工（全部 nullable，plan_id 为空即原手工行为）
    plan_id: Mapped[str | None] = mapped_column(String, nullable=True)
    parent_task_id: Mapped[str | None] = mapped_column(String, nullable=True)
    capability: Mapped[str | None] = mapped_column(String, nullable=True)
    acceptance: Mapped[str | None] = mapped_column(Text, nullable=True)
    ai_review: Mapped[Any | None] = mapped_column(JSONType(), nullable=True)
    ai_review_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    created_by_planner: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    # P0-4：biz|probe（探针不计入交付指标，跑完自动 cancelled）
    kind: Mapped[str] = mapped_column(String, nullable=False, default="biz")
    # P0-2：失败归因 {exit_class, stderr_tail, self_report}
    failure_attribution: Mapped[Any | None] = mapped_column(JSONType(), nullable=True)
    # P0-7：人工可见告警（merge 失败等）与基线落地状态
    warning: Mapped[str | None] = mapped_column(Text, nullable=True)
    # unknown|pending|merged|failed|skipped|not_required；默认 unknown（历史数据无 merge 记录）
    merge_state: Mapped[str] = mapped_column(String, nullable=False, default="unknown")
    merge_detail: Mapped[str | None] = mapped_column(Text, nullable=True)
    # W5：断言命令（JSON 数组），Runner 完成后自动执行并判定
    acceptance_commands: Mapped[Any | None] = mapped_column(JSONType(), nullable=True)
    # W6：任务声明的产出文件清单，派工前做文件级互斥校验
    outputs: Mapped[Any | None] = mapped_column(JSONType(), nullable=True)
    # P1-1：code|design（design 任务产物人工批准后才拆编码任务）
    phase: Mapped[str] = mapped_column(String, nullable=False, default="code")
    # P1-2：I/O 契约——本任务依赖的产物文件
    inputs: Mapped[Any | None] = mapped_column(JSONType(), nullable=True)
    # P2-3：同一任务派多个 agent 时的对比组
    fanout_group: Mapped[str | None] = mapped_column(String, nullable=True)

    __table_args__ = (
        Index("idx_tasks_state", "state"),
        Index("idx_tasks_slot", "slot_id"),
        Index("uq_tasks_source", "source_system", "source_id", unique=True),
        Index("idx_tasks_plan", "plan_id"),
        Index("idx_tasks_capability", "capability"),
        Index("idx_tasks_kind", "kind"),
        Index("idx_tasks_merge_state", "merge_state"),
        Index("idx_tasks_fanout", "fanout_group"),
    )


class Plan(Base):
    """v1.1 FR-14：技术总体的一次目标拆解产物。"""

    __tablename__ = "plans"

    id: Mapped[str] = mapped_column(String, primary_key=True)
    title: Mapped[str] = mapped_column(String, nullable=False)
    description: Mapped[str | None] = mapped_column(Text, nullable=True)
    source_system: Mapped[str | None] = mapped_column(String, nullable=True)
    source_wbs_id: Mapped[str | None] = mapped_column(String, nullable=True)
    state: Mapped[str] = mapped_column(String, nullable=False, default="draft")
    priority: Mapped[str] = mapped_column(String, nullable=False, default="normal")
    created_by: Mapped[str | None] = mapped_column(String, nullable=True)
    summary: Mapped[Any | None] = mapped_column(JSONType(), nullable=True)
    # P1-1：设计冻结闸门
    design_task_id: Mapped[str | None] = mapped_column(String, nullable=True)
    design_approved: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    created_at: Mapped[datetime] = mapped_column(TSType(), nullable=False, default=_utcnow)
    updated_at: Mapped[datetime] = mapped_column(TSType(), nullable=False, default=_utcnow)


class Slot(Base):
    """动态工位注册（v1.1 §19.2 S5 扩展）：Web 面板 CRUD 的工位；与 config.yaml 静态工位合并展示。"""

    __tablename__ = "slots"

    slot_id: Mapped[str] = mapped_column(String, primary_key=True)
    runner_host: Mapped[str] = mapped_column(String, nullable=False, default="unassigned")
    caps: Mapped[Any | None] = mapped_column(JSONType(), nullable=True)
    group: Mapped[str] = mapped_column(String, nullable=False, default="default")
    agent_type: Mapped[str | None] = mapped_column(String, nullable=True)  # 该工位首选 CLI
    agent_url: Mapped[str | None] = mapped_column(String, nullable=True)   # 机器登录台地址(如 http://10.0.0.12:8050)
    label: Mapped[str | None] = mapped_column(String, nullable=True)       # 可改名显示名
    enabled: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)  # 派单开关
    created_at: Mapped[datetime] = mapped_column(TSType(), nullable=False, default=_utcnow)


class TaskResult(Base):
    """结果回传幂等表：(task_id, attempt) 唯一。"""

    __tablename__ = "task_results"

    task_id: Mapped[str] = mapped_column(String, primary_key=True)
    attempt: Mapped[int] = mapped_column(Integer, primary_key=True)
    exit_code: Mapped[int | None] = mapped_column(Integer, nullable=True)
    diff_path: Mapped[str | None] = mapped_column(Text, nullable=True)
    report_path: Mapped[str | None] = mapped_column(Text, nullable=True)
    report_content: Mapped[str | None] = mapped_column(Text, nullable=True)
    deliverables: Mapped[str | None] = mapped_column(Text, nullable=True)  # 交付物 manifest JSON
    log_path: Mapped[str | None] = mapped_column(Text, nullable=True)
    # P0-3：跨机可读的日志摘要（大文件仍留 Runner 本机）
    stdout_tail: Mapped[str | None] = mapped_column(Text, nullable=True)
    stderr_tail: Mapped[str | None] = mapped_column(Text, nullable=True)
    elapsed_seconds: Mapped[float | None] = mapped_column(Float, nullable=True)
    # W5：断言执行结果；W7：执行该任务的 CLI 版本
    acceptance_result: Mapped[Any | None] = mapped_column(JSONType(), nullable=True)
    cli_version: Mapped[str | None] = mapped_column(Text, nullable=True)
    received_at: Mapped[datetime] = mapped_column(TSType(), nullable=False, default=_utcnow)


class User(Base):
    __tablename__ = "users"

    user: Mapped[str] = mapped_column(String, primary_key=True)
    role: Mapped[str] = mapped_column(String, nullable=False)
    password_hash: Mapped[str] = mapped_column(Text, nullable=False)
    created_at: Mapped[datetime] = mapped_column(TSType(), nullable=False, default=_utcnow)


class AuditLog(Base):
    __tablename__ = "audit_log"

    id: Mapped[int] = mapped_column(
        BigInteger().with_variant(Integer, "sqlite"), primary_key=True, autoincrement=True
    )
    ts: Mapped[datetime] = mapped_column(TSType(), nullable=False, default=_utcnow)
    actor: Mapped[str | None] = mapped_column(Text, nullable=True)
    action: Mapped[str | None] = mapped_column(Text, nullable=True)
    target: Mapped[str | None] = mapped_column(Text, nullable=True)
    detail: Mapped[str | None] = mapped_column(Text, nullable=True)
    lock_layer: Mapped[str | None] = mapped_column(String, nullable=True)
    # v0.8 M-6：Runner 服务链路关联 ID
    sub: Mapped[str | None] = mapped_column(String, nullable=True)
    jti: Mapped[str | None] = mapped_column(String, nullable=True)
    kid: Mapped[str | None] = mapped_column(String, nullable=True)
    host: Mapped[str | None] = mapped_column(String, nullable=True)
    src_ip: Mapped[str | None] = mapped_column(String, nullable=True)
    task_id: Mapped[str | None] = mapped_column(String, nullable=True)
    slot_id: Mapped[str | None] = mapped_column(String, nullable=True)
    plan_id: Mapped[str | None] = mapped_column(String, nullable=True)  # v1.1 FR-14

    __table_args__ = (Index("idx_audit_ts", "ts"),)


class RevokedToken(Base):
    """Runner token jti 吊销表（§18.2）。"""

    __tablename__ = "revoked_tokens"

    jti: Mapped[str] = mapped_column(String, primary_key=True)
    revoked_at: Mapped[datetime] = mapped_column(TSType(), nullable=False, default=_utcnow)
    reason: Mapped[str | None] = mapped_column(Text, nullable=True)


class Project(Base):
    """AFS 调度项目元数据（§4.2 Project；区别于被开发项目 git）。"""

    __tablename__ = "projects"

    name: Mapped[str] = mapped_column(String, primary_key=True)
    root_path: Mapped[str] = mapped_column(Text, nullable=False)
    git_url: Mapped[str | None] = mapped_column(Text, nullable=True)
    branch: Mapped[str] = mapped_column(String, default="main")
    gitlab_project_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    # P2-7.1：项目级 SCM 凭据（token 加密存储，前端只回显末四位）
    scm_provider: Mapped[str | None] = mapped_column(String, nullable=True)   # gitlab|github|gitee
    scm_api_base: Mapped[str | None] = mapped_column(Text, nullable=True)
    scm_username: Mapped[str | None] = mapped_column(String, nullable=True)
    scm_token_enc: Mapped[str | None] = mapped_column(Text, nullable=True)
    scm_token_hint: Mapped[str | None] = mapped_column(String, nullable=True)
    # P2-7.2：PR 工作流项目级开关（None=跟随全局 review.pr_workflow）
    pr_workflow: Mapped[bool | None] = mapped_column(Boolean, nullable=True)
    label: Mapped[str | None] = mapped_column(String, nullable=True)  # 可改名显示名
    created_at: Mapped[datetime] = mapped_column(TSType(), nullable=False, default=_utcnow)


class A2aTask(Base):
    """P2-5：A2A 工单 ↔ AFS 任务映射（messageId 幂等）。"""

    __tablename__ = "a2a_tasks"

    a2a_task_id: Mapped[str] = mapped_column(String, primary_key=True)
    afs_task_id: Mapped[str] = mapped_column(String, nullable=False, index=True)
    context_id: Mapped[str | None] = mapped_column(String, nullable=True)
    message_id: Mapped[str | None] = mapped_column(String, unique=True, nullable=True)
    created_at: Mapped[datetime] = mapped_column(TSType(), nullable=False, default=_utcnow)


class A2aPushConfig(Base):
    """P2-5 三期：A2A push notification 回调配置（每个任务可配多个 url）。"""

    __tablename__ = "a2a_push_configs"

    config_id: Mapped[str] = mapped_column(String, primary_key=True)
    a2a_task_id: Mapped[str] = mapped_column(String, nullable=False, index=True)
    url: Mapped[str] = mapped_column(Text, nullable=False)
    token: Mapped[str | None] = mapped_column(Text, nullable=True)
    # 上次已通知的 A2A 状态，用于去重（input-required/终态才推送）
    last_state: Mapped[str | None] = mapped_column(String, nullable=True)
    created_at: Mapped[datetime] = mapped_column(TSType(), nullable=False, default=_utcnow)

    __table_args__ = (
        Index("uq_a2a_push_task_url", "a2a_task_id", "url", unique=True),
    )


class Runner(Base):
    """Runner workload identity 登记（§18.2）。"""

    __tablename__ = "runners"

    runner_id: Mapped[str] = mapped_column(String, primary_key=True)
    hostname: Mapped[str] = mapped_column(String, nullable=False)
    pubkey: Mapped[str | None] = mapped_column(Text, nullable=True)
    identity_epoch: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    revoked: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    registered_at: Mapped[datetime] = mapped_column(TSType(), nullable=False, default=_utcnow)
    last_seen: Mapped[datetime | None] = mapped_column(TSType(), nullable=True)
    label: Mapped[str | None] = mapped_column(String, nullable=True)  # 可改名显示名
    os: Mapped[str | None] = mapped_column(String, nullable=True)
    ip: Mapped[str | None] = mapped_column(String, nullable=True)
    agent_status: Mapped[Any | None] = mapped_column(JSONType(), nullable=True)  # 本机 CLI 登录态
