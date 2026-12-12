"""Sentorin Detail web server: the planner screens, their API and the Muster connection.

    cd backend
    python -m uvicorn detail.main:app --reload --port 8100   (Muster's dev server uses 8000)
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

OPEN_PATHS = ("/api/v1/muster/", "/api/health", "/sw.js")

# Detail has no service worker. If another app at this address left one behind (Muster's
# dev server also uses port 8000), the browser keeps serving that app's cached pages and
# only asks the server for /sw.js. Answering with this worker replaces it: it removes itself
# and reloads the tab, so the next load comes from Detail. Other apps' stored data is untouched.
RETIRE_SERVICE_WORKER = """// Sentorin Detail: retire a service worker left at this address by another app.
self.addEventListener('install', () => self.skipWaiting());
self.addEventListener('activate', (event) => {
  event.waitUntil((async () => {
    await self.registration.unregister();
    const tabs = await self.clients.matchAll({ type: 'window' });
    for (const tab of tabs) tab.navigate(tab.url);
  })());
});
"""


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
        # Send only our origin to other sites. OpenStreetMap refuses map tiles without a Referer;
        # plan ids live in the URL hash, which browsers never send.
        response.headers.setdefault("Referrer-Policy", "strict-origin-when-cross-origin")
        response.headers.setdefault("X-Frame-Options", "DENY")
        return response

    app.include_router(api_router)
    app.include_router(integration_router)

    @app.exception_handler(ValueError)
    async def value_error(_request, exc):
        return JSONResponse({"detail": str(exc)}, status_code=400)

    @app.get("/sw.js", include_in_schema=False)
    def retire_service_worker():
        return Response(RETIRE_SERVICE_WORKER, media_type="application/javascript",
                        headers={"Cache-Control": "no-store"})

    frontend = env.frontend_dir
    if frontend.exists():
        app.mount("/static", StaticFiles(directory=frontend), name="static")

        @app.get("/", include_in_schema=False)
        def index():
            return FileResponse(frontend / "index.html", headers={"Cache-Control": "no-cache"})

        @app.get("/print", include_in_schema=False)
        def print_plan():
            return FileResponse(frontend / "print.html", headers={"Cache-Control": "no-cache"})
    return app


app = create_app()
