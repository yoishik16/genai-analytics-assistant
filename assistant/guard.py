"""Checks a generated query before it runs.

A database only rejects a query it cannot execute. The mistakes that matter in analysis run fine and
return a wrong number. These checks use what is known about each column to catch the common ones:

  syntax, unknown_name   the query would fail, or is not a single SELECT
  spelling               a column with several spellings of the same value is used raw
  unknown_value          a filter names a value the column does not contain
  unknown_code           a filter relies on a code nobody has documented
  repeated_snapshot      stock counted every week is added up across weeks
  double_count           a join repeats rows before they are summed or counted
  mixed_units            numbers in different units are used without converting

Each problem is written so that the model can act on it. Notes are facts the reader should know that
do not make the query wrong, such as how many rows had a missing value.
"""

from __future__ import annotations

from dataclasses import dataclass, field

import sqlglot
from sqlglot import exp
from sqlglot.errors import SqlglotError
from sqlglot.optimizer.qualify import qualify
from sqlglot.optimizer.scope import Scope, traverse_scope

from .dataset import Column, Dataset, Table

AGGREGATES = (exp.Sum, exp.Avg, exp.Count)
ROW_AGGREGATES = (*AGGREGATES, exp.Min, exp.Max, exp.GroupConcat)


@dataclass(frozen=True)
class Problem:
    check: str
    message: str


@dataclass
class Report:
    problems: list[Problem] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return not self.problems


@dataclass(frozen=True)
class Origin:
    """The real table column behind a column in the query, and the SELECTs it passed through."""
    table: Table
    column: Column
    scopes: tuple


def check(sql: str, data: Dataset) -> Report:
    report = Report()
    try:
        statements = [s for s in sqlglot.parse(sql, dialect="sqlite") if s]
    except SqlglotError as exc:
        return Report([Problem("syntax", f"The SQL could not be parsed: {str(exc).splitlines()[0]}")])
    if len(statements) != 1 or not isinstance(statements[0], (exp.Select, exp.SetOperation)):
        return Report([Problem("syntax", "Write exactly one SELECT statement.")])
    schema = {t.name: {c.name: c.type for c in t.columns.values()} for t in data.tables.values()}
    ctes = {c.alias_or_name.lower() for c in statements[0].find_all(exp.CTE)}
    lower = {name.lower() for name in schema}
    for table in statements[0].find_all(exp.Table):
        if table.db or table.name.lower() not in lower | ctes:
            report.problems.append(Problem("unknown_name", f"There is no table {table.sql()}. Tables: {', '.join(schema)}."))
    if report.problems:
        return report
    try:
        tree = qualify(statements[0], schema=schema, dialect="sqlite", quote_identifiers=False,
                       validate_qualify_columns=True, expand_stars=True)
        scopes = traverse_scope(tree)
    except SqlglotError as exc:
        return Report([Problem("unknown_name", f"{str(exc).splitlines()[0]}. Use only the columns listed for each table.")])
    for scope in scopes:
        if isinstance(scope.expression, exp.Select):
            _Select(scope, data, report).run()
    report.problems = list(dict.fromkeys(report.problems))
    report.notes = list(dict.fromkeys(report.notes))
    return report


