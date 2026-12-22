from pydantic import BaseModel


class BreadthMetric(BaseModel):
    label: str
    value: str
    tone: str


class MarketBreadthResponse(BaseModel):
    metrics: list[BreadthMetric]


class NewHighsGroup(BaseModel):
    name: str
    count: int
    members: int
    pct: float
    tickers: list[str] = []
    subIndustries: list["NewHighsGroup"] = []


class NewHighsDay(BaseModel):
    date: str
    count: int


class NewHighsResponse(BaseModel):
    """S&P 500 members that set a 52-week high.

    ``days`` counts each of the last five sessions. ``sectors`` groups the members with a
    high in any of them by GICS sector, then sub-industry.
    """

    asOf: str | None = None
    basketSize: int = 0
    days: list[NewHighsDay] = []
    sectors: list[NewHighsGroup] = []


class TrailingForwardPeHistoryPoint(BaseModel):
    date: str
    value: float


class TrailingForwardPeSpreadResponse(BaseModel):
    date: str = ""
    summary: dict = {}
    coverage: dict = {}
    history: list[TrailingForwardPeHistoryPoint] = []
