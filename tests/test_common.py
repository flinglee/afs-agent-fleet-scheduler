"""公共：路径隔离/双视图映射/git 归一化/stderr 脱敏/配置断言/状态机。"""

from __future__ import annotations

import pytest

from afs.common.config import AFSConfig, MemorixConfig
from afs.common.errors import InvalidTransition, PathViolation
from afs.common.paths import ensure_within, normalize_git_remote, to_control, to_exec
from afs.runner.process_monitor import sanitize_stderr
from afs.scheduler.slot_manager import TRANSITIONS, SlotManager
from afs.common.enums import SlotState


def test_ensure_within():
    assert ensure_within("/nas/proj", "/nas/proj/sub/file").as_posix().endswith("sub/file")
    with pytest.raises(PathViolation):
        ensure_within("/nas/proj", "/nas/other/file")


def test_dual_view_mapping(cfg):
    p = to_exec("/mnt/nas/agent-projects/demo/wt", cfg)
    assert p.startswith("Z:")
    back = to_control(p, cfg)
    assert "agent-projects/demo/wt" in back.replace("\\", "/")


def test_git_remote_normalize():
    a = normalize_git_remote("http://git.example.com/team/demo.git")
    b = normalize_git_remote("git@git.example.com:team/demo.git")
    assert a == b == "git.example.com/team/demo"


def test_stderr_sanitization():
    s = "token=abc123 password: secret99 Authorization: Bearer abc.def.ghi"
    out = sanitize_stderr(s)
    assert "abc123" not in out and "secret99" not in out and "abc.def.ghi" not in out
    assert "***" in out


def test_config_ttl_assertion():
    c = AFSConfig(memorix=MemorixConfig(enabled=True, lock_ttl_minutes=60), lock_timeout_minutes=30)
    with pytest.raises(ValueError):
        c.validate()


def test_slot_state_machine(cfg, session):
    sm = SlotManager(cfg)
    assert sm._states["slot-01"] == SlotState.IDLE
    with pytest.raises(InvalidTransition):
        sm.transition(session, "slot-01", SlotState.REVIEW)
    sm.transition(session, "slot-01", SlotState.RUNNING)
    assert sm._states["slot-01"] == SlotState.RUNNING
    assert SlotState.REVIEW in TRANSITIONS[SlotState.RUNNING]


def test_dashboard_overview(cfg, client):
    """老板视图：完成率/分布/卡点只读汇总，worker 也能看（全局信息）。"""
    from afs.common.auth import hash_password
    from afs.common.models import Task, User
    from afs.database import get_db
    from datetime import datetime, timedelta, timezone

    db = next(get_db())
    now = datetime.now(timezone.utc)
    db.add(Task(id="t-a", project="p", agent_type="qoder", prompt="x",
                state="accepted", created_at=now - timedelta(hours=2),
                finished_at=now - timedelta(hours=1)))
    db.add(Task(id="t-b", project="p", agent_type="doubao_api", prompt="y",
                state="queued", created_at=now))
    db.add(Task(id="t-c", project="p", agent_type="qoder", prompt="z",
                state="running", created_at=now,
                lease_expires_at=now - timedelta(minutes=1)))
    db.add(User(user="boss", role="supervisor", password_hash=hash_password("pwd")))
    db.commit()

    token = client.post("/api/auth/login", json={"user": "boss", "password": "pwd"}).json()["token"]
    r = client.get("/api/dashboard/overview", headers={"Authorization": f"Bearer {token}"})
    assert r.status_code == 200
    d = r.json()
    assert d["total"] == 3
    assert d["accepted"] == 1
    assert d["completion_pct"] == 33.3
    assert d["by_agent"]["qoder"] == 2
    assert d["blockers"]["stalled"] == 1
    assert len(d["trend"]) == 7


def test_role_views_read_only_and_data_scope(cfg, client):
    """角色镜头：pm 可看评审列表但不可采纳；worker 只看自己任务。"""
    from afs.common.auth import hash_password, can_view_all, role_view
    from afs.common.models import Task, User
    from afs.database import get_db

    assert role_view("pm")["label"] == "产品经理"
    assert can_view_all("pm") is True
    assert can_view_all("worker") is False

    db = next(get_db())
    db.add(Task(id="t-owned", project="p", agent_type="qoder", prompt="x",
                state="review", claimed_by="worker1"))
    db.add(Task(id="t-other", project="p", agent_type="qoder", prompt="y",
                state="review", claimed_by="someone"))
    db.add(User(user="pm1", role="pm", password_hash=hash_password("pwd")))
    db.commit()

    def tok(u):
        return client.post("/api/auth/login", json={"user": u, "password": "pwd"}).json()["token"]

    pm = tok("pm1")
    r = client.get("/api/task/list", headers={"Authorization": f"Bearer {pm}"})
    assert r.status_code == 200 and len(r.json()) == 2  # 镜头看全部

    # 写操作仍被拒（require_supervisor）
    r = client.post("/api/review/accept", json={"task_id": "t-owned", "note": "ok"},
                    headers={"Authorization": f"Bearer {pm}"})
    assert r.status_code == 403

    w = tok("worker1")
    r = client.get("/api/task/list", headers={"Authorization": f"Bearer {w}"})
    assert r.status_code == 200 and [t["id"] for t in r.json()] == ["t-owned"]