class _Select:
    def __init__(self, scope: Scope, data: Dataset, report: Report):
        self.scope, self.data, self.report = scope, data, report
        self.columns = [(c, o) for c in scope.columns if (o := self.origin(c))]
        self.aggregates = [a for a in scope.find_all(*AGGREGATES)
                           if not (a.this and a.this.find(*ROW_AGGREGATES))]

    def run(self):
        for column, origin in self.columns:
            if origin.column.clean:
                self.spelling(column, origin)
            elif origin.column.codes or origin.column.unknown_codes:
                self.codes(column, origin)
            elif origin.column.values and origin.column.type == "TEXT":
                self.values(column, origin, origin.column.values)
            if origin.column.unit_column:
                self.units(column, origin)
            if origin.column.nulls and not origin.column.null_means and not isinstance(column.parent, (exp.Alias, exp.Select)):
                t, c = origin.table, origin.column
                self.report.notes.append(f"{t.name}.{c.name} is missing on {c.nulls:,} of {t.rows:,} rows ({c.nulls / t.rows:.0%}). "
                                         "Those rows cannot count towards anything that depends on it.")
        self.snapshots()
        self.double_counts()

    def problem(self, check: str, message: str):
        self.report.problems.append(Problem(check, message))

    def origin(self, column: exp.Column) -> Origin | None:
        return _origin(self.scope, column, self.data)

    # ---- values -------------------------------------------------------------------------------

    def spelling(self, column: exp.Column, origin: Origin):
        name, col = f"{origin.table.name}.{origin.column.name}", origin.column
        call = column.parent
        if isinstance(call, exp.Anonymous) and call.name.lower() == "canon":
            if call.expressions[0].name != name:
                self.problem("spelling", f"canon() was given {call.expressions[0].sql()} for {name}. Write canon('{name}', ...).")
            self.values(call, origin, list(col.groups))
            return
        if _only_shown(column) or isinstance(call, exp.Is) or (isinstance(call, exp.Not) and isinstance(call.this, exp.Is)):
            return
        picked = _literals(column)
        if picked is not None and isinstance(call, (exp.EQ, exp.In)):
            if any({*spellings} & {*picked} and not {*spellings} <= {*picked} for spellings in col.groups.values()):
                missing = [s for g in col.groups.values() if {*g} & {*picked} for s in g if s not in picked]
                self.problem("spelling", f"{name} spells the same value several ways. This filter misses "
                             f"{', '.join(map(repr, missing))}. Use canon('{name}', {col.name}).")
            else:
                self.values(column, origin, list(col.clean))
            return
        self.problem("spelling", f"{name} spells the same value several ways, so using it raw splits or misses rows. "
                     f"Use canon('{name}', {col.name}), which returns one of {', '.join(map(repr, col.groups))}.")

    def values(self, node: exp.Expression, origin: Origin, allowed: list):
        for value in _literals(node) or []:
            if isinstance(value, str) and value not in allowed:
                self.problem("unknown_value", f"{origin.table.name}.{origin.column.name} never equals {value!r}. "
                             f"Its values are {', '.join(map(repr, allowed[:20]))}.")

    def codes(self, column: exp.Column, origin: Origin):
        col, name = origin.column, f"{origin.table.name}.{origin.column.name}"
        if not col.unknown_codes:
            return
        listed = ", ".join(map(str, col.unknown_codes))
        relied_on = [v for v in _literals(column) or [] if v in col.unknown_codes]
        if relied_on and col.codes and isinstance(column.parent, (exp.EQ, exp.In)) and not isinstance(column.parent.parent, exp.Not):
            self.problem("unknown_code", f"Nobody has documented what {name} = {relied_on[0]} means. Do not guess. Leave it out "
                         "and say so, or reply that the question needs its meaning.")
        else:
            self.report.notes.append(f"{name} contains {'codes' if len(col.unknown_codes) > 1 else 'a code'} "
                                     f"with no documented meaning ({listed}).")

    def units(self, column: exp.Column, origin: Origin):
        partner = origin.column.unit_column
        if _only_shown(column) or any(o.table is origin.table and o.column.name == partner for _, o in self.columns):
            return
        clean = f"canon('{origin.table.name}.{partner}', {partner})" if origin.table.columns[partner].clean else partner
        cases = " ".join(f"WHEN '{unit}' THEN {factor}" for unit, factor in origin.column.to_base.items())
        fix = f" Multiply by CASE {clean} {cases} END." if cases else f" Convert using {clean}."
        self.problem("mixed_units", f"{origin.table.name}.{origin.column.name} is recorded in different units.{fix}")

    # ---- rows ---------------------------------------------------------------------------------

    def snapshots(self):
        for aggregate in self.aggregates:
            if isinstance(aggregate, exp.Avg) or _is_distinct(aggregate):
                continue
            origins = [o for c in aggregate.find_all(exp.Column) if (o := self.origin(c)) and o.table.snapshot]
            for origin in origins or ([] if aggregate.find(exp.Column) else self._snapshot_rows()):
                if not self._one_date(origin):
                    day = origin.table.snapshot
                    self.problem("repeated_snapshot", f"{origin.table.name} repeats every row on each {day}, so {aggregate.sql()} "
                                 f"counts the same stock many times. Keep one date, for example WHERE {day} = (SELECT MAX({day}) "
                                 f"FROM {origin.table.name}), or group by {day}.")

    def _snapshot_rows(self) -> list[Origin]:
        """For COUNT(*), the snapshot tables this SELECT reads directly."""
        return [Origin(t, t.columns[t.snapshot], (self.scope,)) for s in self.scope.sources.values()
                if isinstance(s, exp.Table) and (t := self.data.tables.get(s.name)) and t.snapshot]

    def _one_date(self, origin: Origin) -> bool:
        for scope in origin.scopes:
            on_date = [c for c in scope.columns if (o := _origin(scope, c, self.data))
                       and o.table is origin.table and o.column.name == origin.table.snapshot]
            grouped = _group_by(scope.expression)
            for column in on_date:
                if isinstance(column.parent, exp.EQ) and column.find_ancestor(exp.Where, exp.Join):
                    return True
                if any(column == g for g in grouped):
                    return True
                if isinstance(column.parent, exp.Distinct) and column.find_ancestor(exp.Div):
                    return True  # an average per date, written as SUM(...) / COUNT(DISTINCT date)
        return False

    def double_counts(self):
        if len(self.scope.sources) < 2:
            return
        links = self._links()
        names = [n for n in self.scope.sources if n in self.scope.selected_sources]
        for aggregate in self.aggregates:
            if _is_distinct(aggregate):
                continue
            used = {c.table for c in aggregate.find_all(exp.Column)} & {*names}
            # A row is counted once if one of the tables involved decides which row of every other table it meets.
            finest = next((n for n in used or names if not self._repeated_by(n, names, links)), None)
            if finest:
                first = self.scope.expression.args["from_"].this.alias_or_name
                if not used and first in names and self._repeated_by(first, names, links):
                    label = lambda n: getattr(self.scope.sources[n], "name", "") or n
                    self.report.notes.append(f"The count is of {label(finest)} rows, not {label(first)} rows.")
                continue
            name = min(used or names)
            by = self._repeated_by(name, names, links)[0]
            self.problem("double_count", f"{aggregate.sql()} counts rows of {name} more than once, because the join to {by} "
                         f"matches several rows for each. Total {by} in a subquery first, use EXISTS, or count DISTINCT keys.")

    def _links(self) -> list[tuple[tuple[str, str], tuple[str, str] | None]]:
        """Equalities that pin a column: (source, column) to another (source, column), or to a constant (None)."""
        where = self.scope.expression.args.get("where")
        conditions = [where.this] if where else []
        conditions += [j.args["on"] for j in self.scope.expression.args.get("joins") or [] if j.args.get("on")]
        links = []
        for condition in conditions:
            for part in condition.flatten() if isinstance(condition, exp.And) else [condition]:
                part = part.unnest()
                if not isinstance(part, exp.EQ):
                    continue
                left, right = part.left, part.right
                for a, b in ((left, right), (right, left)):
                    if isinstance(a, exp.Column):
                        other = (b.table, b.name) if isinstance(b, exp.Column) else None
                        if other or not b.find(exp.Column) or isinstance(b, exp.Subquery):
                            links.append(((a.table, a.name), other))
        return links

    def _repeated_by(self, start: str, names: list[str], links) -> list[str]:
        """Sources that can match several rows for one row of `start`."""
        fixed, changed = {start}, True
        while changed:
            changed = False
            for name in names:
                if name in fixed:
                    continue
                pinned = {a[1] for a, b in links if a[0] == name and (b is None or b[0] in fixed)}
                keys = _keys(self.scope.sources[name], self.data)
                if keys is None or any({*key} <= pinned for key in keys):
                    fixed.add(name)
                    changed = True
        return [n for n in names if n not in fixed]


