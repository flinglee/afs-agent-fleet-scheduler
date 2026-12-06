"""P2-7：PR 工作流（推分支 + GitLab MR）单元测试。"""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

from afs.common.models import AuditLog, Project, Task
from afs.scheduler.pr_publisher import PrPublisher
from afs.scheduler.review import Review

PATCH = """diff --git a/hello.txt b/hello.txt
new file mode 100644
--- /dev/null
+++ b/hello.txt
@@ -0,0 +1 @@
+hello
"""

BAD_PATCH = """diff --git a/README.md b/README.md
--- a/README.md
+++ b/README.md
@@ -1 +1 @@
-nope
+x
"""


def _git(args, cwd):
    return subprocess.run(["git", *args], cwd=str(cwd), capture_output=True, text=True,
                          encoding="utf-8", errors="replace", check=True)


def _bare_repo(tmp_path) -> Path:
    src = tmp_path / "src"
    src.mkdir()
    _git(["init", "-q", "-b", "main"], src)
    (src / "README.md").write_text("hello\n", encoding="utf-8")
    _git(["-c", "user.name=t", "-c", "user.email=t@t", "add", "-A"], src)
    _git(["-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "init"], src)
    bare = tmp_path / "origin.git"
    _git(["clone", "-q", "--bare", str(src), str(bare)], tmp_path)
    return bare


class _PatchResp:
    status_code = 200

    @staticmethod
    def json():
        return {"found": True, "patch": PATCH}


def _task(session, *, project="p", tid="task-pr1", state="review_human"):
    t = Task(id=tid, project=project, agent_type="qoder", prompt="实现 hello",
             state=state, ai_review={"verdict": "pass", "risk_level": "low"})
    session.add(t)
    session.commit()
    return t


def test_pr_publish_pushes_branch_and_records_state(cfg, session, tmp_path, monkeypatch):
    monkeypatch.delenv("AFS_GITLAB_TOKEN", raising=False)
    bare = _bare_repo(tmp_path)
    session.add(Project(name="p", root_path=str(tmp_path), git_url=str(bare), branch="main"))
    session.commit()
    task = _task(session)
    cfg.slots[0].agent_url = "http://runner:8050"
    from afs.common.models import Runner
    session.add(Runner(runner_id="r1", hostname="PC-A"))
    task.claimed_by = "r1"
    session.commit()

    monkeypatch.setattr("afs.scheduler.pr_publisher.httpx.get",
                        lambda *a, **k: _PatchResp())
    cfg.review.pr_workflow = True
    Review(cfg).accept(session, task.id, actor="admin")

    session.expire_all()
    fresh = session.get(Task, task.id)
    assert fresh.state == "accepted"
    assert fresh.merge_state == "pr_open"
    detail = json.loads(fresh.merge_detail)
    assert detail["branch"] == "afs/task-pr1" and detail["target"] == "main"
    assert fresh.warning and "MR" in fresh.warning  # 未配 token 时应提示 MR 未创建

    # 分支已推到裸仓，且内容来自 patch
    assert _git(["rev-parse", "--verify", "refs/heads/afs/task-pr1"], bare).stdout.strip()
    assert _git(["show", "afs/task-pr1:hello.txt"], bare).stdout.strip() == "hello"
    actions = [a.action for a in session.query(AuditLog).all()]
    assert "review.pr_opened" in actions


def test_pr_apply_conflict_is_visible(cfg, session, tmp_path, monkeypatch):
    monkeypatch.delenv("AFS_GITLAB_TOKEN", raising=False)
    bare = _bare_repo(tmp_path)
    session.add(Project(name="p", root_path=str(tmp_path), git_url=str(bare), branch="main"))
    session.commit()
    task = _task(session, tid="task-pr2")

    class _Bad:
        status_code = 200

        @staticmethod
        def json():
            return {"found": True, "patch": BAD_PATCH}

    monkeypatch.setattr("afs.scheduler.pr_publisher.httpx.get", lambda *a, **k: _Bad())
    result = PrPublisher(cfg).publish(session, task, agent_url="http://runner:8050")
    assert result["state"] == "failed"
    assert "apply_check_failed" in result["detail"]


def test_pr_skipped_without_git_url(cfg, session):
    session.add(Project(name="p", root_path="/tmp", git_url=None, branch="main"))
    session.commit()
    task = _task(session, tid="task-pr3")
    result = PrPublisher(cfg).publish(session, task, agent_url="http://runner:8050")
    assert result["state"] == "skipped"
    assert "git_url" in result["detail"]


def test_pr_creates_merge_request_with_token(cfg, session, tmp_path, monkeypatch):
    bare = _bare_repo(tmp_path)
    session.add(Project(name="p", root_path=str(tmp_path), git_url=str(bare),
                        branch="main", gitlab_project_id=42))
    session.commit()
    task = _task(session, tid="task-pr4")

    monkeypatch.setenv("AFS_GITLAB_TOKEN", "test-token")
    monkeypatch.setattr("afs.scheduler.pr_publisher.httpx.get",
                        lambda *a, **k: _PatchResp())
    calls = []

    class _MrResp:
        status_code = 201

        @staticmethod
        def json():
            return {"web_url": "http://gitlab/mr/1"}

    def _post(url, **k):
        calls.append(url)
        return _MrResp()

    monkeypatch.setattr("httpx.post", _post)
    result = PrPublisher(cfg).publish(session, task, agent_url="http://runner:8050")
    assert result["state"] == "pr_open"
    assert "mr_error" not in result["detail"]
    assert any("/projects/42/merge_requests" in u for u in calls)


def test_pr_git_auth_uses_https_token_without_leaking_arg(cfg, tmp_path, monkeypatch):
    """有 token 时远端仓库改走 HTTPS + askpass，token 不进 argv。"""
    from afs.integrations import scm

    monkeypatch.setenv("AFS_GITLAB_TOKEN", "secret-token")
    cfg.gitlab.api_base = "http://gitlab.local/api/v4"
    cred = scm.ScmCredential("gitlab", cfg.gitlab.api_base, "secret-token", "oauth2")
    url, env = scm.git_auth(cred, "git@gitlab.local:team/repo.git", tmp_path, {})
    assert url == "http://gitlab.local/team/repo.git"
    assert "secret-token" not in url
    assert env["AFS_SCM_TOKEN"] == "secret-token"
    assert env["GIT_ASKPASS"].endswith("askpass.sh")
    assert "secret-token" not in env["GIT_ASKPASS"]


def test_filter_patch_drops_afs_runtime_files():
    """归档 diff 里的 .afs-logs/* 与根 progress.md 不应进入 PR。"""
    patch = (
        "diff --git a/.afs-logs/meta.json b/.afs-logs/meta.json\n--- a/.afs-logs/meta.json\n"
        "+++ b/.afs-logs/meta.json\n@@ -1 +1 @@\n-old\n+new\n"
        "diff --git a/progress.md b/progress.md\n--- a/progress.md\n+++ b/progress.md\n"
        "@@ -1 +1 @@\n-old\n+new\n"
        "diff --git a/docs/pr-verify.md b/docs/pr-verify.md\nnew file mode 100644\n"
        "--- /dev/null\n+++ b/docs/pr-verify.md\n@@ -0,0 +1 @@\n+ok\n"
    )
    out = PrPublisher._filter_patch(patch)
    assert "docs/pr-verify.md" in out
    assert ".afs-logs" not in out and "a/progress.md" not in out


def test_pr_enabled_project_override(cfg, session):
    """项目开关优先：False 覆盖全局 True；None 跟随全局。"""
    from afs.common.models import Project

    cfg.review.pr_workflow = True
    p = Project(name="p", root_path="/x", git_url="git@h:g/r.git", branch="main",
                pr_workflow=False)
    session.add(p)
    session.commit()
    task = _task(session, tid="task-pr-override")
    assert Review(cfg)._pr_enabled(session, task) is False

    p.pr_workflow = True
    session.commit()
    assert Review(cfg)._pr_enabled(session, task) is True

    p.pr_workflow = None
    session.commit()
    assert Review(cfg)._pr_enabled(session, task) is True  # 跟随全局


def test_retry_merge_routes_to_pr_workflow(cfg, session, monkeypatch):
    """pr_workflow 开启时 retry-merge 也必须走推分支，不能直连主仓。"""
    cfg.review.pr_workflow = True
    task = _task(session, tid="task-pr-retry", state="accepted")
    called = {}

    def fake_publish(self, db, task, *, agent_url, actor=None):
        called["hit"] = True
        return {"state": "pr_open", "detail": '{"branch":"afs/task-pr-retry"}'}

    monkeypatch.setattr("afs.scheduler.pr_publisher.PrPublisher.publish", fake_publish)
    out = Review(cfg).retry_merge(session, task.id, actor="admin")
    assert called.get("hit") is True
    assert out["merge_state"] == "pr_open"
    assert session.get(Task, task.id).merge_state == "pr_open"
