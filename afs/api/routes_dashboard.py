"""老板视图：一页看全局完成率 / agent 用量 / 耗时 / 卡点（只读汇总）。

口径：数据来自 tasks 表，不做金额估算（系统无成本字段）；
"成本"用 agent 任务占比 + 累计执行耗时（小时）作为代理指标，不虚构数字。

P0 口径（改进方案 v2.1）：
- 主指标只统计业务任务（kind != probe），探针单列；
- 新增「accepted 未落地」（基线落地断裂）、业务 AI 评审覆盖率、失败归因可见率、审计噪音条数与每任务审计条数。
"""

from __future__ import annotations

from collections import Counter
from datetime import datetime, timedelta, timezone

from fastapi import APIRouter, Depends
from sqlalchemy import text
from sqlalchemy.orm import Session

from ..common.enums import TaskState
from ..common.kind_rules import PROBE
from ..common.models import Task
from ..database import get_db
from .deps import current_user, get_state, require_supervisor

router = APIRouter(tags=["dashboard"])

_TERMINAL = {TaskState.ACCEPTED.value, TaskState.REJECTED.value, TaskState.CANCELLED.value,
             TaskState.FAILED.value}
_NOT_LANDED = ("pending", "failed", "skipped")
# 每任务审计条数超过该值视为异常膨胀（正常生命周期约 4-6 条）
AUDIT_PER_TASK_ALARM = 8


