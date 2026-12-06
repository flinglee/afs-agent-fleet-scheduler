"""Runner 服务身份（B-3 修复，§18.2）：伪造/越权/过期/吊销。"""

from __future__ import annotations

import time

import jwt
import pytest

from afs.common.auth import RunnerScope, issue_runner_token, verify_runner_token
from afs.common.errors import AuthError, ForbiddenError


def test_valid_token(cfg):
    tok = issue_runner_token(cfg, "runner-1")
    idn = verify_runner_token(cfg, tok)
    assert idn.runner_id == "runner-1"
    assert RunnerScope.CLAIM.value in idn.scope


def test_wrong_scope_rejected(cfg):
    tok = issue_runner_token(cfg, "runner-1")
    # token 内含全部 scope，手动构造缺 scope 的 token
    key = cfg.runner.token_signing_key
    now = int(time.time())
    limited = jwt.encode(
        {"sub": "runner-1", "aud": "afs-scheduler", "scope": ["heartbeat"],
         "jti": "x", "kid": "v1", "iat": now, "exp": now + 300, "epoch": 1},
        key, algorithm="HS256",
    )
    with pytest.raises(ForbiddenError):
        verify_runner_token(cfg, limited, required_scope=RunnerScope.CLAIM)


def test_expired_token_rejected(cfg):
    key = cfg.runner.token_signing_key
    now = int(time.time())
    expired = jwt.encode(
        {"sub": "r", "aud": "afs-scheduler", "scope": ["claim"],
         "jti": "x", "kid": "v1", "iat": now - 1000, "exp": now - 10, "epoch": 1},
        key, algorithm="HS256",
    )
    with pytest.raises(AuthError):
        verify_runner_token(cfg, expired)


def test_forged_hostname_cannot_claim(client, cfg):
    """伪造 hostname 无 token → claim 401。"""
    r = client.get("/api/task/claim", headers={"Authorization": "Bearer forged"})
    assert r.status_code == 401


def test_revoked_jti_rejected(cfg):
    tok = issue_runner_token(cfg, "runner-1")
    idn = verify_runner_token(cfg, tok)
    with pytest.raises(AuthError):
        verify_runner_token(cfg, tok, is_revoked=lambda jti: jti == idn.jti)
