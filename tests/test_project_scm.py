"""P2-7.1：项目级 SCM 凭据（加密存储 / 掩码回显 / 测试连接）。"""

from __future__ import annotations

import json

import pytest
from cryptography.fernet import Fernet

from afs.common.errors import AfsError
from afs.common.models import Project


def _login(client):
    token = client.post("/api/auth/login",
                        json={"user": "admin", "password": "pwd"}).json()["token"]
    return {"Authorization": f"Bearer {token}"}


def _project(session, name="p"):
    p = Project(name=name, root_path="/srv/repo", branch="main",
                git_url="git@gitlab.example.com:team/my-app.git")
    session.add(p)
    session.commit()
    return p


def test_crypto_roundtrip(monkeypatch):
    from afs.common.crypto import decrypt_text, encrypt_text

    monkeypatch.setenv("AFS_SECRET_KEY", Fernet.generate_key().decode())
    blob = encrypt_text("glpat-secret-1234")
    assert blob.startswith("v1:") and "glpat-secret-1234" not in blob
    assert decrypt_text(blob) == "glpat-secret-1234"


def test_crypto_requires_master_key(monkeypatch):
    from afs.common.crypto import encrypt_text

    monkeypatch.delenv("AFS_SECRET_KEY", raising=False)
    with pytest.raises(AfsError):
        encrypt_text("x")


def test_project_scm_saved_encrypted_and_masked(client, session, monkeypatch):
    from afs.common.crypto import decrypt_text

    monkeypatch.setenv("AFS_SECRET_KEY", Fernet.generate_key().decode())
    _project(session)
    h = _login(client)

    r = client.put("/api/project/p/scm", headers=h, json={
        "provider": "gitlab", "api_base": "http://127.0.0.1/api/v4",
        "token": "glpat-abcdef1234"})
    assert r.status_code == 200
    body = r.json()
    assert body["scm_provider"] == "gitlab"
    assert body["scm_token_set"] is True and body["scm_token_hint"] == "1234"
    assert "glpat-abcdef1234" not in json.dumps(body)

    session.expire_all()
    p = session.get(Project, "p")
    assert p.scm_token_enc and "glpat-abcdef1234" not in p.scm_token_enc
    assert decrypt_text(p.scm_token_enc) == "glpat-abcdef1234"

    listed = client.get("/api/project/list", headers=h).json()
    assert "glpat-abcdef1234" not in json.dumps(listed)
    assert listed[0]["scm_token_hint"] == "1234"


def test_project_pr_workflow_override_saved(client, session, monkeypatch):
    monkeypatch.setenv("AFS_SECRET_KEY", Fernet.generate_key().decode())
    _project(session)
    h = _login(client)
    client.put("/api/project/p/scm", headers=h,
               json={"provider": "gitlab", "api_base": "http://gitlab.local/api/v4"})
    r = client.put("/api/project/p/scm", headers=h, json={"pr_workflow": True})
    assert r.json()["pr_workflow"] is True
    assert r.json()["scm_provider"] == "gitlab"  # 局部更新不得清掉 provider
    r = client.put("/api/project/p/scm", headers=h, json={"pr_workflow": False})
    assert r.json()["pr_workflow"] is False
    r = client.put("/api/project/p/scm", headers=h, json={"pr_workflow": None})
    assert r.json()["pr_workflow"] is None


def test_project_scm_empty_token_keeps_existing(client, session, monkeypatch):
    monkeypatch.setenv("AFS_SECRET_KEY", Fernet.generate_key().decode())
    _project(session)
    h = _login(client)
    client.put("/api/project/p/scm", headers=h,
               json={"provider": "gitlab", "token": "glpat-keep-9999"})
    r = client.put("/api/project/p/scm", headers=h,
                   json={"provider": "gitlab", "api_base": "http://gitlab.local/api/v4"})
    assert r.json()["scm_token_hint"] == "9999"

    r = client.put("/api/project/p/scm", headers=h,
                   json={"provider": "gitlab", "clear_token": True})
    assert r.json()["scm_token_set"] is False


def test_project_scm_unsupported_provider_rejected(client, session, monkeypatch):
    monkeypatch.setenv("AFS_SECRET_KEY", Fernet.generate_key().decode())
    _project(session)
    h = _login(client)
    r = client.put("/api/project/p/scm", headers=h, json={"provider": "github"})
    assert r.status_code == 409


def test_project_scm_test_connection(client, session, monkeypatch):
    monkeypatch.setenv("AFS_SECRET_KEY", Fernet.generate_key().decode())
    _project(session)
    h = _login(client)
    client.put("/api/project/p/scm", headers=h, json={
        "provider": "gitlab", "api_base": "http://gitlab.local/api/v4",
        "token": "glpat-test-0001"})

    class _Resp:
        status_code = 200

        @staticmethod
        def json():
            return {"id": 7}

    calls = []
    monkeypatch.setattr("afs.integrations.scm.httpx.get",
                        lambda url, **k: calls.append((url, k)) or _Resp())
    out = client.post("/api/project/p/scm/test", headers=h).json()
    assert out["ok"] is True and out["project_id"] == 7
    assert calls and "team%2Fmy-app" in calls[0][0]
    assert "glpat-test-0001" not in json.dumps(out)
