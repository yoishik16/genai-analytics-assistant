"""Loads a database, profiles every column, and describes the result for the model and the checks."""

from __future__ import annotations

import re
import sqlite3
import time
from collections import defaultdict
from dataclasses import dataclass, field
from itertools import combinations
from pathlib import Path

import yaml

MAX_ROWS = 500
MAX_SECONDS = 5
FEW_VALUES = 40

_READ_ONLY = {sqlite3.SQLITE_SELECT, sqlite3.SQLITE_READ, sqlite3.SQLITE_FUNCTION, sqlite3.SQLITE_RECURSIVE}


@dataclass
class Column:
    name: str
    type: str
    about: str = ""
    nulls: int = 0
    null_means: str = ""
    values: list | None = None          # every distinct value, when there are few
    span: tuple = ()                    # first and last, for dates
    clean: dict[str, str] = field(default_factory=dict)   # raw spelling -> agreed spelling, if inconsistent
    codes: dict = field(default_factory=dict)             # code -> meaning, where documented
    unknown_codes: list = field(default_factory=list)
    unit_column: str = ""
    to_base: dict = field(default_factory=dict)

    @property
    def groups(self) -> dict[str, list[str]]:
        out = defaultdict(list)
        for raw, clean in self.clean.items():
            out[clean].append(raw)
        return dict(out)


@dataclass
class Table:
    name: str
    rows: int
    columns: dict[str, Column]
    keys: list[tuple[str, ...]]
    about: str = ""
    snapshot: str = ""


class QueryError(Exception):
    pass


class Dataset:
    def __init__(self, path: Path | str, catalog: dict | None = None):
        self.path = Path(path)
        catalog = catalog or {}
        self.title = catalog.get("title", self.path.stem)
        with self._connect() as db:
            names = [r[0] for r in db.execute(
                "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%' ORDER BY rowid")]
            self.tables = {n: _profile(db, n, (catalog.get("tables") or {}).get(n) or {}) for n in names}

    def _connect(self) -> sqlite3.Connection:
        return sqlite3.connect(f"{self.path.resolve().as_uri()}?mode=ro", uri=True)

    def canon(self, column: str, value):
        """SQL function: the agreed spelling of a value, for example canon('orders.status', status)."""
        table, _, name = column.partition(".")
        return self.tables[table].columns[name].clean.get(value, value)

    def run(self, sql: str) -> tuple[list[str], list[tuple], bool]:
        """Runs one query on a read-only connection. Returns columns, rows and whether rows were cut."""
        db = self._connect()
        try:
            db.create_function("canon", 2, self.canon, deterministic=True)
            db.setlimit(sqlite3.SQLITE_LIMIT_LENGTH, 1_000_000)
            db.set_authorizer(lambda action, a, b, *_: sqlite3.SQLITE_OK
                              if action in _READ_ONLY and (b or "").lower() != "load_extension"
                              else sqlite3.SQLITE_DENY)
            deadline = time.monotonic() + MAX_SECONDS
            db.set_progress_handler(lambda: time.monotonic() > deadline, 10_000)
            cursor = db.execute(sql)
            rows = cursor.fetchmany(MAX_ROWS + 1)
            return [d[0] for d in cursor.description], rows[:MAX_ROWS], len(rows) > MAX_ROWS
        except sqlite3.Error as exc:
            slow = "interrupted" in str(exc)
            raise QueryError(f"Stopped after {MAX_SECONDS} seconds" if slow else str(exc)) from exc
        finally:
            db.close()

    def describe(self) -> str:
        """The schema, as the model sees it."""
        out = []
        for t in self.tables.values():
            out.append(f"\n{t.name} ({t.rows:,} rows). {t.about}".rstrip())
            if t.keys:
                out.append(f"  one row per: {', '.join(t.keys[0])}")
            if t.snapshot:
                out.append(f"  repeats on every {t.snapshot}: use one date, or group by {t.snapshot}")
            for c in t.columns.values():
                bits = [c.about.rstrip(".")] if c.about else []
                if c.clean:
                    bits.append(f"INCONSISTENT SPELLING, use canon('{t.name}.{c.name}', {c.name}), which returns one of: "
                                + ", ".join(repr(v) for v in c.groups))
                elif c.codes or c.unknown_codes:
                    known = [f"{k} = {v}" for k, v in c.codes.items()]
                    bits.append("codes: " + "; ".join(known + [f"{k} = MEANING UNKNOWN" for k in c.unknown_codes]))
                elif c.span:
                    bits.append(f"from {c.span[0]} to {c.span[1]}")
                elif c.values and c.type == "TEXT":
                    more = ", ..." if len(c.values) > 8 else ""
                    bits.append("values: " + ", ".join(repr(v) for v in c.values[:8]) + more)
                if c.unit_column:
                    bits.append(f"MIXED UNITS, convert using {c.unit_column}")
                if c.nulls:
                    bits.append(f"{c.nulls / t.rows:.0%} missing" + (f", meaning {c.null_means}" if c.null_means else ""))
                out.append(f"  - {c.name} {c.type}" + (f": {'. '.join(bits)}" if bits else ""))
        return "\n".join(out).strip()


