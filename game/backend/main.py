from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Literal

from fastapi import FastAPI, Request, Response
from pydantic import BaseModel
from sqlalchemy import create_engine, text
from sqlalchemy.exc import OperationalError

from .config import AppSettings
from .auth import router
from .catalog_admin import router as catalog_admin_router
from .catalog import router as catalog_router
from .catalog_workspace import router as catalog_workspace_router
from .catalog_ingest import router as catalog_ingest_router


READINESS_QUERY = text(
    """
    SELECT count(*) = 2 AND coalesce(bool_and(has_schema_privilege(oid, 'USAGE')), false)
    FROM pg_namespace
    WHERE nspname IN ('music', 'game')
    """
)


class HealthCheck(BaseModel):
    status: Literal["ok", "unavailable"]


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    settings = AppSettings()
    app.state.settings = settings
    url = settings.database_url(user="crate_app")
    engine = create_engine(url, pool_pre_ping=True, connect_args={"connect_timeout": 3})
    app.state.database = engine
    try:
        yield
    finally:
        engine.dispose()


app = FastAPI(title="CRATE API", lifespan=lifespan)
app.include_router(router)
app.include_router(catalog_admin_router)
app.include_router(catalog_router)
app.include_router(catalog_workspace_router)
app.include_router(catalog_ingest_router)


@app.middleware("http")
async def protect_auth_responses(request: Request, call_next):
    response = await call_next(request)
    response.headers["Cache-Control"] = "no-store"
    response.headers["X-Content-Type-Options"] = "nosniff"
    return response


@app.get("/api/health/live", response_model=HealthCheck)
def liveness() -> HealthCheck:
    return HealthCheck(status="ok")


@app.get("/api/health/ready", responses={503: {"model": HealthCheck}})
def readiness(request: Request, response: Response) -> HealthCheck:
    try:
        with request.app.state.database.connect() as connection:
            ready = connection.execute(READINESS_QUERY).scalar_one()
    except OperationalError:
        ready = False

    if not ready:
        response.status_code = 503
        return HealthCheck(status="unavailable")

    return HealthCheck(status="ok")