@router.get("/api/dashboard/overview")
def dashboard_overview(db: Session = Depends(get_db),
                       _user=Depends(current_user)) -> dict:
    all_tasks = db.query(Task).all()
    tasks = [t for t in all_tasks if (getattr(t, "kind", None) or "biz") != PROBE]
    probes = [t for t in all_tasks if (getattr(t, "kind", None) or "biz") == PROBE]
    total = len(tasks)
    by_state = Counter(t.state for t in tasks)

    accepted = by_state.get(TaskState.ACCEPTED.value, 0)
    # 完成率分母排除草稿/已取消：只看真正进入执行的事项
    executed = sum(n for s, n in by_state.items()
                   if s not in {TaskState.PLANNED.value, TaskState.CANCELLED.value})
    completion = round(accepted / executed * 100, 1) if executed else 0.0

    by_agent = Counter(t.agent_type for t in tasks)
    by_project = Counter(t.project for t in tasks)

    # SQLite 测试库里是 naive datetime，PG 是 aware；统一成 UTC aware 再比较
    now = datetime.now(timezone.utc)

    def _aware(dt):
        if dt is None:
            return None
        return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)

    hours = 0.0
    for t in tasks:
        if t.finished_at and t.created_at and t.state in _TERMINAL | {TaskState.REVIEW.value}:
            delta = t.finished_at - t.created_at
            hours += delta.total_seconds() / 3600

    stalled = [t.id for t in tasks
               if t.state == TaskState.RUNNING.value
               and _aware(t.lease_expires_at) is not None
               and _aware(t.lease_expires_at) < now]
    pending_review = by_state.get(TaskState.REVIEW_HUMAN.value, 0) + by_state.get(TaskState.REVIEW_AI.value, 0)
    failed = by_state.get(TaskState.FAILED.value, 0)

    # 近 7 天趋势（按创建日）
    day_counts: Counter[str] = Counter()
    for t in tasks:
        if t.created_at:
            day_counts[t.created_at.date().isoformat()] += 1
    trend = []
    for i in range(6, -1, -1):
        d = (now - timedelta(days=i)).date().isoformat()
        trend.append({"date": d, "created": day_counts.get(d, 0)})

    # P0-7：基线落地（accepted 不等于落地）
    accepted_tasks = [t for t in tasks if t.state == TaskState.ACCEPTED.value]
    merged = sum(1 for t in accepted_tasks if (t.merge_state or "unknown") == "merged")
    not_landed = [t.id for t in accepted_tasks if (t.merge_state or "unknown") in _NOT_LANDED]
    unknown = sum(1 for t in accepted_tasks if (t.merge_state or "unknown") == "unknown")

    # P0-6 前置①：业务任务 AI 评审覆盖率
    with_verdict = sum(1 for t in tasks
                       if isinstance(t.ai_review, dict) and t.ai_review.get("verdict"))

    # P0-2：失败归因可见率
    failed_tasks = [t for t in tasks if t.state == TaskState.FAILED.value]
    attributed = sum(1 for t in failed_tasks if t.failure_attribution)

    # P0-5 新口径（续 71）：噪音 = 周期性非业务事件（runner.*）；任务级审计保留并按 task_id 串链。
    # CASE 写法兼容 PG 与 SQLite。
    cutoff = now - timedelta(hours=24)
    rows = db.execute(text(
        "SELECT count(*) AS total, "
        "sum(CASE WHEN action LIKE 'runner.%' THEN 1 ELSE 0 END) AS noise, "
        "sum(CASE WHEN task_id IS NOT NULL THEN 1 ELSE 0 END) AS task_level, "
        "count(DISTINCT task_id) AS tasks "
        "FROM audit_log WHERE ts >= :cutoff"), {"cutoff": cutoff}).fetchone()
    audit_total = int(rows[0] or 0) if rows else 0
    audit_noise = int(rows[1] or 0) if rows else 0
    audit_task_level = int(rows[2] or 0) if rows else 0
    audit_tasks = int(rows[3] or 0) if rows else 0
    audit_per_task = round(audit_task_level / audit_tasks, 2) if audit_tasks else 0.0

    probe_states = Counter(t.state for t in probes)

    # P2-8：用量/成本代理——按 plan 与 agent 汇总任务数与耗时（无单价，耗时即成本代理）
    from ..common.models import Plan

    plan_titles = {p.id: p.title for p in db.query(Plan).all()}
    plan_agg: dict[str, dict] = {}
    agent_hours: dict[str, float] = {}
    for t in tasks:
        if not t.plan_id:
            continue
        item = plan_agg.setdefault(t.plan_id, {
            "plan_id": t.plan_id, "title": plan_titles.get(t.plan_id, t.plan_id),
            "tasks": 0, "accepted": 0, "hours": 0.0})
        item["tasks"] += 1
        if t.state == TaskState.ACCEPTED.value:
            item["accepted"] += 1
        if t.finished_at and t.created_at and t.state in _TERMINAL | {TaskState.REVIEW.value}:
            delta = (t.finished_at - t.created_at).total_seconds() / 3600
            item["hours"] += delta
            agent_hours[t.agent_type] = agent_hours.get(t.agent_type, 0.0) + delta
    cost_by_plan = sorted(
        ({**v, "hours": round(v["hours"], 2)} for v in plan_agg.values()),
        key=lambda x: x["hours"], reverse=True)[:20]
    cost_by_agent = sorted(
        ({"agent": a, "tasks": by_agent.get(a, 0), "hours": round(h, 2)}
         for a, h in agent_hours.items()),
        key=lambda x: x["hours"], reverse=True)

    return {
        "total": total,
        "completion_pct": completion,
        "accepted": accepted,
        "by_state": dict(by_state),
        "by_agent": dict(by_agent.most_common()),
        "by_project": dict(by_project.most_common()),
        "execution_hours": round(hours, 1),
        "blockers": {
            "stalled": len(stalled),
            "stalled_ids": stalled[:20],
            "pending_review": pending_review,
            "failed": failed,
        },
        "trend": trend,
        "probe": {
            "total": len(probes),
            "by_state": dict(probe_states),
            "failed": probe_states.get(TaskState.FAILED.value, 0),
        },
        "baseline": {
            "accepted": len(accepted_tasks),
            "merged": merged,
            "not_landed": len(not_landed),
            "not_landed_ids": not_landed[:20],
            "unknown": unknown,
            "unknown_ids": [t.id for t in accepted_tasks
                            if (t.merge_state or "unknown") == "unknown"][:20],
        },
        "ai_coverage": {
            "biz_total": total,
            "with_verdict": with_verdict,
            "pct": round(with_verdict / total * 100, 1) if total else 0.0,
        },
        "failed_attribution_pct": round(attributed / len(failed_tasks) * 100, 1) if failed_tasks else 100.0,
        "audit": {
            "total_24h": audit_total,
            "noise_24h": audit_noise,          # runner.* 周期事件，目标 0
            "task_level_24h": audit_task_level,
            "tasks_24h": audit_tasks,
            "per_task_avg": audit_per_task,    # 每任务生命周期留痕条数
            "per_task_alarm": audit_per_task > AUDIT_PER_TASK_ALARM,
        },
        # P2-8：成本/用量代理（不虚构金额，单位为 agent 执行小时）
        "cost": {
            "total_hours": round(hours, 2),
            "by_plan": cost_by_plan,
            "by_agent": cost_by_agent,
            "note": "系统无金额字段，耗时（agent 执行小时）作为成本代理",
        },
    }


