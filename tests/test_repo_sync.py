"""P2-7.3：Runner /repo/sync 从一次性 bundle 合并 GitLab 基线。"""

from __future__ import annotations

import subprocess

from fastapi.testclient import TestClient


def _git(args, cwd):
    return subprocess.run(["git", *args], cwd=str(cwd), capture_output=True, text=True,
                          encoding="utf-8", errors="replace", check=True)


def _init_repo(path):
    path.mkdir(parents=True, exist_ok=True)
    _git(["init", "-q", "-b", "main"], path)
    (path / "README.md").write_text("v1\n", encoding="utf-8")
    _git(["-c", "user.name=t", "-c", "user.email=t@t", "add", "-A"], path)
    _git(["-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "v1"], path)


def test_runner_repo_sync_applies_bundle(cfg, tmp_path, monkeypatch):
    origin = tmp_path / "origin"
    _init_repo(origin)
    runner = tmp_path / "runner"
    _git(["clone", "-q", str(origin), str(runner)], tmp_path)

    (origin / "merged.txt").write_text("from-mr\n", encoding="utf-8")
    _git(["-c", "user.name=t", "-c", "user.email=t@t", "add", "-A"], origin)
    _git(["-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "mr"], origin)
    bundle = tmp_path / "main.bundle"
    _git(["bundle", "create", str(bundle), "main"], origin)
    data = bundle.read_bytes()

    class _Resp:
        status_code = 200

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def iter_bytes(self):
            yield data

    monkeypatch.setattr("httpx.stream", lambda *a, **k: _Resp())
    monkeypatch.setenv("AFS_PROJECT_ROOT_OVERRIDE", str(runner))

    from afs.runner.local_service import create_app

    client = TestClient(create_app(cfg))
    r = client.post("/repo/sync", json={"bundle_url": "http://cp/bundle/x", "branch": "main"})
    assert r.status_code == 200
    body = r.json()
    assert body["ok"] is True and body["head"]
    assert (runner / "merged.txt").read_text(encoding="utf-8") == "from-mr\n"


def test_runner_repo_sync_rejects_dirty(cfg, tmp_path, monkeypatch):
    runner = tmp_path / "runner"
    _init_repo(runner)
    (runner / "dirty.txt").write_text("x", encoding="utf-8")
    monkeypatch.setenv("AFS_PROJECT_ROOT_OVERRIDE", str(runner))
    from afs.runner.local_service import create_app

    client = TestClient(create_app(cfg))
    r = client.post("/repo/sync", json={"bundle_url": "http://cp/bundle/x", "branch": "main"})
    assert r.json()["ok"] is False and r.json()["reason"] == "dirty_worktree"
