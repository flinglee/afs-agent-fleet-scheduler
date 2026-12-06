"""P0-1：工位列表回填 runner_online / runner_last_seen / agent_status。"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

from afs.common.models import Runner
from afs.scheduler.slot_manager import SlotManager


def _runner(session, hostname: str, *, ago_seconds: int, agent_status=None) -> Runner:
    r = Runner(runner_id=f"runner-{hostname}-{ago_seconds}", hostname=hostname,
               last_seen=datetime.now(timezone.utc) - timedelta(seconds=ago_seconds),
               agent_status=agent_status or [])
    session.add(r)
    session.commit()
    return r


def test_online_and_offline_slots(cfg, session):
    _runner(session, "PC-A", ago_seconds=5,
            agent_status=[{"agent_type": "qoder", "logged_in": True}])
    _runner(session, "PC-B", ago_seconds=600)
    rows = {r["slot_id"]: r for r in SlotManager(cfg).list_slots(session)}
    assert rows["slot-01"]["runner_online"] is True
    assert rows["slot-01"]["agent_status"] == [{"agent_type": "qoder", "logged_in": True}]
    assert rows["slot-01"]["runner_last_seen"]
    assert rows["slot-02"]["runner_online"] is False


def test_latest_last_seen_wins_for_same_host(cfg, session):
    _runner(session, "PC-A", ago_seconds=600,
            agent_status=[{"agent_type": "qoder", "logged_in": False}])
    _runner(session, "PC-A", ago_seconds=1,
            agent_status=[{"agent_type": "qoder", "logged_in": True}])
    row = SlotManager(cfg).list_slots(session)[0]
    assert row["runner_online"] is True
    assert row["agent_status"][0]["logged_in"] is True


def test_no_runner_row_means_offline(cfg, session):
    rows = SlotManager(cfg).list_slots(session)
    assert all(r["runner_online"] is False for r in rows)
    assert all(r["runner_last_seen"] is None for r in rows)


def test_sse_snapshot_carries_online_state(client, cfg, session):
    """SSE 首帧快照必须带 db，否则前端会把在线工位显示成离线。"""
    from afs.api.routes_stream import get_slots_snapshot

    _runner(session, "PC-A", ago_seconds=2,
            agent_status=[{"agent_type": "qoder", "logged_in": True}])
    rows = {r["slot_id"]: r for r in get_slots_snapshot()}
    assert rows["slot-01"]["runner_online"] is True
    assert rows["slot-01"]["runner_last_seen"]
    assert rows["slot-01"]["agent_status"] == [{"agent_type": "qoder", "logged_in": True}]
