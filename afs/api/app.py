"""FastAPI app 装配：异常映射、路由注册、静态托管、CORS。"""

from __future__ import annotations

from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, Response
from fastapi.staticfiles import StaticFiles

from .. import __version__
from ..common.config import AFSConfig, load_config
from ..common.errors import AfsError
from . import deps
from .routes_ai_review import router as ai_review_router
from .routes_auth import router as auth_router
from .routes_dashboard import router as dashboard_router
from .routes_integration import router as integration_router
from .routes_memory import router as memory_router
from .routes_plan import router as plan_router
from .routes_project import router as project_router
from .routes_review import router as review_router
from .routes_runner import router as runner_router
from .routes_slot import router as slot_router
from .routes_stream import router as stream_router
from .routes_task import router as task_router


def create_app(cfg: AFSConfig | None = None) -> FastAPI:
    cfg = cfg or load_config()
    deps.init_state(cfg)

    @asynccontextmanager
    async def lifespan(_: FastAPI):
        from .auto_review import start_auto_review
        try:
            start_auto_review(interval_seconds=30)
        except Exception:
            pass
        from .sweeper import start_offline_sweeper
        try:
            start_offline_sweeper(interval_seconds=30)
        except Exception:
            pass
        if cfg.a2a.enabled and cfg.a2a.push_notifications:
            from ..a2a_server import start_push_dispatcher
            try:
                start_push_dispatcher(interval_seconds=15)
            except Exception:
                pass
        yield

    app = FastAPI(title="AFS Scheduler", version=__version__, lifespan=lifespan)

    if cfg.web.cors_origins:
        from fastapi.middleware.cors import CORSMiddleware

        app.add_middleware(
            CORSMiddleware,
            allow_origins=cfg.web.cors_origins,
            allow_credentials=True,
            allow_methods=["*"],
            allow_headers=["*"],
        )

    @app.exception_handler(AfsError)
    async def afs_error_handler(_: Request, exc: AfsError) -> JSONResponse:
        return JSONResponse(
            status_code=exc.http_status,
            content={"code": exc.code, "message": exc.message, "detail": exc.detail},
        )

    for r in (auth_router, project_router, slot_router, task_router, runner_router,
              review_router, stream_router, memory_router, integration_router,
              plan_router, ai_review_router, dashboard_router):
        app.include_router(r)
    from ..mcp_server import router as mcp_router
    app.include_router(mcp_router)
    from ..a2a_server import router as a2a_router
    app.include_router(a2a_router)

    @app.get("/api/health")
    def health() -> dict:
        return {"status": "ok", "version": __version__}

    # 静态托管（fastapi 模式）：dist 存在时挂载 SPA 兜底
    dist = Path(__file__).resolve().parent.parent.parent / "web-dashboard" / "dist"
    if cfg.web.static_mode == "fastapi" and dist.exists():
        assets = dist / "assets"
        if assets.exists():
            app.mount("/assets", StaticFiles(directory=assets), name="assets")

        @app.get("/{full_path:path}")
        def spa(full_path: str):
            index = dist / "index.html"
            if index.exists():
                # 前端发版后必须立即生效：index.html 绝不缓存（否则浏览器抱着旧
                # index-*.js 不更新，页面看不到新功能）；带 hash 的 assets 可长期缓存。
                return Response(content=index.read_bytes(), media_type="text/html",
                                headers={"Cache-Control": "no-cache, no-store, must-revalidate",
                                         "Pragma": "no-cache", "Expires": "0"})
            return JSONResponse({"code": "not_found", "message": "frontend not built"}, status_code=404)

    return app
