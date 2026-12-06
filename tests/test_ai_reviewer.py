"""P0-6：AI 驳回带建议回队、重排上限转人工、AI pass 直通（仅低风险且非降级）。"""

from __future__ import annotations

from afs.common.enums import TaskState
from afs.common.models import Task
from afs.planner.ai_reviewer import AIReviewer, _append_feedback
from afs.scheduler.result_collector import ResultCollector
from afs.scheduler.task_queue import TaskQueue


def _task_in_review_ai(cfg, session, *, capability=None, acceptance=None) -> Task:
    tq = TaskQueue(cfg)
    t = tq.submit(db=session, project="p", agent_type="qoder", prompt="实现登录页",
                  capability=capability, acceptance=acceptance)
    c = tq.claim(session, runner_id="r1")
    ResultCollector(cfg).collect(
        session, task_id=t.id, attempt=c["attempt"], lease_token=c["lease_token"],
        runner_id="r1", diff_path="d", report_path="r", log_path="l", exit_code=0)
    session.expire_all()
    return session.get(Task, t.id)


def _review(monkeypatch, reviewer, verdict, comments, model="gw-model", risk="low"):
    monkeypatch.setattr(reviewer, "_review",
                        lambda task: (verdict, 60, comments, model,
                                      {"risk_level": risk, "reasons": [comments] if comments else []}))


def test_reject_writes_suggestions_and_prompt_feedback(cfg, session, monkeypatch):
    task = _task_in_review_ai(cfg, session)
    reviewer = AIReviewer(cfg)
    _review(monkeypatch, reviewer, "reject", "缺少单元测试")
    review = reviewer.run(session, task, actor="auto-reviewer")

    fresh = session.get(Task, task.id)
    assert fresh.state == TaskState.QUEUED.value
    assert review["suggestions"] == "缺少单元测试"
    assert fresh.ai_review["suggestions"] == "缺少单元测试"
    assert "【上一轮 AI 初审意见" in fresh.prompt
    assert "缺少单元测试" in fresh.prompt
    assert fresh.note.startswith("[ai_reject#1]")
    assert fresh.ai_review_count == 1
    assert fresh.attempt == 1  # attempt 只由 claim 递增


def test_feedback_block_is_replaced_not_accumulated():
    once = _append_feedback("原始 prompt", "意见一")
    twice = _append_feedback(once, "意见二")
    assert "意见一" not in twice
    assert "意见二" in twice
    assert twice.startswith("原始 prompt")


def test_reject_escalates_to_human_after_max_requeue(cfg, session, monkeypatch):
    task = _task_in_review_ai(cfg, session)
    task.ai_review_count = 2  # 已驳回两次，本次为第三次
    session.commit()
    reviewer = AIReviewer(cfg)
    _review(monkeypatch, reviewer, "reject", "仍不满足验收")
    reviewer.run(session, task, actor="auto-reviewer")

    fresh = session.get(Task, task.id)
    assert fresh.state == TaskState.REVIEW_HUMAN.value
    assert fresh.ai_review["escalated"] is True


def test_auto_accept_for_low_risk_task(cfg, session, monkeypatch):
    cfg.review.auto_accept_on_ai_pass = True
    task = _task_in_review_ai(cfg, session, capability="doc", acceptance="- [x] 文档写完")
    reviewer = AIReviewer(cfg)
    _review(monkeypatch, reviewer, "pass", "符合验收")
    reviewer.run(session, task, actor="auto-reviewer")

    fresh = session.get(Task, task.id)
    assert fresh.state == TaskState.ACCEPTED.value


def test_no_auto_accept_when_gateway_degraded(cfg, session, monkeypatch):
    cfg.review.auto_accept_on_ai_pass = True
    task = _task_in_review_ai(cfg, session, capability="doc", acceptance="- [x] 文档写完")
    reviewer = AIReviewer(cfg)
    _review(monkeypatch, reviewer, "pass", "网关不可用", model="fallback")
    reviewer.run(session, task, actor="auto-reviewer")

    fresh = session.get(Task, task.id)
    assert fresh.state == TaskState.REVIEW_HUMAN.value


def test_no_auto_accept_without_acceptance(cfg, session, monkeypatch):
    cfg.review.auto_accept_on_ai_pass = True
    task = _task_in_review_ai(cfg, session, capability="doc", acceptance=None)
    reviewer = AIReviewer(cfg)
    _review(monkeypatch, reviewer, "pass", "符合验收")
    reviewer.run(session, task, actor="auto-reviewer")

    fresh = session.get(Task, task.id)
    assert fresh.state == TaskState.REVIEW_HUMAN.value


def test_no_auto_accept_for_high_risk_capability(cfg, session, monkeypatch):
    cfg.review.auto_accept_on_ai_pass = True
    task = _task_in_review_ai(cfg, session, capability="code", acceptance="- [x] 接口可用")
    reviewer = AIReviewer(cfg)
    _review(monkeypatch, reviewer, "pass", "符合验收")
    reviewer.run(session, task, actor="auto-reviewer")

    fresh = session.get(Task, task.id)
    assert fresh.state == TaskState.REVIEW_HUMAN.value


def test_high_risk_never_auto_accepted(cfg, session, monkeypatch):
    """P1-6：即使 capability 属于低风险白名单，AI 判 high 风险也必须强制人审。"""
    cfg.review.auto_accept_on_ai_pass = True
    task = _task_in_review_ai(cfg, session, capability="doc", acceptance="- [x] 文档写完")
    reviewer = AIReviewer(cfg)
    _review(monkeypatch, reviewer, "pass", "改了鉴权", risk="high")
    reviewer.run(session, task, actor="auto-reviewer")

    fresh = session.get(Task, task.id)
    assert fresh.state == TaskState.REVIEW_HUMAN.value
    assert fresh.ai_review["risk_level"] == "high"
    assert fresh.ai_review.get("held_for_human") == "high_risk"


def test_low_risk_sample_sends_to_human(cfg, session, monkeypatch):
    """P1-6：低风险抽样比例 1.0 时，所有低风险都留人工。"""
    cfg.review.auto_accept_on_ai_pass = True
    cfg.review.low_risk_sample_ratio = 1.0
    task = _task_in_review_ai(cfg, session, capability="doc", acceptance="- [x] 文档写完")
    reviewer = AIReviewer(cfg)
    _review(monkeypatch, reviewer, "pass", "很好", risk="low")
    reviewer.run(session, task, actor="auto-reviewer")

    fresh = session.get(Task, task.id)
    assert fresh.state == TaskState.REVIEW_HUMAN.value
    assert fresh.ai_review.get("held_for_human") == "sampled"


def test_structured_verdict_has_reasons_and_risk(cfg, session, monkeypatch):
    cfg.review.auto_accept_on_ai_pass = False
    task = _task_in_review_ai(cfg, session)
    reviewer = AIReviewer(cfg)
    _review(monkeypatch, reviewer, "pass", "实现完整", risk="medium")
    reviewer.run(session, task, actor="auto-reviewer")

    fresh = session.get(Task, task.id)
    assert fresh.ai_review["risk_level"] == "medium"
    assert fresh.ai_review["reasons"] == ["实现完整"]
