"""One filing's consolidated statements as filed: the quarter rules SEC and DART share, and the ticker dispatch.

A line is `{label, concept, value, total, unit, balance}`. `balance` names a stock shown in the cash flow statement
(opening and closing cash), lines sharing it form one group; it is None for a flow.
"""

import re
from difflib import SequenceMatcher
from typing import Any


FIRST_QUARTER = "quarter: year to date is the quarter"
LATER_QUARTER = "quarter: this filing's year to date minus the previous filing's"

_KRX_CODE = re.compile(r"\d{6}(?:\.(?:KS|KQ))?", re.IGNORECASE)
# A Korean note reference after a label: "현금및현금성자산 (주3,26)".
NOTE_REF = re.compile(r"\s*\(주(?:석)?\s*[\d,.\s\-]+\)")


def label_key(label: str) -> str:
    """A label without note references or spacing, for matching across filings."""
    return re.sub(r"\s+", "", NOTE_REF.sub("", label))


def _match(line: dict, prior: list[dict], used: set[int], concepts: set[str]) -> int | None:
    """The prior line's index by concept and label, then concept, then label."""
    key = label_key(line["label"])
    for same in (
        lambda p: line["concept"] and p["concept"] == line["concept"] and label_key(p["label"]) == key,
        lambda p: line["concept"] and p["concept"] == line["concept"],
        # A label matches only a prior line whose concept this filing no longer uses.
        lambda p: label_key(p["label"]) == key and p["concept"] not in concepts,
    ):
        for i, p in enumerate(prior):
            if i not in used and not p["balance"] and same(p):
                used.add(i)
                return i
    return None


# How alike two labels must be for a renamed line without a concept to pair with its previous name.
_RENAMED = 0.75
# Flow directions in a Korean label; a renamed line keeps them ("증가" never pairs with "감소" or a net line).
_DIRECTIONS = re.compile(r"증가|감소|취득|처분|차입|상환|발행|유입|유출|지급|수취|납부|회수|대여")


def _renamed(
    current: list[dict], prior: list[dict], unmatched: list[int], used: set[int], pairs: dict[int, int]
) -> None:
    """Pair lines without a concept that were renamed, in place: an unmatched line and an unused prior line in the
    same section (between the prior totals the matched totals around it took), with the same direction words and a
    label alike above `_RENAMED`; most alike pairs first. Lines can move within a section from one filing to the
    next."""
    totals = {j: i for j, i in pairs.items() if current[j]["total"]}
    candidates = []
    for k in unmatched:
        if current[k]["balance"] or current[k]["concept"]:
            continue
        before = max((i for j, i in totals.items() if j < k), default=-1)
        after = min((i for j, i in totals.items() if j > k), default=len(prior))
        key = label_key(current[k]["label"])
        for i in range(before + 1, after):
            p = prior[i]
            if i in used or p["balance"] or p["concept"]:
                continue
            other = label_key(p["label"])
            if set(_DIRECTIONS.findall(key)) != set(_DIRECTIONS.findall(other)):
                continue
            ratio = SequenceMatcher(None, key, other).ratio()
            if ratio >= _RENAMED:
                candidates.append((ratio, k, i))
    for _, k, i in sorted(candidates, reverse=True):
        if k in pairs or i in used:
            continue
        pairs[k] = i
        used.add(i)
        unmatched.remove(k)


def quarter_lines(current: list[dict], prior: list[dict]) -> tuple[list[dict], list[dict]]:
    """This filing's year to date less the previous filing's, line by line, and the lines with no prior match.

    An opening balance (the first of a balance group shown twice) becomes the prior filing's closing one. A line the
    previous filing had and this one dropped is zero this year to date, so its quarter is minus its previous year to
    date; without it, a renamed line breaks its total."""
    current = [dict(line) for line in current]
    used: set[int] = set()
    pairs: dict[int, int] = {}
    unmatched: list[int] = []
    concepts = {line["concept"] for line in current if line["concept"]}
    for k, line in enumerate(current):
        if line["balance"]:
            group = [x for x in current if x["balance"] == line["balance"]]
            if len(group) > 1 and group[0] is line:
                closing = [p for p in prior if p["balance"] == line["balance"]]
                if closing:
                    line["value"] = closing[-1]["value"]
                else:
                    unmatched.append(k)
            continue
        i = _match(line, prior, used, concepts)
        if i is None:
            unmatched.append(k)
        else:
            pairs[k] = i
    _renamed(current, prior, unmatched, used, pairs)
    for k, i in pairs.items():
        current[k]["value"] -= prior[i]["value"]
    current += [
        p | {"value": -p["value"], "previous_only": True}
        for i, p in enumerate(prior)
        if i not in used and not p["balance"] and not p["total"]
    ]
    return current, [{"label": current[k]["label"], "concept": current[k]["concept"]} for k in unmatched]


def _out(line: dict) -> dict:
    value = round(line["value"], 6)
    out = {
        "label": line["label"],
        "concept": line["concept"],
        "value": int(value) if value == int(value) else value,
        "total": line["total"],
    }
    out |= {"unit": line["unit"]} if line["unit"] else {}
    return out | ({"previous_only": True} if line.get("previous_only") else {})


def filed_payload(
    ticker: str,
    period_end: str,
    currency: str,
    filing: dict[str, str],
    statements: dict[str, list[dict]],
    prior_cash_flow: list[dict] | None,
) -> dict[str, Any]:
    """The filed statements in millions; cash flow becomes the quarter when a previous filing's lines are given."""
    cash_flow, unmatched = statements["cash_flow"], []
    if prior_cash_flow is not None:
        cash_flow, unmatched = quarter_lines(cash_flow, prior_cash_flow)
    return {
        "ticker": ticker,
        "period_end": period_end,
        "currency": currency,
        "unit": "millions",
        "filing": filing,
        "statements": {
            "income": [_out(x) for x in statements["income"]],
            "balance": [_out(x) for x in statements["balance"]],
            "cash_flow": [_out(x) for x in cash_flow],
        },
        "cash_flow_basis": FIRST_QUARTER if prior_cash_flow is None else LATER_QUARTER,
        "unmatched_prior": unmatched,
    }


def get_filed_statements(ticker: str, period_end: str) -> dict[str, Any]:
    """A quarter's consolidated statements as filed: a 6-digit KRX code reads DART, any other ticker SEC EDGAR."""
    if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", period_end.strip()):
        raise ValueError(f"period_end '{period_end}' must be a quarter-end date as YYYY-MM-DD, e.g. 2026-09-30.")
    period_end = period_end.strip()
    if _KRX_CODE.fullmatch(ticker.strip()):
        from .dart.statements import get_dart_filed_statements

        return get_dart_filed_statements(ticker, period_end)
    from .sec_edgar.statements import get_sec_filed_statements

    return get_sec_filed_statements(ticker, period_end)
