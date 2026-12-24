from pathlib import Path

from fastapi import APIRouter

from TerraFin.interface.core.frontend_assets import index_response


MARKET_INSIGHTS_PATH = "/market-insights"


def create_market_insights_router(build_dir: Path, base_path: str = "") -> APIRouter:
    router = APIRouter()

    @router.get(MARKET_INSIGHTS_PATH)
    @router.get(f"{MARKET_INSIGHTS_PATH}/")
    def market_insights_index():
        return index_response(build_dir, base_path)

    return router
