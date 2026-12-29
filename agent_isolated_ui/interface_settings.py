"""Reuse the workbench's interface registry in the Agent's own data directory."""
from functools import lru_cache
from pathlib import Path

from fastapi import APIRouter, Request
from fastapi.responses import FileResponse, JSONResponse

from backend.data_home import MARKER, initialize_home, validate_store_path
from backend.server import build_engine
from backend.store import FlowError
from backend.text_interfaces import add_routes

from .isolated_paths import PROFILE_DATA


@lru_cache(maxsize=1)
def service():
    if not (PROFILE_DATA / MARKER).is_file():
        initialize_home(PROFILE_DATA)
    _, domains = build_engine(validate_store_path(PROFILE_DATA), 'managed')
    return domains.text_interfaces


def install(app):
    router = APIRouter(prefix='/api/agent-settings')
    add_routes(router, service())
    app.include_router(router)

    @app.exception_handler(FlowError)
    async def workbench_error(request: Request, exc: FlowError):
        return JSONResponse({'error': {'code': exc.code, 'message': exc.message}}, status_code=exc.status)


def page():
    return FileResponse(Path(__file__).with_name('text_settings.html'), headers={'Cache-Control': 'no-store'})
