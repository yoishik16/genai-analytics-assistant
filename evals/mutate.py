"""Measures how many wrong queries the checks stop.

Each correct query in questions.yaml is broken in one mechanical way at a time. A broken query counts
only if it changes the result, so every case is really wrong. Then we see whether the checks stop it.
Some kinds of mistake are included that no check looks for, to show where the limits are.

    python -m evals.mutate

`errors` are refused by the database anyway. `silent` ones run and return a wrong answer.
"""

from __future__ import annotations

import json
import tempfile
from collections import defaultdict
from pathlib import Path

import sqlglot
import yaml
from sqlglot import exp

from assistant.dataset import QueryError, demo
from assistant.guard import check

HERE = Path(__file__).parent


def questions() -> list[dict]:
    return yaml.safe_load((HERE / "questions.yaml").read_text())


def drop_condition(tree, condition):
    """Removes one side of an AND, or the whole WHERE."""
    parent = condition.parent
    if isinstance(parent, exp.And):
        parent.replace((parent.right if parent.left is condition else parent.left).copy())
    elif isinstance(parent, exp.Where):
        parent.pop()


def breaks(sql: str):
    """Yields (kind of mistake, broken SQL)."""
    parse = lambda: sqlglot.parse_one(sql, dialect="sqlite")

    def each(find, change):
        for i in range(len(find(parse()))):
            tree = parse()
            change(tree, find(tree)[i])
            yield tree.sql(dialect="sqlite")

    canons = lambda t: [f for f in t.find_all(exp.Anonymous) if f.name.lower() == "canon"]
    conditions = lambda t: [c for w in t.find_all(exp.Where)
                            for c in (w.this.flatten() if isinstance(w.this, exp.And) else [w.this])]
    on_date = lambda t: [c for c in conditions(t) if "snapshot_date" in c.sql()]
    others = lambda t: [c for c in conditions(t) if "snapshot_date" not in c.sql()]
    convert = lambda t: [m for m in t.find_all(exp.Mul) if isinstance(m.right, exp.Case) and "weight_uom" in m.right.sql()]
    named = lambda t: [e.right for e in t.find_all(exp.EQ, exp.NEQ) if isinstance(e.right, exp.Literal) and e.right.is_string]
    columns = lambda t: list(t.find_all(exp.Column))
    compare = lambda t: list(t.find_all(exp.LT, exp.LTE))
    outer = lambda t: [t] if t.args.get("from_") and isinstance(t.args["from_"].this, exp.Table) else []

    def rename(_, column):
        column.this.set("this", column.name + "_id" if not column.name.endswith("_id") else column.name[:-3])

    def fan_out(tree, _):
        table = tree.args["from_"].this
        many = {"orders": ("order_lines", "order_id"), "sites": ("equipment", "site_id"), "items": ("order_lines", "sku"),
                "equipment": ("equipment_log", "equip_id"), "labour": ("equipment", "site_id"),
                "stock_snapshots": ("equipment", "site_id")}.get(table.name)
        if many and many[0] not in [t.name for t in tree.find_all(exp.Table)]:
            tree.join(f"{many[0]} AS extra", on=f"extra.{many[1]} = {table.alias_or_name}.{many[1]}", copy=False)

    yield from (("Inconsistent spelling ignored", s) for s in each(canons, lambda t, f: f.replace(f.expressions[1].copy())))
    yield from (("Weekly snapshots added up", s) for s in each(on_date, drop_condition))
    yield from (("Join repeats rows", s) for s in each(outer, fan_out))
    yield from (("Units not converted", s) for s in each(convert, lambda t, m: m.replace(m.left.copy())))
    yield from (("Filter value that does not exist", s) for s in each(named, lambda t, v: v.set("this", v.name + "s")))
    yield from (("Column that does not exist", s) for s in each(columns, rename))
    yield from (("Filter left out", s) for s in each(others, drop_condition))
    yield from (("Comparison the wrong way round", s) for s in each(compare, lambda t, c: c.replace(exp.GT(this=c.left.copy(), expression=c.right.copy()))))
    yield from (("Average in place of a sum", s) for s in each(lambda t: list(t.find_all(exp.Sum)), lambda t, a: a.replace(exp.Avg(this=a.this.copy()))))


def measure() -> dict:
    with tempfile.TemporaryDirectory() as folder:
        data = demo(folder)
        gold = {q["id"]: q["sql"] for q in questions() if "sql" in q}
        false_alarms = [name for name, sql in gold.items() if not check(sql, data).ok]
        tally = defaultdict(lambda: {"broken": 0, "database_error": 0, "silent": 0, "silent_stopped": 0, "missed": []})
        for name, sql in gold.items():
            right, seen = data.run(sql)[1], set()
            for kind, broken in breaks(sql):
                if broken in seen:
                    continue
                seen.add(broken)
                try:
                    if data.run(broken)[1] == right:
                        continue  # still correct, so not a mistake
                    refused = False
                except QueryError:
                    refused = True
                row = tally[kind]
                row["broken"] += 1
                stopped = not check(broken, data).ok
                row["database_error"] += refused
                row["silent"] += not refused
                row["silent_stopped"] += stopped and not refused
                if not stopped:
                    row["missed"].append({"question": name, "sql": broken})
    return {"correct_queries": len(gold), "false_alarms": false_alarms, "mistakes": dict(tally)}


if __name__ == "__main__":
    result = measure()
    (HERE / "mutation_results.json").write_text(json.dumps(result, indent=1) + "\n")
    print(f"{'Mistake':36}{'broken':>8}{'errors':>8}{'silent':>8}{'stopped':>9}")
    for kind, r in result["mistakes"].items():
        print(f"{kind:36}{r['broken']:>8}{r['database_error']:>8}{r['silent']:>8}{r['silent_stopped']:>9}")
    print(f"Correct queries wrongly stopped: {len(result['false_alarms'])} of {result['correct_queries']}")
