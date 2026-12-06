"""AI 初审（v1.1 FR-14.3）：调网关评审 diff/报告/验收标准，通过→review_human，驳回→queued。

驳回只增 ai_review_count（原子），绝不碰 attempt（fencing 专用）。

P0-6（改进方案 v2.1）：
- 驳回时把修改建议写进 ai_review.suggestions、task.note，并追加到 task.prompt，
  重排后 agent 能看到上一轮意见（reject 带建议回队，不空转）；
- requeue 上限读 cfg.review.max_requeue（默认 3），超限转人工；
- AI pass 且 review.auto_accept_on_ai_pass 开启时，对低风险（doc/test）且有验收标准的
  任务直接采纳；网关降级（stub/fallback）绝不直通。
"""

from __future__ import annotations

import json

import httpx
from sqlalchemy.orm import Session

from ..common.config import AFSConfig
from ..common.enums import TaskState
from ..scheduler.audit import audit
from ..scheduler.event_broker import FleetEvent, broker
from ..scheduler.state_machine import transition_task

MAX_AI_REJECT = 3  # 未配置 review.max_requeue 时的兜底
_FEEDBACK_MARKER = "\n\n【上一轮 AI 初审意见（必须针对性修改）】\n"
_FEEDBACK_MAX = 2000
# 网关降级产生的 verdict 不得触发自动采纳
_DEGRADED_MODELS = ("stub", "fallback")


def _append_feedback(prompt: str, comments: str) -> str:
    """把上一轮 AI 意见追加到 prompt（同名块只保留最新一份，避免多轮累积膨胀）。"""
    base = (prompt or "").split(_FEEDBACK_MARKER)[0].rstrip()
    block = (_FEEDBACK_MARKER + (comments or "").strip())[:_FEEDBACK_MAX]
    return base + block


