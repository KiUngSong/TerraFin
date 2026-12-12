"""TerraFin agent memory: MarketState + Holdings + Interests, Working/Full access."""

from .contracts import (
    OVERFLOW_KEY,
    REGIME_KEY,
    Holding,
    InterestNote,
    MarketStateItem,
    is_live_data_key,
)
from .extractor import HoldingUtterance, extract_holdings, parse_facts
from .flag import (
    MEMORY_ENABLED_ENV,
    MEMORY_TOOL_NAMES,
    AgentMemoryDisabledError,
    agent_memory_enabled,
)
from .service import AgentMemoryService, get_agent_memory_service, reset_agent_memory_service_for_tests
from .store import MemoryStore
from .writers import upsert_market_claims


__all__ = [
    "AgentMemoryService",
    "Holding",
    "InterestNote",
    "MarketStateItem",
    "MemoryStore",
    "OVERFLOW_KEY",
    "REGIME_KEY",
    "HoldingUtterance",
    "extract_holdings",
    "parse_facts",
    "is_live_data_key",
    "AgentMemoryDisabledError",
    "MEMORY_ENABLED_ENV",
    "MEMORY_TOOL_NAMES",
    "agent_memory_enabled",
    "get_agent_memory_service",
    "reset_agent_memory_service_for_tests",
    "upsert_market_claims",
]
