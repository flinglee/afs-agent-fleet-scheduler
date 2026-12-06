"""uvicorn 启动入口。

使用：python -m uvicorn afs.main:app --host 0.0.0.0 --port 8041
先按 config.yaml 配置数据库（database.configure）。

本地开发若无 config.yaml，自动降级 SQLite（afs_dev.db），便于零配置跑通；
生产 .40 必须提供 config.yaml（PG）。
"""

from __future__ import annotations

from pathlib import Path

from .api.app import create_app
from .common.config import load_config
from .database import configure, init_db

cfg = load_config()
if not Path("config.yaml").exists() and not cfg.database.url_override:
    cfg.database.url_override = "sqlite:///./afs_dev.db"
configure(cfg)
init_db()
app = create_app(cfg)
