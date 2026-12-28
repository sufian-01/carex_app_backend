import logging
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import APIRouter, FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse
from sqlalchemy import text

from app.core.config import settings
from app.core.db import engine
from app.core.errors import install_error_handlers
from app.modules.admin.ops import router as admin_ops_router
from app.modules.admin.router import router as admin_router
from app.modules.auth.router import router as auth_router
from app.modules.bookings.router import customer as customer_router
from app.modules.bookings.router import provider as provider_bookings_router
from app.modules.catalog.router import router as catalog_router
from app.modules.notifications.router import router as notifications_router
from app.modules.providers.router import router as provider_router
from app.modules.support.router import router as support_router
from app.modules.users.router import router as users_router

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")


@asynccontextmanager
async def lifespan(_: FastAPI):
    settings.validate_for_runtime()
    yield
    await engine.dispose()


def create_app() -> FastAPI:
    app = FastAPI(title="CareX API", version="0.1.0", lifespan=lifespan,
                  docs_url=None if settings.is_prod else "/docs", redoc_url=None, openapi_url=None if settings.is_prod else "/openapi.json")
    app.add_middleware(CORSMiddleware, allow_origins=[o.strip() for o in settings.cors_origins.split(",") if o.strip()],
                       allow_methods=["*"], allow_headers=["*"], allow_credentials=False)
    install_error_handlers(app)

    @app.middleware("http")
    async def security_headers(request: Request, call_next):
        resp = await call_next(request)
        resp.headers.setdefault("X-Content-Type-Options", "nosniff")
        resp.headers.setdefault("Referrer-Policy", "no-referrer")
        resp.headers.setdefault("X-Frame-Options", "DENY")
        if settings.is_prod:
            resp.headers.setdefault("Strict-Transport-Security", "max-age=31536000; includeSubDomains")
        return resp

    @app.get("/console", include_in_schema=False)
    async def console():
        """Minimal admin console (provider review). Auth happens via the API; this page holds no secrets."""
        return FileResponse(Path(__file__).parent / "static" / "console.html", headers={"Cache-Control": "no-store"})

    v1 = APIRouter(prefix="/v1")
    for r in (auth_router, users_router, catalog_router, customer_router, provider_router, provider_bookings_router,
              admin_router, admin_ops_router, notifications_router, support_router):
        v1.include_router(r)
    app.include_router(v1)

    @app.get("/healthz", tags=["ops"])
    async def healthz():
        return {"status": "ok"}

    @app.get("/readyz", tags=["ops"])
    async def readyz():
        async with engine.connect() as c:
            await c.execute(text("SELECT 1"))
        return {"status": "ready"}

    return app


app = create_app()
