import os

import pytest


# Blank before any TerraFin import: dotenv never overrides a set key, so no test or late mirror thread reaches the live Mongo in `.env`.
for _key in ("TERRAFIN_MONGODB_URI", "MONGODB_URI"):
    os.environ[_key] = ""

from TerraFin.agent.memory import reset_agent_memory_service_for_tests  # noqa: E402
from TerraFin.agent.memory.flag import MEMORY_ENABLED_ENV  # noqa: E402
from TerraFin.env import ensure_runtime_env_loaded  # noqa: E402


# The one-time `.env` load happens now, while the URIs are blank, so a test that deletes them later cannot pull them back.
ensure_runtime_env_loaded()


# A developer's .env may turn memory on; a test that needs memory sets the flag itself.
@pytest.fixture(autouse=True)
def _memory_off_unless_the_test_turns_it_on(monkeypatch):
    monkeypatch.setenv(MEMORY_ENABLED_ENV, "0")


# A test that installs its own memory service never leaks it into the next test, even when it fails.
@pytest.fixture(autouse=True)
def _drop_the_memory_service_after_each_test():
    yield
    reset_agent_memory_service_for_tests(None)


# No test reaches the live newsletter feed; a test of the feed serves its own.
@pytest.fixture(autouse=True)
def _newsletter_feed_off(monkeypatch):
    monkeypatch.setenv("TERRAFIN_MEMORY_NEWSLETTER_URL", "off")


# The repo `.env` may name a live Mongo; a test's memory rows never reach it.
@pytest.fixture(autouse=True)
def _memory_mirror_off(monkeypatch):
    monkeypatch.setattr("TerraFin.agent.memory.service.mirror_configured", lambda: False)
