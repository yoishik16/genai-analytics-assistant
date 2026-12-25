"""Scores the live assistant on questions.yaml, with and without the checks. Uses your API key.

    python -m evals.agent_eval            # with checks
    python -m evals.agent_eval --no-checks
"""

from __future__ import annotations

import json
import sys
import tempfile
from pathlib import Path

from assistant.core import MODEL, Assistant, ModelStopped, claude
from assistant.dataset import demo

from .mutate import questions


def same_result(got: list[tuple], want: list[tuple]) -> bool:
    """True if every expected column appears in the answer, in any column or row order. Extra columns are fine.

    Shares count as equal whether written as 0.42 or 42.0, and numbers may differ by rounding.
    """
    if len(got) != len(want):
        return False
    if not want:
        return True

    def close(a, b):
        if not isinstance(a, (int, float)) or not isinstance(b, (int, float)):
            return str(a).strip().lower() == str(b).strip().lower()
        return any(abs(a * scale - b) <= max(0.051, abs(b) * 0.001) for scale in (1, 100))

    # Match rows one by one, so that values must line up within a row and not only per column.
    def row_fits(have, need):
        return all(any(close(h, n) for h in have) for n in need)

    left = list(got)
    for need in want:
        match = next((r for r in left if row_fits(r, need)), None)
        if match is None:
            return False
        left.remove(match)
    return True


def main():
    checks = "--no-checks" not in sys.argv
    with tempfile.TemporaryDirectory() as folder:
        data = demo(folder)
        assistant, results = Assistant(data, claude(), checks), []
        for q in questions():
            want = q.get("kind", "query")
            try:
                answer = assistant.ask(q["ask"])
                right = answer.kind == want and (want != "query" or same_result(answer.rows, data.run(q["sql"])[1]))
                results.append({"id": q["id"], "right": right, "kind": answer.kind, "drafts": len(answer.attempts),
                                "sql": answer.sql, "text": answer.text})
            except ModelStopped as exc:
                results.append({"id": q["id"], "right": False, "kind": "stopped", "drafts": 0, "sql": "", "text": str(exc)})
            print("ok  " if results[-1]["right"] else "MISS", q["id"], flush=True)
    score = sum(r["right"] for r in results)
    print(f"{score} of {len(results)} right, checks {'on' if checks else 'off'}, {MODEL}")
    name = f"agent_results_{'checks' if checks else 'no_checks'}.json"
    (Path(__file__).parent / name).write_text(json.dumps({"model": MODEL, "score": score, "results": results}, indent=1) + "\n")


if __name__ == "__main__":
    main()
