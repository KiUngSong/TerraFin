"""Optional write-only Mongo backup of agent memory rows. SQLite stays the source of truth."""

import logging
import os
from typing import Any

from TerraFin.configuration import load_terrafin_config


_logger = logging.getLogger(__name__)

# One client per URI for the process: a client owns a connection pool.
_CLIENTS: dict[str, Any] = {}


def _memory_mongo_settings() -> tuple[str | None, str, str]:
    config = load_terrafin_config()
    uri = config.watchlist.uri
    database = (
        os.environ.get("TERRAFIN_MEMORY_MONGODB_DATABASE", "").strip()
        or config.watchlist.database
        or "terrafin_status_db"
    )
    collection = os.environ.get("TERRAFIN_MEMORY_MONGODB_COLLECTION", "").strip() or "agent_memory"
    return uri, database, collection


def mirror_configured() -> bool:
    """Whether a Mongo URI is set for the memory mirror."""
    return bool(_memory_mongo_settings()[0])


def mirror_upsert(records: list[dict[str, Any]]) -> dict[str, Any]:
    """Best-effort upsert of memory rows in any status, so a superseded or closed row lands as such. No-op when URI unset."""
    uri, database, collection_name = _memory_mongo_settings()
    if not uri:
        return {"mirrored": False, "reason": "no_mongodb_uri", "count": 0}
    if not records:
        return {"mirrored": True, "count": 0}
    try:
        from pymongo import MongoClient, UpdateOne
    except ImportError:
        return {"mirrored": False, "reason": "pymongo_missing", "count": 0}
    try:
        client = _CLIENTS.get(uri)
        if client is None:
            client = _CLIENTS[uri] = MongoClient(uri, serverSelectionTimeoutMS=2000)
        operations = []
        for record in records:
            record_id = str(record.get("id") or "").strip()
            if not record_id:
                continue
            doc = dict(record)
            doc["_id"] = record_id
            operations.append(UpdateOne({"_id": record_id}, {"$set": doc}, upsert=True))
        if operations:
            client[database][collection_name].bulk_write(operations, ordered=False)
        return {"mirrored": True, "count": len(operations), "database": database, "collection": collection_name}
    except Exception as exc:  # noqa: BLE001 - a failed mirror leaves the rows pending
        _logger.warning("memory mongo mirror failed: %s", exc)
        return {"mirrored": False, "reason": str(exc), "count": 0}