def _origin(scope: Scope, column: exp.Column, data: Dataset) -> Origin | None:
    source, name, passed = scope.sources.get(column.table), column.name, (scope,)
    while isinstance(source, Scope) and isinstance(source.expression, exp.Select):
        inner = next((s for s in source.expression.selects if s.alias_or_name == name), None)
        inner = inner.unalias() if inner else None
        if not isinstance(inner, exp.Column):
            return None
        passed += (source,)
        source, name = source.sources.get(inner.table), inner.name
    table = data.tables.get(source.name) if isinstance(source, exp.Table) else None
    return Origin(table, table.columns[name], passed) if table and name in table.columns else None


def _keys(source, data: Dataset) -> list[tuple[str, ...]] | None:
    """Column sets that identify one row of a table or subquery. None means we cannot tell."""
    if isinstance(source, exp.Table):
        table = data.tables.get(source.name)
        return (table.keys or None) if table else None
    select = source.expression
    if not isinstance(select, exp.Select):
        return None
    named = {s.unalias().sql(): s.alias_or_name for s in select.selects}
    grouped = _group_by(select)
    if grouped:
        return [tuple(named[g.sql()] for g in grouped)] if all(g.sql() in named for g in grouped) else None
    if any(s.find(*ROW_AGGREGATES) and not s.find(exp.Window) for s in select.selects):
        return [()]
    if select.args.get("distinct"):
        return [tuple(named.values())]
    if len(source.selected_sources) == 1:
        alias, (_, inner) = next(iter(source.selected_sources.items()))
        keys = _keys(inner, data) or []
        kept = [tuple(named.get(f"{alias}.{c}", "") for c in key) for key in keys]
        return [k for k in kept if all(k)] or None
    return None


def _group_by(select: exp.Expression) -> list[exp.Expression]:
    group = select.args.get("group")
    return [select.selects[int(g.name) - 1].unalias() if g.is_int else g for g in group.expressions] if group else []


def _only_shown(column: exp.Column) -> bool:
    """True when the column is just listed in the output, not grouped, filtered or calculated with."""
    parent = column.parent.parent if isinstance(column.parent, exp.Alias) else column.parent
    if not isinstance(parent, exp.Select) or parent.args.get("distinct"):
        return isinstance(parent, exp.Ordered)
    return column not in _group_by(parent)


def _literals(node: exp.Expression) -> list | None:
    """Values that `node` is compared with, or None if it is not compared with plain values."""
    parent = node.parent
    if isinstance(parent, exp.In):
        items = parent.expressions if parent.this is node else []
    elif isinstance(parent, (exp.EQ, exp.NEQ)):
        items = [parent.right if parent.left is node else parent.left]
    elif isinstance(parent, exp.Case) and parent.this is node:
        items = [branch.this for branch in parent.args["ifs"]]
    else:
        return None
    if not items or not all(isinstance(i, (exp.Literal, exp.Neg)) for i in items):
        return None
    return [i.name if isinstance(i, exp.Literal) and i.is_string else _number(i.sql()) for i in items]


def _number(text: str) -> int | float:
    return int(text) if text.lstrip("-").isdigit() else float(text)


def _is_distinct(aggregate: exp.Expression) -> bool:
    return isinstance(aggregate.this, exp.Distinct)
