from pathlib import Path

from fastapi import APIRouter

from TerraFin.interface.core.frontend_assets import index_response


STOCK_PATH = "/stock"


def create_stock_router(build_dir: Path, base_path: str = "") -> APIRouter:
    router = APIRouter()

    @router.get("/stock/")
    @router.get("/stock")
    def stock_index():
        return index_response(build_dir, base_path)

    @router.get("/stock/{ticker}")
    def stock_detail(ticker: str):
        return index_response(build_dir, base_path)

    return router
