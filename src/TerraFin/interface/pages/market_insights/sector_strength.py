"""Volatility-adjusted relative strength of the S&P 500 sectors, their sub-sector ETFs and Korean themes."""

from concurrent.futures import ThreadPoolExecutor
from typing import Any

from TerraFin.analytics.analysis.risk.returns import extract_close_series
from TerraFin.analytics.analysis.technical import rsi_wilder, vol_adjusted_return
from TerraFin.data import get_data_factory
from TerraFin.data.providers.market.yfinance import TransientMarketDataError


WINDOWS: dict[str, int] = {"1W": 5, "1M": 21, "3M": 63, "6M": 126, "1Y": 252, "3Y": 756, "5Y": 1260}

BENCHMARK = ("SPY", "S&P 500")

# Each sector ETF under its GICS sector name, then the sub-sector ETFs shown under it.
SECTORS: list[tuple[str, str, list[tuple[str, str]]]] = [
    ("XLK", "Information Technology", [
        ("SOXX", "Semiconductors"),
        ("IGV", "Software"),
        ("SKYY", "Cloud Computing"),
        ("CIBR", "Cybersecurity"),
        ("AIQ", "AI & Big Data"),
        ("DRAM", "Memory Chips"),
        ("QTUM", "Quantum Computing"),
    ]),
    ("XLC", "Communication Services", [
        ("IYZ", "Telecom Services"),
        ("XTL", "Telecom"),
        ("ESPO", "Video Games & eSports"),
        ("BETZ", "Sports Betting"),
        ("SOCL", "Social Media"),
    ]),
    ("XLY", "Consumer Discretionary", [
        ("XRT", "Retail"),
        ("IBUY", "Online Retail"),
        ("PEJ", "Leisure & Entertainment"),
        ("ITB", "Homebuilders"),
        ("IDRV", "Self-Driving & EVs"),
        ("PAWZ", "Pet Care"),
    ]),
    ("XLP", "Consumer Staples", []),
    ("XLE", "Energy", [
        ("IEO", "Oil & Gas E&P"),
        ("OIH", "Oil Services"),
        ("CRAK", "Refiners"),
        ("AMLP", "Midstream MLPs"),
        ("URA", "Uranium"),
        ("QCLN", "Clean Energy"),
        ("TAN", "Solar"),
        ("FAN", "Wind"),
    ]),
    ("XLF", "Financials", [
        ("KBWB", "Large Banks"),
        ("KRE", "Regional Banks"),
        ("KIE", "Insurance"),
        ("KBWP", "P&C Insurance"),
        ("KCE", "Capital Markets"),
        ("IPAY", "Digital Payments"),
        ("WGMI", "Bitcoin Miners"),
        ("EUFN", "Europe Financials"),
    ]),
    ("XLV", "Health Care", [
        ("IBB", "Biotech"),
        ("XBI", "Biotech (Equal Weight)"),
        ("IHE", "Pharmaceuticals"),
        ("IHI", "Medical Devices"),
        ("XHS", "Health Care Services"),
        ("IBRN", "Neuroscience"),
        ("ARKG", "Genomics"),
    ]),
    ("XLI", "Industrials", [
        ("ITA", "Aerospace & Defense"),
        ("SHLD", "Defense Tech"),
        ("UFO", "Space"),
        ("BOTZ", "Robotics & AI"),
        ("KOID", "Humanoid Robots"),
        ("PAVE", "Infrastructure"),
        ("IYT", "Transportation"),
        ("JETS", "Airlines"),
        ("BOAT", "Shipping"),
    ]),
    ("XLB", "Materials", [
        ("XME", "Metals & Mining"),
        ("GDX", "Gold Miners"),
        ("SIL", "Silver Miners"),
        ("COPX", "Copper Miners"),
        ("SLX", "Steel"),
        ("REMX", "Rare Earths"),
        ("LIT", "Lithium & Batteries"),
    ]),
    ("XLRE", "Real Estate", [
        ("REM", "Mortgage REITs"),
        ("INDS", "Industrial REITs"),
        ("DTCR", "Data Centers"),
        ("REZ", "Residential REITs"),
    ]),
    ("XLU", "Utilities", [
        ("POWR", "Power Infrastructure"),
        ("GRID", "Smart Grid"),
        ("NLR", "Nuclear"),
        ("UTES", "Utilities (Active)"),
    ]),
]

KOREA: tuple[str, str, list[tuple[str, str]]] = ("069500.KS", "South Korea", [
    ("091160.KS", "Semiconductors"),
    ("305720.KS", "Batteries"),
    ("466920.KS", "Shipbuilding"),
    ("449450.KS", "Defense"),
    ("434730.KS", "Nuclear"),
    ("487240.KS", "Power Equipment"),
    ("445290.KS", "Robotics"),
    ("244580.KS", "Biotech"),
    ("091180.KS", "Autos"),
    ("091170.KS", "Banks"),
    ("102970.KS", "Brokerages"),
    ("228790.KS", "Cosmetics"),
])

_FETCH_WORKERS = 8


def _closes(symbol: str) -> tuple[list[float], str | None]:
    # A closed fund or a throttled fetch leaves only that row blank and lists it under "missing".
    try:
        series = extract_close_series(get_data_factory().get_market_data(symbol))
    except (ValueError, TransientMarketDataError):
        return [], None
    if series.empty:
        return [], None
    return series.tolist(), series.index[-1].date().isoformat()


def _row(symbol: str, name: str, closes: list[float]) -> dict[str, Any]:
    _, rsi_values = rsi_wilder(closes, 14)
    return {
        "symbol": symbol,
        "name": name,
        "scores": {label: vol_adjusted_return(closes, bars) for label, bars in WINDOWS.items()},
        "rsi14": rsi_values[-1] if rsi_values else None,
    }


def build_sector_strength_payload() -> dict[str, Any]:
    """Score every sector, sub-sector and Korean theme ETF over each window, plus its 14-day Wilder RSI.

    A score is the window's return divided by the annualized realized volatility over the
    same window. A window longer than the ETF's history scores ``None``.
    """
    groups = [*SECTORS, KOREA]
    universe = [BENCHMARK] + [(s, n) for s, n, _ in groups] + [sub for *_, subs in groups for sub in subs]
    with ThreadPoolExecutor(max_workers=_FETCH_WORKERS) as pool:
        fetched = dict(zip((s for s, _ in universe), pool.map(lambda item: _closes(item[0]), universe)))
    rows = {symbol: _row(symbol, name, fetched[symbol][0]) for symbol, name in universe}
    *sectors, korea = [{**rows[symbol], "subsectors": [rows[sub] for sub, _ in subs]} for symbol, _, subs in groups]
    return {
        "asOf": fetched[BENCHMARK[0]][1],
        "windows": list(WINDOWS),
        "benchmark": rows[BENCHMARK[0]],
        "sectors": sectors,
        "korea": korea,
        "missing": sorted(symbol for symbol, (closes, _) in fetched.items() if not closes),
    }
