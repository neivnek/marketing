"""FastAPI Unified 5-Stage Web Studio server."""

from __future__ import annotations

import importlib
from pathlib import Path
from typing import Any, Dict

from fastapi import FastAPI
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles

from webapp import config  # noqa: F401  (initializes thread guards, .env, sys.path)
from webapp.config import APP_VERSION, get_settings
from webapp.llm_service import get_llm_status
from webapp.routers import jobs, stage4

STATIC_DIR = Path(__file__).resolve().parent / "static"


def _mount_optional_router(app: FastAPI, module_name: str) -> None:
    try:
        mod = importlib.import_module(module_name)
    except ModuleNotFoundError as exc:
        if exc.name == module_name:
            return
        raise
    router = getattr(mod, "router", None)
    if router is not None:
        app.include_router(router)


def create_app() -> FastAPI:
    app = FastAPI(
        title="Short Video 9:16 Unified Web Studio",
        version=APP_VERSION,
    )

    app.include_router(jobs.router)
    app.include_router(stage4.router)

    for optional_mod in (
        "webapp.routers.stage1",
        "webapp.routers.stage2",
        "webapp.routers.stage3",
        "webapp.routers.stage5",
    ):
        _mount_optional_router(app, optional_mod)

    @app.get("/api/health")
    def api_health() -> Dict[str, Any]:
        settings = get_settings()
        return {
            "status": "ok",
            "version": APP_VERSION,
            "opencut_url": settings.opencut_url,
            "llm": get_llm_status(),
        }

    if STATIC_DIR.is_dir():
        app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")

    @app.get("/")
    def index_page() -> FileResponse:
        return FileResponse(str(STATIC_DIR / "index.html"))

    return app


app = create_app()
