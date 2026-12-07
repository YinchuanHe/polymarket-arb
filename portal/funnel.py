"""The discovery funnel as the research notes record it.

The funnel is kept in research/IDEAS.md: a pool of ideas, the ones in backtest, the ones in paper and
the ones dropped, one Markdown table each. The portal reads that file from the public repository, so a
merged change to the pool shows here without a deploy. Only the tables under the headings below are
read; cells become plain text.
"""

from __future__ import annotations

import re

DEFAULT_URL = "https://raw.githubusercontent.com/YinchuanHe/polymarket-arb/trading-pipeline/research/IDEAS.md"
STAGES = (("Pool", "pool"), ("In backtest", "backtest"), ("In paper", "paper"), ("Dropped", "dropped"))
MAX_BYTES = 400_000
MAX_ROWS = 300
MAX_CELL = 700
LINK = re.compile(r"\[([^\]]*)\]\([^)]*\)")
RULE = re.compile(r":?-{3,}:?")


def cells(line: str) -> list[str]:
    return [LINK.sub(r"\1", cell).replace("`", "").strip()[:MAX_CELL] for cell in line.strip().strip("|").split("|")]


def parse(text: str) -> list[dict]:
    """One entry per funnel stage found, in the file's order: its key, heading, columns and rows."""
    found, key, heading, table = [], None, "", None
    for line in text.splitlines():
        if line.startswith("#"):
            heading = line.lstrip("#").strip()
            key = next((k for name, k in STAGES if heading.startswith(name)), None) if line.startswith("## ") else None
            table = None
        elif key and line.lstrip().startswith("|"):
            row = cells(line)
            if table is None:
                table = {"key": key, "name": heading, "columns": row, "rows": []}
                found.append(table)
            elif not all(RULE.fullmatch(cell) for cell in row) and len(row) == len(table["columns"]):
                if len(table["rows"]) < MAX_ROWS:
                    table["rows"].append(row)
        elif key and table is not None and not line.strip():
            key = None  # a stage is its first table
    return found


def pool_states(stages: list[dict]) -> dict[str, int]:
    """How many pool ideas are in each state: the word before the colon in the Status column."""
    pool = next((s for s in stages if s["key"] == "pool" and "Status" in s["columns"]), None)
    counts: dict[str, int] = {}
    if pool:
        column = pool["columns"].index("Status")
        for row in pool["rows"]:
            state = row[column].partition(":")[0].strip().lower() or "unstated"
            counts[state] = counts.get(state, 0) + 1
    return counts
