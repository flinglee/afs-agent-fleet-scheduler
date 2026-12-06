"""P2-7.3：GitLab MR merged webhook → 任务状态 + 基线回同步。"""

from __future__ import annotations

import json

from afs.common.enums import TaskState
from afs.common.models import AuditLog, Project, Task
from afs.integrations.baseline_sync import BaselineSync


def _task(session, tid="task-hook", merge_state="pr_open", phase="code"):
    t = Task(id=tid, project="p", agent_type="qoder", prompt="x",
             state=TaskState.ACCEPTED.value, merge_state=merge_state, phase=phase)
    session.add(t)
    session.commit()
    return t


def _payload(task_id="task-hook", state="merged", source=None):
    return {
        "object_kind": "merge_request",
        "object_attributes": {
            "state": state,
            "source_branch": source or f"afs/{task_id}",
            "url": "http://gitlab.example.com/team/my-app/-/merge_requests/9",
            "merge_commit_sha": "deadbeefcafe",
        },
    }


def test_webhook_requires_secret(client, monkeypatch):
    monkeypatch.delenv("AFS_GITLAB_WEBHOOK_SECRET", raising=False)
    r = client.post("/api/integration/gitlab/webhook", json={})
    assert r.status_code == 503


def test_webhook_rejects_bad_token(client, monkeypatch):
    monkeypatch.setenv("AFS_GITLAB_WEBHOOK_SECRET", "s3cr3t")
    r = client.post("/api/integration/gitlab/webhook",
                    headers={"X-Gitlab-Token": "wrong"}, json=_payload())
    assert r.status_code == 401


def test_webhook_merged_updates_task_and_schedules_sync(client, session, monkeypatch):
    monkeypatch.setenv("AFS_GITLAB_WEBHOOK_SECRET", "s3cr3t")
    _task(session)
    called = {}
    monkeypatch.setattr("afs.api.routes_integration._schedule_sync",
                        lambda tid, url, base: called.update(tid=tid, url=url, base=base))
    r = client.post("/api/integration/gitlab/webhook",
                    headers={"X-Gitlab-Token": "s3cr3t"}, json=_payload())
    assert r.status_code == 200 and r.json()["sync"] == "scheduled"

    session.expire_all()
    t = session.get(Task, "task-hook")
    assert t.merge_state == "merged" and "deadbeefcafe" in t.merge_detail
    assert called["tid"] == "task-hook"
    actions = [a.action for a in session.query(AuditLog).all()]
    assert "review.pr_merged" in actions


def test_webhook_duplicate_and_non_afs_ignored(client, session, monkeypatch):
    monkeypatch.setenv("AFS_GITLAB_WEBHOOK_SECRET", "s3cr3t")
    _task(session, merge_state="merged")
    r = client.post("/api/integration/gitlab/webhook",
                    headers={"X-Gitlab-Token": "s3cr3t"}, json=_payload())
    assert r.json().get("duplicate") is True
    _task(session, tid="task-other", merge_state="pr_open")
    r2 = client.post("/api/integration/gitlab/webhook",
                     headers={"X-Gitlab-Token": "s3cr3t"},
                     json=_payload(source="feature/not-afs"))
    assert r2.json().get("ignored") == "not_afs_branch"


def test_bundle_endpoint_once(client):
    from afs.integrations import bundle_store

    token = bundle_store.put(b"bundle-bytes")
    r = client.get(f"/api/integration/gitlab/bundle/{token}")
    assert r.status_code == 200 and r.content == b"bundle-bytes"
    bundle_store.discard(token)
    assert client.get(f"/api/integration/gitlab/bundle/{token}").status_code == 404


def test_run_sync_success_and_failure(client, session, monkeypatch):
    _task(session, tid="task-sync-ok")
    monkeypatch.setattr("afs.api.routes_integration.BaselineSync.sync",
                        lambda self, db, task, **k: {"ok": True, "head": "abc123"})
    from afs.api.routes_integration import _run_sync

    _run_sync("task-sync-ok", "http://runner:8050", "http://cp:8041")
    session.expire_all()
    assert session.get(Task, "task-sync-ok").warning is None
    actions = [a.action for a in session.query(AuditLog).all()]
    assert "project.baseline_synced" in actions

    _task(session, tid="task-sync-bad")
    monkeypatch.setattr("afs.api.routes_integration.BaselineSync.sync",
                        lambda self, db, task, **k: {"ok": False, "reason": "merge_failed",
                                                     "detail": "conflict"})
    _run_sync("task-sync-bad", "http://runner:8050", "http://cp:8041")
    session.expire_all()
    warn = session.get(Task, "task-sync-bad").warning
    assert warn and "基线未回同步" in warn
    actions = [a.action for a in session.query(AuditLog).all()]
    assert "project.baseline_sync_failed" in actions


def test_baseline_sync_without_agent_url(cfg, session):
    session.add(Project(name="p", root_path="/x", git_url="git@h:g/r.git", branch="main"))
    session.commit()
    task = _task(session, tid="task-no-agent")
    out = BaselineSync(cfg).sync(session, task, agent_url=None, base_url="http://cp")
    assert out == {"ok": False, "reason": "no_agent_url"}
