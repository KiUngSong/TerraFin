"""Helpers for writing MarketState (newsletter / manual / scripts)."""

from typing import Any

from .contracts import MARKET_HORIZONS, is_live_data_key
from .flag import agent_memory_enabled
from .service import get_agent_memory_service


def upsert_market_claims(claims: list[dict[str, Any]], *, source: str = "newsletter") -> list[dict[str, Any]]:
    """Replace `source`'s MarketState snapshot with `claims`, each `{horizon, key, claim, as_of?, evidence?, rank?}`.

    Live-data keys and claims missing horizon, key or claim are skipped. A bad as_of or evidence item raises,
    and the batch writes nothing, as does a `regime` or `_cap_overflow` claim outside its one horizon.
    An empty batch keeps the previous snapshot.
    No-op while memory is off.
    """
    if not agent_memory_enabled():
        return []
    memory = get_agent_memory_service()
    out: list[dict[str, Any]] = []
    keep: set[tuple[str, str]] = set()
    # One transaction: a failure mid-batch leaves the previous snapshot whole.
    with memory.store.batch():
        for raw in claims:
            horizon = str(raw.get("horizon") or "").strip()
            key = str(raw.get("key") or "").strip()
            claim = str(raw.get("claim") or "").strip()
            if horizon not in MARKET_HORIZONS or not key or not claim:
                continue
            if is_live_data_key(key):
                continue
            keep.add((horizon, key))
            result = memory.put_market_state(
                horizon=horizon,  # type: ignore[arg-type]
                key=key,
                claim=claim,
                as_of=raw.get("as_of"),
                source=source,
                evidence=raw.get("evidence"),
                rank=raw.get("rank"),
                mirror=False,
            )
            out.append(result)
        memory.store.retire_market_keys_not_in_batch(source=source, keep=keep)
    memory._mirror()
    return out
