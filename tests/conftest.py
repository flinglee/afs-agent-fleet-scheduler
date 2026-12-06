"""共享夹具：SQLite 内存库 + 测试配置 + TestClient。"""

from __future__ import annotations

import os

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

os.environ.setdefault("AFS_RUNNER_TOKEN_KEY", "test-signing-key")


@pytest.fixture()
def cfg():
    from afs.common.config import AFSConfig, DatabaseConfig, SlotConfig

    c = AFSConfig(
        database=DatabaseConfig(url_override="sqlite://"),
        supervisors=["admin"], workers=["worker1"],
        slots=[SlotConfig("slot-01", "PC-A"), SlotConfig("slot-02", "PC-B")],
    )
    c.runner.token_signing_key_env = "AFS_RUNNER_TOKEN_KEY"
    return c


@pytest.fixture()
def session(cfg):
    from afs.common.models import Base

    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(engine)
    S = sessionmaker(bind=engine, expire_on_commit=False)
    db = S()
    yield db
    db.close()
    engine.dispose()


@pytest.fixture()
def client(cfg, session):
    """直接装配依赖到测试 session/app，避免全局单例污染。"""
    from afs import database
    from afs.api import deps
    from afs.api.app import create_app
    from afs.common.auth import TokenStore, hash_password
    from afs.common.config import AFSConfig
    from afs.common.models import User
    from afs.runner.process_monitor import sanitize_stderr  # noqa: F401

    database._engine = session.get_bind()
    database._SessionLocal = sessionmaker(bind=session.get_bind(), expire_on_commit=False)

    session.add(User(user="admin", role="supervisor", password_hash=hash_password("pwd")))
    session.add(User(user="worker1", role="worker", password_hash=hash_password("pwd")))
    session.commit()

    app = create_app(cfg)
    return TestClient(app)