def _profile(db: sqlite3.Connection, table: str, notes: dict) -> Table:
    q = lambda name: '"' + name.replace('"', '""') + '"'
    total = db.execute(f"SELECT COUNT(*) FROM {q(table)}").fetchone()[0]
    info = db.execute(f"PRAGMA table_info({q(table)})").fetchall()
    columns, distinct = {}, {}
    for _, name, type_, *_ in info:
        extra = (notes.get("columns") or {}).get(name) or {}
        extra = {"about": extra} if isinstance(extra, str) else extra
        filled, distinct[name] = db.execute(f"SELECT COUNT({q(name)}), COUNT(DISTINCT {q(name)}) FROM {q(table)}").fetchone()
        col = Column(name, type_.upper() or "TEXT", extra.get("about", ""), total - filled, extra.get("null_means", ""),
                     unit_column=extra.get("unit_column", ""), to_base=extra.get("to_base", {}))
        if distinct[name] <= FEW_VALUES:
            counts = dict(db.execute(f"SELECT {q(name)}, COUNT(*) FROM {q(table)} WHERE {q(name)} IS NOT NULL "
                                     f"GROUP BY 1 ORDER BY 2 DESC, 1").fetchall())
            col.values = list(counts)
            if col.type == "TEXT":
                col.clean = _spellings(counts, extra.get("same_as", {}))
            elif "INT" in col.type and ("codes" in extra or re.search(r"(_cd|_code|_flag|_type)$", name.lower())):
                col.codes = extra.get("codes", {})
                col.unknown_codes = sorted(set(counts) - set(col.codes))
        low, high = db.execute(f"SELECT MIN({q(name)}), MAX({q(name)}) FROM {q(table)}").fetchone()
        if all(re.match(r"\d{4}-\d\d-\d\d", str(v)) for v in (low, high)):
            col.span = (low, high)
        columns[name] = col
    for name, col in columns.items():
        partner = re.sub(r"(uom|units?)$", "", name.lower()).rstrip("_")
        if partner != name.lower() and col.type == "TEXT" and len(col.groups or col.values or []) > 1:
            for other in columns.values():
                if other.type in ("REAL", "INTEGER") and partner and partner in other.name.lower() and not other.unit_column:
                    other.unit_column = name
    snapshot = notes.get("snapshot") or next((n for n in columns if re.match(r"(snapshot|as_of)", n.lower())), "")
    declared = tuple(r[1] for r in sorted((r for r in info if r[5]), key=lambda r: r[5]))
    return Table(table, total, columns, [declared] if declared else _find_keys(db, table, columns, distinct, total, q),
                 notes.get("about", ""), snapshot)


def _spellings(counts: dict[str, int], same_as: dict[str, list[str]]) -> dict[str, str]:
    """Maps each raw value to one spelling, or returns {} when the column is already consistent."""
    key = lambda v: re.sub(r"[^a-z0-9]", "", str(v).lower().replace("&", "and")) or str(v)
    alias = {key(a): key(name) for name, others in same_as.items() for a in others}
    groups = defaultdict(list)
    for value in counts:
        groups[alias.get(key(value), key(value))].append(value)
    if all(len(g) == 1 for g in groups.values()):
        return {}
    agreed = {key(name): name for name in same_as}
    return {raw: agreed.get(k, max(g, key=lambda v: counts[v])) for k, g in groups.items() for raw in g}


def _find_keys(db, table, columns, distinct, total, q) -> list[tuple[str, ...]]:
    whole = [n for n, c in columns.items() if not c.nulls and c.type != "REAL"]
    single = [(n,) for n in whole if total and distinct[n] == total]
    if single or not total:
        return single
    for size in (2, 3):
        for combo in combinations(whole[:6], size):
            names = ", ".join(q(n) for n in combo)
            if db.execute(f"SELECT COUNT(*) FROM (SELECT DISTINCT {names} FROM {q(table)})").fetchone()[0] == total:
                return [combo]
    return []


def demo(folder: Path | str) -> Dataset:
    from . import sample_data

    path = Path(folder) / "kestrel.db"
    path.unlink(missing_ok=True)
    sample_data.build(path)
    return Dataset(path, yaml.safe_load((Path(__file__).parent / "catalog.yaml").read_text()))


def from_csv(files: dict[str, object], folder: Path | str) -> Dataset:
    """Builds a dataset from CSV files. Keys are file names, values are paths or open files."""
    import pandas as pd

    path = Path(folder) / "upload.db"
    path.unlink(missing_ok=True)
    tidy = lambda s, fallback: re.sub(r"\W+", "_", str(s).strip()).strip("_").lower() or fallback
    db = sqlite3.connect(path)
    try:
        for n, (name, source) in enumerate(files.items()):
            frame = pd.read_csv(source, sep=None, engine="python")
            names = []
            for i, column in enumerate(frame.columns):
                clean = tidy(column, f"column_{i + 1}")
                names.append(clean if clean not in names else f"{clean}_{i + 1}")
            frame.columns = names
            table = tidy(Path(name).stem, f"table_{n + 1}")
            frame.to_sql(table if not table[0].isdigit() else f"t_{table}", db, index=False, if_exists="fail")
        db.commit()
    finally:
        db.close()
    return Dataset(path)
