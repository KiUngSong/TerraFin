from pathlib import Path

from fastapi import APIRouter

from TerraFin.interface.core.frontend_assets import index_response


WATCHLIST_PATH = "/watchlist"


def create_watchlist_router(build_dir: Path, base_path: str = "") -> APIRouter:
    router = APIRouter()

    @router.get(WATCHLIST_PATH)
    @router.get(f"{WATCHLIST_PATH}/")
    def watchlist_index():
        return index_response(build_dir, base_path)

    return router
