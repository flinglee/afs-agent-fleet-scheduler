"""claim / lease / fencing / 幂等（B-2 修复，详设 §5.3）。"""

from __future__ import annotations

from afs.common.enums import TaskState
from afs.common.errors import StaleLeaseError
from afs.scheduler.task_queue import TaskQueue


def test_claim_returns_lease_and_increments_attempt(cfg, session):
    tq = TaskQueue(cfg)
    t = tq.submit(db=session, project="p", agent_type="qoder", prompt="x")
    assert t.state == TaskState.QUEUED.value

    claimed = tq.claim(session, runner_id="r1")
    assert claimed is not None
    assert claimed["attempt"] == 1
    assert claimed["lease_token"]
    assert claimed["state"] == "running"

    # 再次 claim 无任务（同 runner，已 running）
    assert tq.claim(session, runner_id="r1") is None


def test_heartbeat_fencing_rejects_stale_attempt(cfg, session):
    tq = TaskQueue(cfg)
    t = tq.submit(db=session, project="p", agent_type="qoder", prompt="x")
    c = tq.claim(session, runner_id="r1")

    # 错误 attempt 被拒
    try:
        tq.heartbeat(session, task_id=t.id, runner_id="r1", attempt=c["attempt"] + 1,
                     lease_token=c["lease_token"])
        assert False, "expected StaleLeaseError"
    except StaleLeaseError:
        pass

    # 正确续期成功
    ok = tq.heartbeat(session, task_id=t.id, runner_id="r1",
                      attempt=c["attempt"], lease_token=c["lease_token"])
    assert ok["task_id"] == t.id


def test_result_idempotent_and_stale_rejected(cfg, session):
    from afs.scheduler.result_collector import ResultCollector

    tq = TaskQueue(cfg)
    rc = ResultCollector()
    t = tq.submit(db=session, project="p", agent_type="qoder", prompt="x")
    c = tq.claim(session, runner_id="r1")

    # 旧 attempt 结果被拒
    try:
        rc.collect(session, task_id=t.id, attempt=c["attempt"] + 1,
                   lease_token=c["lease_token"], runner_id="r1",
                   diff_path="d", report_path="r", log_path="l", exit_code=0)
        assert False
    except StaleLeaseError:
        pass

    # 正确结果（业务任务一律进 AI 初审，P0-6 前置①）
    rc.collect(session, task_id=t.id, attempt=c["attempt"],
               lease_token=c["lease_token"], runner_id="r1",
               diff_path="d", report_path="r", log_path="l", exit_code=0)
    session.refresh(t)
    assert t.state == TaskState.REVIEW_AI.value

    # 重复回传幂等（首次成功后 lease_token 已清空，仍能幂等返回）
    again = rc.collect(session, task_id=t.id, attempt=c["attempt"],
                       lease_token="anything", runner_id="r1",
                       diff_path="d2", report_path="r2", log_path="l2", exit_code=1)
    assert again.state == TaskState.REVIEW_AI.value
    from afs.common.models import TaskResult
    assert session.query(TaskResult).filter_by(task_id=t.id).count() == 1


def test_release_requeues_immediately_and_fencing(cfg, session):
    """lock_conflict 场景：Runner 主动 release 立即回 queued，错误 token 不得 release。"""
    tq = TaskQueue(cfg)
    t = tq.submit(db=session, project="p", agent_type="qoder", prompt="x")
    c = tq.claim(session, runner_id="r1")

    # 错误 lease_token / runner 不得 release
    try:
        tq.release(session, task_id=t.id, runner_id="r2", attempt=c["attempt"],
                   lease_token=c["lease_token"])
        assert False, "expected StaleLeaseError"
    except StaleLeaseError:
        pass
    session.refresh(t)
    assert t.state == TaskState.RUNNING.value

    # 正确 release → 立即 queued，lease 清空，可被再次 claim（attempt 递增）
    released = tq.release(session, task_id=t.id, runner_id="r1", attempt=c["attempt"],
                          lease_token=c["lease_token"], reason="lock_conflict")
    assert released.state == TaskState.QUEUED.value
    assert released.lease_token is None
    assert released.claimed_by is None
    again = tq.claim(session, runner_id="r2")
    assert again is not None and again["id"] == t.id and again["attempt"] == 2


def test_sweep_requeues_expired_lease(cfg, session):
    from datetime import datetime, timedelta, timezone

    tq = TaskQueue(cfg)
    t = tq.submit(db=session, project="p", agent_type="qoder", prompt="x")
    c = tq.claim(session, runner_id="r1")
    task = session.get(type(t), t.id)
    task.lease_expires_at = datetime.now(timezone.utc) - timedelta(minutes=1)
    session.commit()

    ids = tq.sweep_expired(session)
    assert t.id in ids
    session.refresh(task)
    assert task.state == TaskState.QUEUED.value
