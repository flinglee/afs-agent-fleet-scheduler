"""P0-2：失败归因（exit_class 判定 + failed 任务 note 不再为空）。"""

from __future__ import annotations

from afs.common.enums import TaskState
from afs.common.failure import (AUTH, CLI_CRASH, KILLED, TIMEOUT, build_attribution,
                                classify_failure, summarize)
from afs.scheduler.result_collector import ResultCollector
from afs.scheduler.task_queue import TaskQueue


def test_classify_failure_classes():
    assert classify_failure(0, "") == ""
    assert classify_failure(-9, "") == TIMEOUT
    assert classify_failure(1, "[process_monitor] TIMEOUT after 60s") == TIMEOUT
    assert classify_failure(137, "") == KILLED
    assert classify_failure(127, "") == AUTH
    assert classify_failure(1, "Authentication required. Please use /login") == AUTH
    assert classify_failure(1, "boom") == CLI_CRASH


def test_build_attribution_and_summary():
    attr = build_attribution(exit_code=1, stderr="x" * 5000, self_report="风险：未跑测试")
    assert attr["exit_class"] == CLI_CRASH
    assert len(attr["stderr_tail"]) == 4000
    assert attr["self_report"].startswith("风险")
    assert summarize(attr).startswith("[cli_crash]")


def test_failed_task_has_attribution_and_note(cfg, session):
    tq = TaskQueue(cfg)
    rc = ResultCollector(cfg)
    t = tq.submit(db=session, project="p", agent_type="qoder", prompt="实现登录页")
    c = tq.claim(session, runner_id="r1")
    rc.collect(session, task_id=t.id, attempt=c["attempt"], lease_token=c["lease_token"],
               runner_id="r1", diff_path=None, report_path=None, log_path="l",
               exit_code=1, stderr_tail="Traceback: boom")
    session.refresh(t)
    assert t.state == TaskState.FAILED.value
    assert t.failure_attribution["exit_class"] == CLI_CRASH
    assert t.failure_attribution["stderr_tail"] == "Traceback: boom"
    assert t.note and "cli_crash" in t.note
    assert t.merge_state == "not_required"


def test_runner_reported_attribution_is_kept(cfg, session):
    tq = TaskQueue(cfg)
    rc = ResultCollector(cfg)
    t = tq.submit(db=session, project="p", agent_type="qoder", prompt="实现登录页")
    c = tq.claim(session, runner_id="r1")
    rc.collect(session, task_id=t.id, attempt=c["attempt"], lease_token=c["lease_token"],
               runner_id="r1", diff_path=None, report_path=None, log_path="l", exit_code=127,
               stdout_tail="out", stderr_tail="not logged in",
               elapsed_seconds=1.5,
               failure_attribution={"exit_class": AUTH, "exit_code": 127,
                                    "stderr_tail": "not logged in", "self_report": ""})
    session.refresh(t)
    assert t.failure_attribution["exit_class"] == AUTH
    from afs.common.models import TaskResult
    row = session.query(TaskResult).filter_by(task_id=t.id).one()
    assert row.stdout_tail == "out"
    assert row.stderr_tail == "not logged in"
    assert row.elapsed_seconds == 1.5
