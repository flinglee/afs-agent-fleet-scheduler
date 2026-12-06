"""afsctl create-user 回归（.40 部署暴露的 created_at NOT NULL bug）。"""

from __future__ import annotations

import sys

from afs.cli import afsctl
from afs.common.models import User


def test_create_user_sets_created_at(cfg, session, monkeypatch):
    from afs import database
    from sqlalchemy.orm import sessionmaker

    database._engine = session.get_bind()
    database._SessionLocal = sessionmaker(bind=session.get_bind(), expire_on_commit=False)
    # 阻止 main() 内部的 _load_and_configure 重配 engine 指向文件库
    monkeypatch.setattr(afsctl, "_load_and_configure", lambda **kwargs: cfg)
    monkeypatch.setattr(
        sys, "argv",
        ["afsctl", "create-user", "--user", "u1", "--role", "worker", "--password", "pwd"],
    )
    afsctl.main()

    u = session.query(User).filter_by(user="u1").one()
    assert u.created_at is not None
    assert u.role == "worker"
    assert u.password_hash and u.password_hash.startswith("$2")