def test_plain_summary(cfg, client):
    """人话摘要：五章节报告压成要点，无报告时降级。"""
    from afs.common.auth import hash_password
    from afs.common.models import Task, TaskResult, User
    from afs.database import get_db

    db = next(get_db())
    db.add(Task(id="t-sum", project="p", agent_type="qoder", prompt="x", state="accepted"))
    db.add(TaskResult(task_id="t-sum", attempt=1, report_content=(
        "## implemented\n加了登录接口\n## pending\n无\n## tests\npytest 全过\n"
        "## risks\n需要配 token\n## review_focus\n看鉴权分支"), exit_code=0))
    db.add(User(user="boss", role="boss", password_hash=hash_password("pwd")))
    db.commit()
    token = client.post("/api/auth/login", json={"user": "boss", "password": "pwd"}).json()["token"]
    h = {"Authorization": f"Bearer {token}"}
    r = client.get("/api/review/plain-summary/t-sum", headers=h)
    assert r.status_code == 200
    d = r.json()
    assert d["plain"] is True and "做了什么" in d["summary"] and "评审重点" in d["summary"]
    r2 = client.get("/api/review/plain-summary/missing", headers=h)
    assert r2.status_code == 200 and r2.json()["found"] is False


def test_preview_serves_file_and_rejects_traversal(cfg, tmp_path):
    """效果预览：本机 8050 只读托管归档文件，拒绝路径穿越。"""
    import os
    from fastapi.testclient import TestClient
    from afs.runner.local_service import create_app

    base = tmp_path / "deliverables" / "task-1"
    base.mkdir(parents=True)
    (base / "index.html").write_text("<h1>PREVIEW OK</h1>", encoding="utf-8")
    os.environ["AFS_DELIVERABLES_ROOT"] = str(tmp_path / "deliverables")
    try:
        c = TestClient(create_app())
        r = c.get("/deliverables/task-1/preview", params={"entry": "index.html"})
        assert r.status_code == 200 and "PREVIEW OK" in r.text
        r2 = c.get("/deliverables/task-1/preview", params={"entry": "../secret.txt"})
        assert r2.status_code == 400
    finally:
        os.environ.pop("AFS_DELIVERABLES_ROOT", None)


def test_command_allowlist_gate(cfg, tmp_path):
    """测试命令白名单：放行 pytest，拒绝任意命令与 cwd 越界。"""
    import os
    from fastapi.testclient import TestClient
    from afs.runner.local_service import create_app

    root = tmp_path / "projects" / "demo"
    root.mkdir(parents=True)
    os.environ["AFS_PROJECT_ROOT_OVERRIDE"] = str(tmp_path / "projects")
    try:
        c = TestClient(create_app(cfg))
        allow = c.get("/commands/allowlist").json()
        assert allow["enabled"] is True and "python -m pytest" in allow["allow"]
        ok = c.post("/commands/run", json={"cmd": ["python", "-m", "pytest"],
                                           "cwd": str(root)}).json()
        assert ok["allowed"] is True
        bad = c.post("/commands/run", json={"cmd": ["rm", "-rf", "/"],
                                             "cwd": str(root)}).json()
        assert bad["allowed"] is False and bad["reason"] == "command_not_allowed"
        outside = c.post("/commands/run", json={"cmd": ["pytest"], "cwd": str(tmp_path)}).json()
        assert outside["allowed"] is False and outside["reason"] == "cwd_outside_roots"
    finally:
        os.environ.pop("AFS_PROJECT_ROOT_OVERRIDE", None)


def test_merge_apply_dry_run_and_apply(cfg, tmp_path):
    """合并回主 repo：dry run 不改文件，apply 真正应用归档 diff。"""
    import os
    import subprocess
    from fastapi.testclient import TestClient
    from afs.runner.local_service import create_app

    repo = tmp_path / "repo"
    repo.mkdir()
    subprocess.run(["git", "init", "-q"], cwd=repo, check=True)
    subprocess.run(["git", "config", "user.email", "t@t"], cwd=repo, check=True)
    subprocess.run(["git", "config", "user.name", "t"], cwd=repo, check=True)
    (repo / "base.txt").write_text("v1\n", encoding="utf-8")
    subprocess.run(["git", "add", "."], cwd=repo, check=True)
    subprocess.run(["git", "commit", "-qm", "base"], cwd=repo, check=True)

    archive = tmp_path / "arch" / "task-9"
    archive.mkdir(parents=True)
    diff = ("diff --git a/base.txt b/base.txt\n"
            "--- a/base.txt\n+++ b/base.txt\n@@ -1 +1 @@\n-v1\n+v2\n")
    (archive / "task-9.diff").write_text(diff, encoding="utf-8")
    os.environ["AFS_PROJECT_ROOT_OVERRIDE"] = str(repo)
    os.environ["AFS_DELIVERABLES_ROOT"] = str(tmp_path / "arch")
    try:
        c = TestClient(create_app(cfg))
        r = c.get("/merge/patch", params={"task_id": "task-9"}).json()
        assert r["found"] and "v2" in r["patch"]
        dry = c.post("/merge/apply", json={"task_id": "task-9", "dry_run": True}).json()
        assert dry["ok"] and dry["dry_run"] is True
        assert (repo / "base.txt").read_text(encoding="utf-8") == "v1\n"
        real = c.post("/merge/apply", json={"task_id": "task-9", "dry_run": False}).json()
        assert real["ok"] is True
        assert (repo / "base.txt").read_text(encoding="utf-8") == "v2\n"
    finally:
        os.environ.pop("AFS_PROJECT_ROOT_OVERRIDE", None)
        os.environ.pop("AFS_DELIVERABLES_ROOT", None)
