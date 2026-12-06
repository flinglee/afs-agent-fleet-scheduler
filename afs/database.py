"""数据库引擎与会话（详设 §4.5）。

get_db 作为 FastAPI 依赖；init_db 供 afsctl 与测试建表。
"""

from __future__ import annotations

from collections.abc import Generator

from sqlalchemy import create_engine
from sqlalchemy.orm import Session, sessionmaker

from .common.config import AFSConfig
from .common.models import Base

_engine = None
_SessionLocal = None


def configure(cfg: AFSConfig, *, echo: bool | None = None) -> None:
    global _engine, _SessionLocal
    url = cfg.database.url
    kwargs: dict = {"pool_pre_ping": True}
    if url.startswith("sqlite"):
        kwargs["connect_args"] = {"check_same_thread": False}
    else:
        kwargs["pool_size"] = cfg.database.pool_size
    _engine = create_engine(url, echo=cfg.database.echo_sql if echo is None else echo, **kwargs)
    _SessionLocal = sessionmaker(bind=_engine, autoflush=False, expire_on_commit=False)


def get_engine():
    if _engine is None:
        raise RuntimeError("database not configured; call database.configure(cfg) first")
    return _engine


def get_session_factory():
    if _SessionLocal is None:
        raise RuntimeError("database not configured; call database.configure(cfg) first")
    return _SessionLocal


def get_db() -> Generator[Session, None, None]:
    db = get_session_factory()()
    try:
        yield db
    finally:
        db.close()


def init_db() -> None:
    Base.metadata.create_all(get_engine())