class AIReviewer:
    def __init__(self, cfg: AFSConfig) -> None:
        self.cfg = cfg

    @property
    def _review_cfg(self):
        from ..common.config import ReviewConfig

        return getattr(self.cfg, "review", None) or ReviewConfig()

    def run(self, db, task, *, actor: str | None = None) -> dict:
        verdict, score, comments, model, meta = self._review(task)
        review = {
            "verdict": verdict, "score": score, "comments": comments,
            "model": model, "override_by": None, "override_at": None,
            # P1-6：结构化 verdict 的风险分级与理由
            "risk_level": meta.get("risk_level") or "medium",
            "reasons": list(meta.get("reasons") or []),
        }
        if verdict == "pass":
            # P1-6：高风险强制人审（即使开了直通也不放行）；低风险按抽样比例决定是否仍送人工
            risk = review["risk_level"]
            if self._should_hold_for_human(risk):
                review["held_for_human"] = "high_risk" if risk == "high" else "sampled"
            transition_task(db, task.id, TaskState.REVIEW_HUMAN,
                            from_set={TaskState.REVIEW_AI.value})
            task.ai_review = review
            db.commit()
            audit(db, "ai_review.passed", actor=actor, task_id=task.id,
                  plan_id=task.plan_id,
                  detail=f"score={score} risk={risk} model={model}")
            # P2-1：高风险待人工异常上浮（无 webhook 配置时 no-op）
            if review.get("held_for_human") == "high_risk":
                try:
                    from ..common.notify import notify_high_risk

                    notify_high_risk(self.cfg, task)
                except Exception:
                    pass
            if "held_for_human" not in review:
                self._maybe_auto_accept(db, task, model=model, actor=actor, risk=risk)
        else:
            count = (task.ai_review_count or 0) + 1
            # 用原子 UPDATE 累加，避免并发丢失更新
            from sqlalchemy import text
            db.execute(text("UPDATE tasks SET ai_review_count=ai_review_count+1 WHERE id=:id"),
                       {"id": task.id})
            review["suggestions"] = comments
            task.ai_review = review
            db.commit()
            if count >= self._review_cfg.max_requeue:
                # 注意：必须换新 dict，JSON 列不会跟踪原地修改（同对象重赋值不触发 UPDATE）
                review = {**review, "escalated": True}
                task.ai_review = review
                db.commit()
                audit(db, "ai_review.escalated", actor=actor, task_id=task.id,
                      plan_id=task.plan_id, detail=f"rejected {count} times")
                # 超限转人工：仍进 review_human，标需人工介入
                transition_task(db, task.id, TaskState.REVIEW_HUMAN,
                                from_set={TaskState.REVIEW_AI.value})
            else:
                # 建议随任务回队：写 note + 追加到 prompt，下一轮 agent 能看到
                task.note = f"[ai_reject#{count}] {(comments or '')[:300]}"
                task.prompt = _append_feedback(task.prompt, comments)
                db.commit()
                audit(db, "ai_review.rejected", actor=actor, task_id=task.id,
                      plan_id=task.plan_id, detail=f"count={count} {comments[:120]}")
                transition_task(db, task.id, TaskState.QUEUED,
                                from_set={TaskState.REVIEW_AI.value})
        broker.publish(FleetEvent(
            type="review.updated", ts="", task_id=task.id,
            payload={"verdict": verdict, "state": task.state},
        ))
        return review

    def _should_hold_for_human(self, risk: str) -> bool:
        """P1-6：高风险强制人审；低风险按 low_risk_sample_ratio 抽样送人工。"""
        rc = self._review_cfg
        if risk == "high" and getattr(rc, "high_risk_force_human", True):
            return True
        ratio = float(getattr(rc, "low_risk_sample_ratio", 0.0) or 0.0)
        if risk in ("low", "medium") and ratio > 0:
            import random

            return random.random() < ratio
        return False

    def _maybe_auto_accept(self, db, task, *, model: str, actor: str | None,
                           risk: str = "medium") -> None:
        """P0-6：AI pass 直通采纳（仅低风险 capability + 有验收标准 + 非降级判定）。"""
        rc = self._review_cfg
        if not rc.auto_accept_on_ai_pass:
            return
        if model in _DEGRADED_MODELS:
            return  # 网关不可用时的降级 pass 不算 AI 结论，绝不自动放行
        if (task.capability or "") not in (rc.auto_accept_capabilities or []):
            return
        if not (task.acceptance or "").strip():
            return  # 无验收标准的任务无法判断风险，留人工
        from ..scheduler.review import Review

        try:
            Review(self.cfg).accept(db, task.id, actor=actor or "auto-reviewer")
            audit(db, "ai_review.auto_accepted", actor=actor or "auto-reviewer",
                  task_id=task.id, plan_id=task.plan_id, detail=f"model={model}")
        except Exception as exc:  # noqa: BLE001 — 直通失败不影响 AI 初审结果
            audit(db, "ai_review.auto_accept_failed", actor=actor or "auto-reviewer",
                  task_id=task.id, plan_id=task.plan_id,
                  detail=f"{type(exc).__name__}: {str(exc)[:200]}")

    def _review(self, task) -> tuple[str, float, str, str, dict]:
        gw = self.cfg.llm_gateway
        if not gw.enabled:
            # 降级：无网关时默认通过（人工终审仍守住），功能不阻断
            return "pass", 0.0, "llm-gateway 未启用，跳过 AI 初审", "stub", {}
        try:
            headers = {"Content-Type": "application/json"}
            if gw.token:
                headers["Authorization"] = f"Bearer {gw.token}"
            resp = httpx.post(
                f"{gw.base_url.rstrip('/')}/v1/chat/completions",
                headers=headers,
                json={
                    "model": gw.review_model,
                    "messages": [
                        {"role": "system", "content":
                         "你是评审专家，判断任务产物是否满足验收标准。只输出 JSON："
                         "{\"verdict\":\"pass|reject\",\"score\":0-100,"
                         "\"risk_level\":\"low|medium|high\",\"reasons\":[\"...\"],"
                         "\"comments\":\"...\"}。"
                         "risk_level 按改动影响面判断：纯文档/测试为 low，"
                         "新增独立模块为 medium，改公共模型/路由/鉴权/迁移为 high。"},
                        {"role": "user", "content":
                         f"验收标准：{task.acceptance or '无'}\n退出码：{task.exit_code}\n"
                         f"报告：{(getattr(task, 'report_content', None) or '')[:12000]}"},
                    ],
                    "temperature": 0.1,
                },
                timeout=gw.timeout_seconds,
            )
            resp.raise_for_status()
            content = resp.json()["choices"][0]["message"]["content"].strip()
            if content.startswith("```"):
                content = content.split("\n", 1)[-1].rsplit("```", 1)[0].strip()
            data = json.loads(content)
            risk = str(data.get("risk_level", "medium")).lower()
            if risk not in ("low", "medium", "high"):
                risk = "medium"
            reasons = data.get("reasons")
            if isinstance(reasons, str):
                reasons = [reasons]
            return (
                "pass" if str(data.get("verdict", "")).lower() in ("pass", "ok", "通过") else "reject",
                float(data.get("score", 0)), str(data.get("comments", "")), gw.review_model,
                {"risk_level": risk, "reasons": reasons or []},
            )
        except Exception as exc:
            # 网关故障降级为通过（人工终审兜底），不阻断
            return "pass", 0.0, f"AI 初审不可用：{exc}", "fallback", {"risk_level": "high"}
