import re
from pathlib import Path

from fastapi.testclient import TestClient

import TerraFin.interface.server as server_module


FRONTEND_SRC = Path(server_module.__file__).parent / "frontend" / "src"
BARE_APP_URL = re.compile(
    r"""(?:\bfetch\(|\bchartRequest\(|\bhref=\{?|location\.href\s*=|location\.assign\(|window\.open\(|\bconst\s+\w+\s*=)"""
    r"""\s*["'`]/|window\.location\.pathname"""
)


def test_page_assets_load_under_base_path() -> None:
    client = TestClient(server_module.create_app(base_path="/terrafin"))

    for page in ("terminal", "stock", "stock/AAPL", "market-insights", "watchlist", "calendar", "chart"):
        html = client.get(f"/terrafin/{page}").text
        assets = re.findall(r'(?:src|href)="(/[^"]+)"', html)
        assert assets, page
        for asset in assets:
            assert client.get(asset).status_code == 200, f"{page}: {asset}"


def test_frontend_urls_go_through_base_path_helper() -> None:
    bare = [
        f"{path.relative_to(FRONTEND_SRC)}: {match.group(0)}"
        for path in FRONTEND_SRC.rglob("*.ts*")
        if path.name != "basePath.ts"
        for match in BARE_APP_URL.finditer(path.read_text(encoding="utf-8"))
    ]

    assert not bare, "Wrap these in withBase() or appPath() from shared/basePath.ts: " + ", ".join(bare)
