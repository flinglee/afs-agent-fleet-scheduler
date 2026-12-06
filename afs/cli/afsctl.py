"""afsctl：阶段 1 辅助/运维入口（详设 §9）。

命令：
  init-db                          建表
  create-user --user --role --password  注入账号（bcrypt）
  sweep                            回收过期租约任务
  doctor                           环境自检（CLI/登录态/控制面/网关/worktree 残留）
  serve                            启动 FastAPI（uvicorn）
  runner --bootstrap --nas-root    启动 Runner 主循环
  cleanup-reviews [--apply]        清理历史遗留 review 任务（缺省仅预览）
  backfill-failures [--apply]      补齐历史 failed 任务归因（缺省仅预览）
"""

from __future__ import annotations

import argparse
import os
from pathlib import Path

from .. import __version__


def _load_and_configure(*, configure_db: bool = True):
    from ..common.config import load_config

    cfg = load_config()
    if configure_db:
        # 只有控制面命令（serve/init-db/create-user/sweep）需要本地 DB 引擎。
        # Runner 通过 HTTP API 访问 .40，本机无需 psycopg / 数据库驱动（分发场景关键）。
        from ..database import configure
        if not Path("config.yaml").exists() and not cfg.database.url_override:
            cfg.database.url_override = "sqlite:///./afs_dev.db"
        configure(cfg)
    return cfg


def main() -> None:
    p = argparse.ArgumentParser(prog="afsctl", description=f"AFS CLI v{__version__}")
    sub = p.add_subparsers(dest="cmd", required=True)

    sub.add_parser("init-db", help="创建数据库表")

    u = sub.add_parser("create-user", help="创建/重置本地账号")
    u.add_argument("--user", required=True)
    u.add_argument("--role", required=True, choices=["supervisor", "worker"])
    u.add_argument("--password", required=True)

    sub.add_parser("sweep", help="回收过期租约的任务")

    cr = sub.add_parser("cleanup-reviews", help="清理历史遗留 review 任务（probe 取消 / biz 驳回）")
    cr.add_argument("--apply", action="store_true", help="实际执行；缺省仅预览")
    cr.add_argument("--actor", default="maintenance:reviews")

    bf = sub.add_parser("backfill-failures", help="补齐历史 failed 任务失败归因")
    bf.add_argument("--apply", action="store_true", help="实际执行；缺省仅预览")

    sub.add_parser("doctor", help="环境自检：CLI 解析/登录态/控制面/网关/worktree 残留（只读）")

    sub.add_parser("mcp-serve", help="以 MCP stdio 服务器暴露 AFS 工具（供外部编排器调用）")

    s = sub.add_parser("serve", help="启动 FastAPI 服务")
    s.add_argument("--host", default=None)
    s.add_argument("--port", type=int, default=None)

    r = sub.add_parser("runner", help="启动 Runner 主循环")
    r.add_argument("--bootstrap", default=None, help="一次性 bootstrap token（也可用 AFS_BOOTSTRAP_TOKEN 环境变量）")
    r.add_argument("--nas-root", required=True, help="本机 NAS 项目根（Z:\\agent-projects）")
    r.add_argument("--runner-id", default=None)
    r.add_argument("--hostname", default=None)
    r.add_argument("--max-tasks", type=int, default=None)
    r.add_argument("--api-base", default=None, help="控制面地址，如 http://127.0.0.1:8041（分发场景必填）")

    args = p.parse_args()
    # runner/doctor 不连本地 DB（doctor 只读诊断，Runner 分发场景无 psycopg）
    cfg = _load_and_configure(configure_db=(args.cmd not in ("runner", "doctor")))

    if args.cmd == "init-db":
        from ..database import init_db

        init_db()
        print("db initialized")

    elif args.cmd == "create-user":
        from sqlalchemy import text

        from ..common.auth import hash_password
        from ..database import get_engine

        from datetime import datetime, timezone

        with get_engine().begin() as conn:
            conn.execute(
                text('DELETE FROM users WHERE "user" = :u'),
                {"u": args.user},
            )
            conn.execute(
                text(
                    'INSERT INTO users ("user", role, password_hash, created_at) '
                    'VALUES (:u, :r, :h, :c)'
                ),
                {
                    "u": args.user,
                    "r": args.role,
                    "h": hash_password(args.password),
                    "c": datetime.now(timezone.utc).replace(tzinfo=None),
                },
            )
        print(f"user {args.user} ({args.role}) created")

    elif args.cmd == "sweep":
        from ..database import get_session_factory
        from ..scheduler.task_queue import TaskQueue

        db = get_session_factory()()
        ids = TaskQueue(cfg).sweep_expired(db)
        db.close()
        print(f"requeued {len(ids)} tasks: {ids}")

    elif args.cmd == "cleanup-reviews":
        import json

        from ..database import get_session_factory
        from ..maintenance import cleanup_stale_reviews

        db = get_session_factory()()
        try:
            result = cleanup_stale_reviews(db, cfg, apply=args.apply, actor=args.actor)
        finally:
            db.close()
        print(json.dumps(result, ensure_ascii=False))

    elif args.cmd == "backfill-failures":
        import json

        from ..database import get_session_factory
        from ..maintenance import backfill_failure_attribution

        db = get_session_factory()()
        try:
            result = backfill_failure_attribution(db, apply=args.apply)
        finally:
            db.close()
        print(json.dumps(result, ensure_ascii=False))

    elif args.cmd == "mcp-serve":
        from ..mcp_server import serve_stdio

        serve_stdio(cfg)

    elif args.cmd == "doctor":
        from ..doctor import run as doctor_run

        raise SystemExit(doctor_run(cfg))

    elif args.cmd == "serve":
        import uvicorn

        from ..api.app import create_app

        app = create_app(cfg)
        uvicorn.run(app, host=args.host or cfg.web.host, port=args.port or cfg.web.port)

    elif args.cmd == "runner":
        import os
        from ..runner.runner import Runner

        bootstrap = args.bootstrap or os.environ.get("AFS_BOOTSTRAP_TOKEN")
        if not bootstrap:
            raise SystemExit("runner: 需要 --bootstrap 或 AFS_BOOTSTRAP_TOKEN 环境变量")
        runner = Runner(cfg, runner_id=args.runner_id, hostname=args.hostname,
                        api_base=args.api_base or os.environ.get("AFS_API_BASE"))
        runner.run_forever(bootstrap, nas_local_root=args.nas_root, max_tasks=args.max_tasks)


if __name__ == "__main__":
    main()
