from pathlib import Path

from fastapi import APIRouter

from TerraFin.interface.core.frontend_assets import index_response


TERMINAL_PATH = "/terminal"


def create_terminal_router(build_dir: Path, base_path: str = "") -> APIRouter:
    router = APIRouter()

    @router.get(TERMINAL_PATH)
    @router.get(f"{TERMINAL_PATH}/")
    def terminal_index():
        return index_response(build_dir, base_path)

    return router