def _build_morning_report(db: Session) -> dict:
    """P2-1 晨报：一页给出验收结果、风险清单与待决策项（近 24h）。"""
    now = datetime.now(timezone.utc)
    cutoff = now - timedelta(hours=24)
    tasks = db.query(Task).all()

    def _aware(dt):
        if dt is None:
            return None
        return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)

    recent = [t for t in tasks if _aware(t.finished_at) and _aware(t.finished_at) >= cutoff]
    accepted = [t for t in recent if t.state == TaskState.ACCEPTED.value]
    failed = [t for t in recent if t.state == TaskState.FAILED.value]
    pending = [t for t in tasks
               if t.state in (TaskState.REVIEW_HUMAN.value, TaskState.REVIEW.value)]
    high_risk = [t for t in pending
                 if isinstance(t.ai_review, dict) and t.ai_review.get("risk_level") == "high"]
    not_landed = [t for t in tasks
                  if t.state == TaskState.ACCEPTED.value
                  and (t.merge_state or "unknown") in _NOT_LANDED]
    warnings = [t for t in tasks if getattr(t, "warning", None)
                and t.state in (TaskState.ACCEPTED.value, TaskState.FAILED.value)]

    def _row(t):
        return {"id": t.id, "project": t.project, "agent_type": t.agent_type,
                "state": t.state, "kind": t.kind if hasattr(t, "kind") else "biz",
                "exit_class": ((getattr(t, "failure_attribution", None) or {}).get("exit_class")),
                "risk_level": ((t.ai_review or {}).get("risk_level")
                               if isinstance(t.ai_review, dict) else None),
                "warning": getattr(t, "warning", None)}

    return {
        "generated_at": now.isoformat(),
        "window_hours": 24,
        "验收": {"accepted": len(accepted), "failed": len(failed),
                 "accepted_ids": [t.id for t in accepted[:20]]},
        "风险": {"failed": [_row(t) for t in failed[:20]],
                 "high_risk": [_row(t) for t in high_risk[:20]],
                 "not_landed": [_row(t) for t in not_landed[:20]],
                 "warnings": [_row(t) for t in warnings[:20]]},
        "待决策": {"pending_review": len(pending),
                   "items": [_row(t) for t in pending[:20]]},
    }


@router.get("/api/dashboard/morning-report")
def morning_report(db: Session = Depends(get_db),
                   _user=Depends(current_user)) -> dict:
    return _build_morning_report(db)


@router.post("/api/dashboard/morning-report/push")
def push_morning_report(db: Session = Depends(get_db),
                        _user=Depends(require_supervisor)) -> dict:
    """把晨报按 notify.channel 推到群机器人/通用 webhook（无配置时 sent=false，不报错）。"""
    from ..common.notify import format_morning_report, notify_morning_report

    cfg = get_state().cfg
    report = _build_morning_report(db)
    return {
        "sent": notify_morning_report(cfg, report),
        "channel": getattr(getattr(cfg, "notify", None), "channel", "feishu"),
        "text": format_morning_report(report),
    }
