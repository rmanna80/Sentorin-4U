"""Sentorin Detail web server: the planner screens, their API and the Muster connection.

    cd backend
    uvicorn detail.main:app --reload
"""

from __future__ import annotations

import base64
import hmac

from fastapi import FastAPI, Request
from fastapi.responses import FileResponse, JSONResponse, Response
from fastapi.staticfiles import StaticFiles

from . import __version__
from .api import router as api_router
from .config import get_env
from .db import Store
from .integration import router as integration_router

OPEN_PATHS = ("/api/v1/muster/", "/api/health")


def create_app(env=None) -> FastAPI:
    env = env or get_env()
    app = FastAPI(title="Sentorin Detail", version=__version__,
                  description="Event staffing planner. Muster connects through the /api/v1/muster routes.")
    app.state.env = env
    app.state.store = Store(env.db_path)

    @app.middleware("http")
    async def guard(request: Request, call_next):
        # Plans hold where officers will stand: never serve them without the password when one is set.
        if env.ui_password and not request.url.path.startswith(OPEN_PATHS):
            ok = False
            auth = request.headers.get("authorization", "")
            if auth.lower().startswith("basic "):
                try:
                    _, _, pw = base64.b64decode(auth[6:]).decode().partition(":")
                    ok = hmac.compare_digest(pw.encode(), env.ui_password.encode())
                except (ValueError, UnicodeDecodeError):
                    ok = False
            if not ok:
                return Response("Sign in required", status_code=401,
                                headers={"WWW-Authenticate": 'Basic realm="Sentorin Detail"'})
        response = await call_next(request)
        response.headers.setdefault("X-Content-Type-Options", "nosniff")
        response.headers.setdefault("Referrer-Policy", "same-origin")
        response.headers.setdefault("X-Frame-Options", "DENY")
        return response

    app.include_router(api_router)
    app.include_router(integration_router)

    @app.exception_handler(ValueError)
    async def value_error(_request, exc):
        return JSONResponse({"detail": str(exc)}, status_code=400)

    frontend = env.frontend_dir
    if frontend.exists():
        app.mount("/static", StaticFiles(directory=frontend), name="static")

        @app.get("/", include_in_schema=False)
        def index():
            return FileResponse(frontend / "index.html", headers={"Cache-Control": "no-cache"})
    return app


app = create_app()
