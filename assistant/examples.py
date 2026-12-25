"""Prepared examples: hand-written drafts sent through the real checks and database."""

from __future__ import annotations

import re
from pathlib import Path

import yaml

from .core import Answer, Draft, answer_from
from .dataset import Dataset

EXAMPLES = {e["ask"]: e for e in yaml.safe_load((Path(__file__).parent / "examples.yaml").read_text())}


def play(question: str, data: Dataset) -> Answer:
    example, attempts = EXAMPLES[question], []
    chart = {"type": "none", "x": "", "y": "", "series": ""} | example.get("chart", {})
    for sql in example["drafts"]:
        draft = Draft(kind="query", message="", sql=sql.strip(), reading=example.get("reading", ""),
                      chart=chart["type"], x=chart["x"], y=chart["y"], series=chart["series"])
        answer = answer_from(question, draft, data)
        attempts += answer.attempts
    if "cannot" in example:
        return Answer(question, "cannot", example["cannot"], attempts=attempts)
    answer.attempts = attempts
    answer.text = _fill(example["summary"], answer)
    return answer


def _fill(template: str, answer: Answer) -> str:
    """Fills {row.column} from the result, so a summary cannot drift from the data."""
    rows = [dict(zip(answer.columns, r, strict=True)) for r in answer.rows]
    return re.sub(r"\{(-?\d+)\.(\w+)\}", lambda m: f"{rows[int(m[1])][m[2]]:,}" if not isinstance(rows[int(m[1])][m[2]], str)
                  else rows[int(m[1])][m[2]], template)
