"""P0-5：注册审计降噪（token 续期不写审计，只记首次/变化/登录丢失）。"""

from __future__ import annotations

from afs.common.models import AuditLog


def _register(client, cfg, *, agent_status=None, runner_id="runner-1", hostname="PC-A"):
    return client.post("/api/runner/register", json={
        "runner_id": runner_id, "hostname": hostname, "slots": ["slot-01"],
        "agent_types": ["qoder"], "agent_status": agent_status or [],
        "os": "nt", "ip": None, "pubkey": None,
        "bootstrap_token": cfg.runner.token_signing_key,
    })


def _count(session, action: str) -> int:
    return session.query(AuditLog).filter(AuditLog.action == action).count()


def test_repeated_register_writes_one_audit(client, cfg, session):
    assert _register(client, cfg).status_code == 200
    assert _register(client, cfg).status_code == 200
    assert _register(client, cfg).status_code == 200
    assert _count(session, "runner.registered") == 1


def test_auth_lost_is_audited_once(client, cfg, session):
    ok = [{"agent_type": "qoder", "logged_in": True, "reason": "probe_ok"}]
    lost = [{"agent_type": "qoder", "logged_in": False, "reason": "not_logged_in"}]
    _register(client, cfg, agent_status=ok)
    _register(client, cfg, agent_status=lost)
    _register(client, cfg, agent_status=lost)  # 同一状态重复上报不再写
    assert _count(session, "runner.auth_lost") == 1
    assert _count(session, "runner.registered") == 1


def test_empty_ip_in_db_does_not_retrigger_audit(client, cfg, session):
    """PG 里 runners.ip 可能是空串而 Runner 上报 None：不能因此每次续期都写审计。"""
    from afs.common.models import Runner

    _register(client, cfg)
    runner = session.get(Runner, "runner-1")
    runner.ip = ""
    session.commit()
    _register(client, cfg)
    _register(client, cfg)
    assert _count(session, "runner.registered") == 1


def test_status_endpoint_updates_last_seen_without_audit(client, cfg, session):
    r = _register(client, cfg)
    token = r.json()["token"]
    before = _count(session, "runner.registered")
    resp = client.post("/api/runner/status",
                       json={"agent_status": [{"agent_type": "qoder", "logged_in": True}]},
                       headers={"Authorization": f"Bearer {token}"})
    assert resp.status_code == 200
    assert resp.json()["last_seen"]
    assert _count(session, "runner.registered") == before
