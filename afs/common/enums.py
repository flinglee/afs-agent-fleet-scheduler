"""状态与类型枚举（对应详设 §4.3）。"""

from enum import StrEnum


class SlotState(StrEnum):
    IDLE = "idle"
    RUNNING = "running"
    REVIEW = "review"
    FAILED = "failed"
    ACCEPTED = "accepted"
    REJECTED = "rejected"
    OFFLINE = "offline"


class TaskState(StrEnum):
    QUEUED = "queued"
    PLANNED = "planned"            # v1.1 FR-14：planner 已拆出，等待人确认/依赖满足
    RUNNING = "running"
    REVIEW = "review"              # 保留：手工派单（plan_id IS NULL）的旧评审路径
    REVIEW_AI = "review_ai"        # v1.1 FR-14：等待 AI 初审
    REVIEW_HUMAN = "review_human"  # v1.1 FR-14：AI 通过，等人终审
    ACCEPTED = "accepted"
    REJECTED = "rejected"
    FAILED = "failed"
    CANCELLED = "cancelled"


class AgentType(StrEnum):
    QODER = "qoder"
    QWEN_CODE = "qwen_code"
    CODEBUDDY = "codebuddy"
    TR = "trae"
    DOUBAO = "doubao_api"
    HERMES = "hermes"
    ACP = "acp"  # P2-5：通用 ACP 客户端（命令由 config.acp.agent_command 指定）


class EventType(StrEnum):
    SLOT_UPDATED = "slot.updated"
    TASK_UPDATED = "task.updated"
    REVIEW_UPDATED = "review.updated"
    RUNNER_UPDATED = "runner.updated"
    PLAN_UPDATED = "plan.updated"  # v1.1 FR-14：计划进度/风险汇总


class UserRole(StrEnum):
    SUPERVISOR = "supervisor"
    WORKER = "worker"


class RunnerScope(StrEnum):
    CLAIM = "claim"
    HEARTBEAT = "heartbeat"
    RESULT = "result"
