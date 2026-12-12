"""Product switch for agent memory: off unless ``TERRAFIN_AGENT_MEMORY_ENABLED`` is 1, true, yes or on.

While off, the hosted turn injects and captures nothing, the memory tools are hidden and refuse,
the newsletter writer does nothing and the HTTP routes answer 503. `MemoryStore` itself always works.
"""

import os


MEMORY_ENABLED_ENV = "TERRAFIN_AGENT_MEMORY_ENABLED"

_TRUTHY = frozenset({"1", "true", "yes", "on"})

MEMORY_TOOL_NAMES = frozenset(
    {
        "market_state",
        "holdings_snapshot",
        "interests_snapshot",
        "research_notes",
        "memory_get",
        "remember_holding",
        "close_holding",
        "remember_interest",
        "forget_interest",
        "retire_market_claim",
        "put_market_state",
        "working_memory",
    }
)


class AgentMemoryDisabledError(RuntimeError):
    """Raised when a product path is called while memory is off."""

    def __init__(self) -> None:
        super().__init__("Agent memory is disabled. Set TERRAFIN_AGENT_MEMORY_ENABLED=1 to enable.")


def agent_memory_enabled() -> bool:
    raw = os.environ.get(MEMORY_ENABLED_ENV, "0").strip().lower()
    return raw in _TRUTHY
