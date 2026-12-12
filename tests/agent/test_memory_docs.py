"""The agent-memory docs read as reference docs and match the code they describe."""

import re
from pathlib import Path

import pytest

from TerraFin.agent.memory import MEMORY_TOOL_NAMES
from TerraFin.agent.memory.projector import DEFAULT_WORKING_MEMORY_CHAR_BUDGET, project_working_memory
from TerraFin.agent.memory.store import MemoryStore


DOCS = Path(__file__).resolve().parents[2] / "docs" / "harness"
MEMORY_DOCS = (DOCS / "memory.md", DOCS / "memory-design.md")

DIARY_MARKERS = (
    ("a dated heading", re.compile(r"^#{1,6} .*\b\d{4}-\d{2}(-\d{2})?\b", re.MULTILINE)),
    ("locked", re.compile(r"\blocked\b", re.IGNORECASE)),
    ("v1", re.compile(r"\bv1\b", re.IGNORECASE)),
    ("phase", re.compile(r"\bphase\b", re.IGNORECASE)),
    ("plan c", re.compile(r"\bplan c\b", re.IGNORECASE)),
    ("a Status: line", re.compile(r"^\W*Status\W*:", re.MULTILINE | re.IGNORECASE)),
)


@pytest.mark.parametrize("doc", MEMORY_DOCS, ids=lambda path: path.name)
def test_memory_docs_carry_no_diary_markers(doc: Path) -> None:
    text = doc.read_text(encoding="utf-8")
    found = [f"{label}: {match.group(0).strip()!r}" for label, pattern in DIARY_MARKERS for match in pattern.finditer(text)]
    assert not found, f"{doc.name} reads like a status report: {found}"


def test_memory_doc_tool_table_matches_the_code() -> None:
    text = (DOCS / "memory.md").read_text(encoding="utf-8")
    surfaces = text.split("## Surfaces", 1)[1].split("\n## ", 1)[0]
    table_tools = set(re.findall(r"^\| `([a-z_]+)` \|", surfaces, re.MULTILINE))
    assert table_tools == MEMORY_TOOL_NAMES


def test_memory_docs_state_the_budget_once_and_match_the_code(tmp_path: Path) -> None:
    store = MemoryStore(tmp_path / "memory.sqlite3")
    # An empty store's note outruns these budgets, so each one forces the hard trim.
    overshoot = max(len(project_working_memory(store, char_budget=budget)) - budget for budget in range(200, 260))
    budget = DEFAULT_WORKING_MEMORY_CHAR_BUDGET
    statement = (
        f"- The overview is at most {budget} characters (`DEFAULT_WORKING_MEMORY_CHAR_BUDGET`),\n"
        f"  or {budget + overshoot} after a hard trim."
    )
    texts = [doc.read_text(encoding="utf-8") for doc in MEMORY_DOCS]
    assert sum(len(re.findall(rf"\b{budget}\b", text)) for text in texts) == 1
    assert statement in texts[0]
