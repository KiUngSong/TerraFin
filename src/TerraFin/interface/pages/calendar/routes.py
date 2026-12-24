from pathlib import Path

from fastapi import APIRouter

from TerraFin.interface.core.frontend_assets import index_response


CALENDAR_PATH = "/calendar"


def create_calendar_router(build_dir: Path, base_path: str = "") -> APIRouter:
    router = APIRouter()

    @router.get(CALENDAR_PATH)
    @router.get(f"{CALENDAR_PATH}/")
    def calendar_index():
        return index_response(build_dir, base_path)

    return router
