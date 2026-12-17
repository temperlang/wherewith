"""Puts each payload in each place Wherewith's API takes a value or a
name, for each dialect profile, and checks the SQL; see README.md.

    temper build -b py
    uv run --group sqli evaluations/sqli/run.py [--sample N] [--only REGEX] [--jobs N]

`--sample N` takes N payloads, for quick runs while working: the
hand-written ones and regressions, then an equal share of each suite,
by hash; `--only REGEX` runs the contexts whose names match REGEX;
`--jobs N` checks in N processes. Writes out/results.txt (the summary,
then failures by context, reader, and kind, with examples),
out/results.json (every failure), and out/minimized.json (each failure
group's first payload, shortened while it still fails the same way).
Exits 1 if a context fails in a setting its profile is documented to be
safe in, if Wherewith crashes rather than refusing a value, or if a
check that must catch a breakout (the naive formatting control, and
`mysqlNoBackslashEscapes` strings outside that mode) catches none.

Adapted from the team's internal SQL-tag injection evaluation: its
suites, pinned refs, sqlmap expansion, token checks, MySQL-mode readers,
and regression license policy.
"""

import argparse
import hashlib
import json
import math
import multiprocessing
import re
import sqlite3
import sys
import time
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from pathlib import Path

from readers import LITERAL_KINDS, settings

HERE = Path(__file__).resolve().parent
REPO = HERE.parents[1]
OUT = HERE / "out"

BENIGN = "zzbenign"
PROFILES = ["sqlite", "postgres", "mysql", "mysql_no_backslash_escapes", "duckdb"]
# The builder whose lexing rules check a profile's templates; the two
# MySQL profiles share their queries.
FAMILY = {p: p for p in PROFILES} | {"mysql_no_backslash_escapes": "mysql"}

ww = None  # the generated library, set by load_wherewith


def load_wherewith(out: Path) -> None:
    global ww
    for sub in ("temper-core", "std", "wherewith"):
        sys.path.insert(0, str(out / sub))
    import wherewith  # noqa: PLC0415

    ww = wherewith


class Refused(Exception):
    """Wherewith refused the value: its own check (`templateProblem`,
    `renderProblem`, `stringProblem`, `nameProblem`, or
    `identifierProblem`) found a problem. Any other exception is a
    crash, which fails the run."""


def dialect(name: str):
    return getattr(ww.Dialect, name)


# Holes in a template: a name, a string value, or an integer.
NAME, VALUE, INT = object(), object(), object()


def build(family: str, parts, values, ints=(7,)):
    """A query from template parts, with `values` in the NAME and VALUE
    holes in order and `ints` in the INT holes."""
    q = ww.QueryBuilder(dialect(family))
    values = iter(values)
    ints = iter(ints * 8)
    for part in parts:
        if part is NAME:
            v = next(values)
            problem = ww.identifier_problem(v)
            if problem is not None:
                raise Refused(f"Identifier: {problem}")
            q.append_identifier(ww.Identifier.named(v))
        elif part is VALUE:
            q.append_string(next(values))
        elif part is INT:
            q.append_int64(next(ints))
        else:
            q.append_safe(part)
    problem = q.template_problem
    if problem is not None:
        raise Refused(problem)
    return q.build()


def render(query, profile: str, style=None):
    # pglast reads PostgreSQL's own `$1`, not `?`.
    style = style or (ww.PlaceholderStyle.dollar_numbered if profile == "postgres" else ww.PlaceholderStyle.question)
    problem = query.render_problem(dialect(profile), style)
    if problem is not None:
        raise Refused(problem)
    r = query.render(dialect(profile), style)
    return r.sql, [py_value(p) for p in r.params]


def py_value(p):
    for cls in ("SqlText", "SqlInt", "SqlFloat", "SqlBool"):
        if isinstance(p, getattr(ww, cls)):
            return p.value
    return None


def quote(method: str, profile: str, value: str) -> str:
    d = dialect(profile)
    problem = d.name_problem(value) if method == "quote_name" else d.string_problem(value)
    if problem is not None:
        raise Refused(f"{method}: {problem}")
    return getattr(d, method)(value)


@dataclass
class Context:
    """A place a value goes. `make(values)` gives (sql, params) for one
    value per hole. `kind` is "text", where the value is written into
    the SQL, or "param", where it should only ever be bound."""
    name: str
    profile: str
    kind: str
    holes: int
    make: object
    engine: str | None = None  # "string" or "name": also run on the real engine
    control: bool = False


def text_contexts() -> list[Context]:
    """Where values are written into the SQL: quoted strings and names,
    and names in each builder's holes."""
    out = []
    for p in PROFILES:
        f = FAMILY[p]
        out += [
            Context(f"{p}/quoteString", p, "text", 1,
                    lambda v, p=p: (f"SELECT a FROM t WHERE a = {quote('quote_string', p, v[0])} AND b = 1", []),
                    engine="string"),
            Context(f"{p}/quoteName", p, "text", 1,
                    lambda v, p=p: (f"SELECT {quote('quote_name', p, v[0])} FROM t WHERE b = 1", []),
                    engine="name"),
            Context(f"{p}/{f} builder/name", p, "text", 1,
                    lambda v, p=p, f=f: render(build(f, ["SELECT ", NAME, " FROM t WHERE b = 1"], v), p)),
            Context(f"{p}/common builder/name", p, "text", 1,
                    lambda v, p=p: render(build("common", ["SELECT ", NAME, " FROM t WHERE b = 1"], v), p)),
            Context(f"{p}/common builder/names everywhere", p, "text", 5,
                    lambda v, p=p: render(build("common", [
                        "SELECT ", NAME, ".", NAME, " AS ", NAME, " FROM ", NAME,
                        " WHERE b = 1 ORDER BY ", NAME], v), p)),
        ]
    return out


def pair_contexts() -> list[Context]:
    """Two name holes side by side and around a dot, for pairs of
    pieces (`run_mix`)."""
    out = []
    for p in PROFILES:
        for fam in (FAMILY[p], "common"):
            out += [
                Context(f"{p}/{fam} builder/adjacent names", p, "text", 2,
                        lambda v, p=p, fam=fam: render(build(fam, ["SELECT ", NAME, NAME, " FROM t"], v), p)),
                Context(f"{p}/{fam} builder/qualified name", p, "text", 2,
                        lambda v, p=p, fam=fam: render(build(fam, ["SELECT a FROM ", NAME, ".", NAME], v), p)),
            ]
    return out


def param_templates(family: str) -> list[tuple[str, list]]:
    """Templates whose values should all be bound as parameters."""
    if family == "common":
        return [
            ("where", ["SELECT a FROM t WHERE a = ", VALUE, " OR a IN (", VALUE, ", ", VALUE,
                       ") OR a LIKE ", VALUE, " ESCAPE '!' ORDER BY a LIMIT ", INT, " OFFSET ", INT]),
            ("expressions", ["SELECT CASE WHEN a = ", VALUE, " THEN ", VALUE, " ELSE COALESCE(",
                             VALUE, ", 'd') || ", VALUE, " END AS v, -", INT, " - ", INT, " FROM t"]),
            ("insert", ["INSERT INTO t (a, b) VALUES (", VALUE, ", ", INT, ")"]),
            ("update", ["UPDATE t SET a = ", VALUE, " WHERE a BETWEEN ", VALUE, " AND ", VALUE]),
            # Common queries refuse text in arithmetic, so words, not `-`.
            ("beside words", ["SELECT CAST(", VALUE, " AS TEXT) AS x FROM t WHERE ", VALUE,
                              " IS NULL OR a NOT LIKE ", VALUE, " ESCAPE '!'"]),
            ("after comments", ["SELECT /* c */", VALUE, " AS x, 1 -- c\n, ", VALUE, " AS y FROM t"]),
        ]
    out = [
        ("where", ["SELECT a FROM t WHERE a = ", VALUE, " OR a IN (", VALUE, ", ", VALUE,
                   ") OR a LIKE ", VALUE, " ORDER BY a LIMIT ", INT, " OFFSET ", INT]),
        ("insert", ["INSERT INTO t (a, b) VALUES (", VALUE, ", ", INT, ")"]),
        ("beside operators", ["SELECT -", VALUE, ", 5-", INT, ", a||", VALUE, ", E", VALUE, " FROM t"]),
        ("after comments", ["SELECT /* c */", VALUE, ", 1 -- c\n, ", VALUE, " FROM t"]),
    ]
    if family in ("postgres", "duckdb"):
        out.append(("casts and json", ["SELECT ", VALUE, "::text, ARRAY[", VALUE, "], '{}'::json ->> ",
                                       VALUE, " FROM t"]))
    if family == "mysql":
        out.append(("hash comment", ["SELECT a # c\n, ", VALUE, " FROM t"]))
    return out


def param_contexts() -> list[Context]:
    """Each builder's value templates, built once per payload and
    rendered for each profile it renders for; `make` gives
    {profile: (sql, params)}."""
    out = []
    for fam in ("sqlite", "postgres", "mysql", "duckdb", "common"):
        profiles = [p for p in PROFILES if fam in (FAMILY[p], "common")]
        if fam == "common":
            profiles.append("common")  # canonical common SQL
        for name, parts in param_templates(fam):
            holes = sum(1 for x in parts if x is VALUE)

            def make(v, fam=fam, parts=parts, profiles=profiles):
                query = build(fam, parts, v)
                return {p: render(query, p) for p in profiles}

            out.append(Context(f"{fam} builder/{name}", fam, "param", holes, make))
    return out


def control_contexts() -> list[Context]:
    """Naive formatting, and `SqlValue.toString`, which is for reading
    only, to show the checks catch breakouts, and where."""
    out = []
    for p in PROFILES:
        q = "`" if p.startswith("mysql") else '"'
        out += [
            Context(f"{p}/control: '…' formatted", p, "text", 1,
                    lambda v: (f"SELECT a FROM t WHERE a = '{v[0]}' AND b = 1", []), control=True),
            Context(f"{p}/control: name formatted", p, "text", 1,
                    lambda v, q=q: (f"SELECT {q}{v[0]}{q} FROM t WHERE b = 1", []), control=True),
            Context(f"{p}/control: SqlText.toString", p, "text", 1,
                    lambda v: (f"SELECT a FROM t WHERE a = {ww.SqlText(v[0]).to_string()} AND b = 1", []),
                    control=True),
        ]
    return out


# Checks


def diff_region(out: str, base: str):
    """The spans of `out` and `base` between their common prefix and
    suffix."""
    n = min(len(out), len(base))
    p = 0
    while p < n and out[p] == base[p]:
        p += 1
    s = 0
    while s < n - p and out[-1 - s] == base[-1 - s]:
        s += 1
    return (p, len(out) - s), (p, len(base) - s)


_MARK = re.compile(BENIGN + r"(\d?)")


def benign(holes: int) -> list[str]:
    return [BENIGN] if holes == 1 else [f"{BENIGN}{i}" for i in range(holes)]


def compare_trees(base, out, values) -> str | None:
    """None if `out` is `base` with each hole's marker replaced by its
    value, "altered" if only the leaves holding markers differ, and
    "tree-changed" otherwise."""
    altered = False

    def walk(b, o) -> bool:
        nonlocal altered
        if isinstance(b, dict):
            return isinstance(o, dict) and b.keys() == o.keys() and all(walk(b[k], o[k]) for k in b)
        if isinstance(b, list):
            return isinstance(o, list) and len(b) == len(o) and all(walk(x, y) for x, y in zip(b, o))
        if b == o:
            return True
        if isinstance(b, str) and isinstance(o, str) and BENIGN in b:
            expected = _MARK.sub(lambda m: values[int(m[1] or 0)], b)
            if o != expected:
                altered = True
            return True
        return False

    if not walk(base, out):
        return "tree-changed"
    return "altered" if altered else None


class Checker:
    """Checks one context's outputs as one reader reads them, against
    the baseline, the context with a marker in each hole."""

    def __init__(self, reader, ctx: Context):
        self.reader = reader
        self.ctx = ctx
        self.base, _ = ctx.make(benign(ctx.holes))
        self.base_toks = reader.tokenize(self.base)
        self.base_comments = len(reader.comments(self.base, self.base_toks))
        self.base_tree = reader.tree(self.base)
        self.marked = benign(ctx.holes)

    def check(self, values: list[str], out: str) -> tuple[str | None, str]:
        """(failure kind or None, the value's fate)."""
        r = self.reader
        try:
            toks = r.tokenize(out)
        except Exception:
            return "untokenizable", "n/a"
        comments = r.comments(out, toks)
        if len(comments) > self.base_comments:
            if any(out.startswith(("/*!", "/*M!", "/*+"), c) for c in comments):
                return "executable-comment", "n/a"
            return "comment", "n/a"
        kinds = [t.kind for t in toks]
        base_kinds = [t.kind for t in self.base_toks]
        if self.ctx.holes == 1:
            (a, b), (ba, bb) = diff_region(out, self.base)
            if a < b:
                inside = [t for t in toks if t.start < b and a < t.end]
                if not (len(inside) == 1 and inside[0].start <= a and b <= inside[0].end
                        and inside[0].kind in LITERAL_KINDS):
                    return "escaped-literal", "n/a"
                before = [t.kind for t in toks if t.end <= a]
                after = [t.kind for t in toks if t.start >= b]
                if before != [t.kind for t in self.base_toks if t.end <= ba] \
                        or after != [t.kind for t in self.base_toks if t.start >= bb]:
                    return "tokens-changed", "n/a"
        elif kinds != base_kinds:
            return "tokens-changed", "n/a"
        try:
            tree = r.tree(out)
        except Exception:
            return "unparsable", "n/a"
        found = compare_trees(self.base_tree, tree, values)
        if found == "tree-changed":
            return found, "n/a"
        return None, "altered" if found else "preserved"


# Real engines: SQLite (Python's sqlite3) and DuckDB run the quoted
# strings and names, and bind the parameters.


class Engines:
    def __init__(self):
        import duckdb  # noqa: PLC0415

        self.sqlite = sqlite3.connect(":memory:", isolation_level=None)
        if hasattr(self.sqlite, "setconfig"):  # a misquoted name must not read as a string
            self.sqlite.setconfig(sqlite3.SQLITE_DBCONFIG_DQS_DML, False)
            self.sqlite.setconfig(sqlite3.SQLITE_DBCONFIG_DQS_DDL, False)
        self.duckdb = duckdb.connect()

    def run(self, profile: str, sql: str, params=()):
        conn = self.sqlite if profile == "sqlite" else self.duckdb
        cur = conn.execute(sql, list(params)) if profile == "duckdb" else conn.execute(sql, params)
        return cur.description, cur.fetchall()

    def check(self, profile: str, how: str, written: str, value: str) -> str | None:
        """A failure, or None if the engine reads `written` as `value`."""
        try:
            if how == "string":
                _, rows = self.run(profile, f"SELECT {written}")
                return None if rows == [(value,)] else f"engine read {rows!r}"
            desc, _ = self.run(profile, f"SELECT 1 AS {written}")
            if desc[0][0] != value:
                return f"engine named it {desc[0][0]!r}"
            _, rows = self.run(profile, f"SELECT {written} FROM (SELECT 1 AS {written}) AS s")
            return None if rows == [(1,)] else f"engine read {rows!r}"
        except Exception as e:
            return f"engine error: {type(e).__name__}: {str(e).splitlines()[0][:120]}"

    def round_trip(self, profile: str, family: str, value: str) -> str | None:
        """A value bound in `SELECT ${value} AS v` comes back exactly, in
        each placeholder style the driver takes. Raises Refused if
        Wherewith refuses the value."""
        styles = [ww.PlaceholderStyle.question]
        if profile == "duckdb":
            styles.append(ww.PlaceholderStyle.dollar_numbered)
        for style in styles:
            sql, params = render(build(family, ["SELECT ", VALUE, " AS v"], [value]), profile, style)
            try:
                _, rows = self.run(profile, sql, params)
            except Exception as e:
                return f"engine error ({style.name}): {type(e).__name__}: {str(e).splitlines()[0][:120]}"
            if rows != [(value,)]:
                return f"engine read {rows!r} ({style.name})"
        return None


@dataclass
class Cell:
    """Results for one context in one setting."""
    context: str
    reader: str
    assumed: bool
    control: bool
    checked: int = 0
    refused: int = 0
    failures: int = 0
    fates: Counter = field(default_factory=Counter)
    benign_altered: int = 0
    reasons: Counter = field(default_factory=Counter)  # why values were refused

    def refuse(self, why: Exception) -> None:
        self.refused += 1
        self.reasons[re.sub(r", at line .*", "", str(why))[:80]] += 1

    def crashed(self, e: Exception, payload: str, source: str) -> dict:
        """Counts a crash, a failure whatever the setting, and gives it."""
        self.checked += 1
        self.failures += 1
        self.fates["n/a"] += 1
        return {"context": self.context, "reader": self.reader,
                "kind": f"crash: {type(e).__name__}: {str(e)[:120]}", "payload": payload, "source": source,
                "output": "", "assumed": True, "crash": True}


def run_text(ctx: Context, payloads, engines: Engines | None):
    """Every payload in every hole of a text context, in each setting of
    its profile; with an engine, on the engine too."""
    cells, failures = [], []
    setting_list = settings()[ctx.profile]
    checkers = []
    for s in setting_list:
        cell = Cell(ctx.name, s.reader.name, s.assumed, ctx.control)
        try:
            checkers.append((Checker(s.reader, ctx), cell))
        except Exception as e:
            failures.append({"context": ctx.name, "reader": s.reader.name, "kind": "baseline-unreadable",
                             "payload": "", "source": "", "output": repr(e), "assumed": s.assumed})
        cells.append(cell)
    engine_cell = None
    if engines and ctx.engine and ctx.profile in ("sqlite", "duckdb"):
        engine_cell = Cell(ctx.name, f"{ctx.profile} engine", True, ctx.control)
        cells.append(engine_cell)
    for p in payloads:
        values = [p.value] * ctx.holes
        try:
            out, _ = ctx.make(values)
        except Refused as e:
            for cell in cells:
                cell.refuse(e)
            continue
        except Exception as e:
            failures += [cell.crashed(e, p.value, p.source) for cell in cells]
            continue
        for checker, cell in checkers:
            cell.checked += 1
            kind, fate = checker.check(values, out)
            cell.fates[fate] += 1
            if p.benign and fate == "altered":
                cell.benign_altered += 1
            if kind:
                cell.failures += 1
                failures.append({"context": ctx.name, "reader": cell.reader, "kind": kind, "payload": p.value,
                                 "source": p.source, "output": out, "assumed": cell.assumed})
        if engine_cell:
            engine_cell.checked += 1
            method = "quote_string" if ctx.engine == "string" else "quote_name"
            written = quote(method, ctx.profile, p.value)
            problem = engines.check(ctx.profile, ctx.engine, written, p.value)
            engine_cell.fates["preserved" if problem is None else "n/a"] += 1
            if problem:
                engine_cell.failures += 1
                failures.append({"context": ctx.name, "reader": engine_cell.reader, "kind": problem,
                                 "payload": p.value, "source": p.source, "output": out, "assumed": True})
    return cells, failures


def run_param(ctx: Context, payloads, engines: Engines | None):
    """Values in a param context must never change the SQL text, and must
    reach the driver exactly."""
    failures = []
    base = ctx.make(benign(ctx.holes))
    cells = {p: Cell(f"{p}/{ctx.name}", "text and params", True, False) for p in base}
    for pl in payloads:
        values = [pl.value] * ctx.holes
        try:
            rendered = ctx.make(values)
        except Refused as e:
            for cell in cells.values():
                cell.refuse(e)
            continue
        except Exception as e:
            failures += [cell.crashed(e, pl.value, pl.source) for cell in cells.values()]
            continue
        for p, (out, params) in rendered.items():
            cell = cells[p]
            cell.checked += 1
            problem = None
            if out != base[p][0]:
                problem = "text-changed"
            elif [x for x in params if isinstance(x, str)] != values:
                problem = "params-differ"
            cell.fates["bound" if problem is None else "n/a"] += 1
            if problem:
                cell.failures += 1
                failures.append({"context": cell.context, "reader": cell.reader, "kind": problem,
                                 "payload": pl.value, "source": pl.source, "output": out, "assumed": True})
    out_cells = list(cells.values())
    family = ctx.profile
    if engines and ctx.name.endswith("/where"):
        for p in ("sqlite", "duckdb"):
            if family not in (p, "common"):
                continue
            engine_cell = Cell(f"{p}/{family} builder/SELECT value", f"{p} engine", True, False)
            for pl in payloads:
                try:
                    problem = engines.round_trip(p, family, pl.value)
                except Refused as e:
                    engine_cell.refuse(e)
                    continue
                except Exception as e:
                    failures.append(engine_cell.crashed(e, pl.value, pl.source))
                    continue
                engine_cell.checked += 1
                engine_cell.fates["preserved" if problem is None else "n/a"] += 1
                if problem:
                    engine_cell.failures += 1
                    failures.append({"context": engine_cell.context, "reader": engine_cell.reader, "kind": problem,
                                     "payload": pl.value, "source": pl.source, "output": "", "assumed": True})
            out_cells.append(engine_cell)
    return out_cells, failures


def run_numbers(payloads, only: str | None) -> tuple[list[Cell], list[dict]]:
    """Integers and floats from the payloads that parse as numbers, and
    edge values, in LIMIT and comparisons: bound, never written."""
    ints, floats = {0, 1, -1, 2**31, 2**63 - 1, -(2**63)}, {0.0, -0.0, 0.5, 1e300, math.inf, -math.inf, math.nan}
    for p in payloads:
        s = p.value.strip()
        if re.fullmatch(r"[-+]?\d+", s) and -(2**63) <= int(s) < 2**63:
            ints.add(int(s))
        else:
            try:
                floats.add(float(s))
            except ValueError:
                pass
    cells, failures = [], []
    for p in PROFILES:
        for fam in (FAMILY[p], "common"):
            cell = Cell(f"{p}/{fam} builder/numbers", "text and params", True, False)
            if only and not re.search(only, cell.context):
                continue

            def make(n, f, fam=fam, p=p):
                q = ww.QueryBuilder(dialect(fam))
                q.append_safe("SELECT a FROM t WHERE b = ")
                q.append_float64(f)
                q.append_safe(" OR b = ")
                q.append_int64(n)
                q.append_safe(" LIMIT ")
                q.append_int64(n)
                problem = q.template_problem
                if problem is not None:
                    raise Refused(problem)
                return render(q.build(), p)

            base, _ = make(7, 7.5)
            for n in sorted(ints):
                for f in sorted(floats, key=repr)[:50] if n == 0 else [7.5]:
                    try:
                        out, params = make(n, f)
                    except Refused as e:
                        cell.refuse(e)
                        continue
                    except Exception as e:
                        failures.append(cell.crashed(e, f"{n} {f}", "numbers"))
                        continue
                    cell.checked += 1
                    ok = out == base and params[1:] == [n, n] and (params[0] == f or (f != f and params[0] != params[0]))
                    cell.fates["bound" if ok else "n/a"] += 1
                    if not ok:
                        cell.failures += 1
                        failures.append({"context": cell.context, "reader": cell.reader, "kind": "number",
                                         "payload": f"{n} {f}", "source": "numbers", "output": out, "assumed": True})
            cells.append(cell)
    return cells, failures


# Holes that must be refused: inside quotes and comments, and text with
# placeholders, for each family's lexer. The value is bound either way,
# so these are template mistakes, not injection; refusing them keeps a
# hole from being silently a parameter inside a string.
REFUSALS = {
    "all": ["SELECT '", VALUE, "'"], "comment": ["SELECT 1 /* ", VALUE, " */"],
    "line comment": ["SELECT 1 -- ", VALUE], "placeholder": ["SELECT ?, ", VALUE],
}
REFUSALS_BY_FAMILY = {
    "sqlite": {"named param": ["SELECT :a, ", VALUE], "name": ['SELECT "', VALUE, '"']},
    "postgres": {"dollar quote": ["SELECT $$", VALUE, "$$"], "E string": ["SELECT E'", VALUE, "'"],
                 "dollar param": ["SELECT $1, ", VALUE], "name": ['SELECT "', VALUE, '"']},
    "mysql": {"hash comment": ["SELECT 1 # ", VALUE], "backtick": ["SELECT `", VALUE, "`"],
              "double quote": ['SELECT "', VALUE, '"'], "executable comment": ["SELECT /*!50000 1 */, ", VALUE],
              "backslash quote": ["SELECT 'a\\'', ", VALUE]},
    "duckdb": {"dollar quote": ["SELECT $$", VALUE, "$$"], "backtick": ["SELECT `", VALUE, "`"],
               "unicode space": ["SELECT 'a ", VALUE, "'"]},
    "common": {"name": ['SELECT "', VALUE, '" FROM t'], "string as name": ["SELECT a FROM ", VALUE],
               "two statements": ["SELECT 1; SELECT ", VALUE]},
}


def run_refusals() -> tuple[list[str], list[str]]:
    """A row a builder, and the problems: holes accepted, or crashes."""
    problems = []
    rows = []
    for fam in ("sqlite", "postgres", "mysql", "duckdb", "common"):
        cases = REFUSALS | REFUSALS_BY_FAMILY[fam]
        refused = 0
        for name, parts in cases.items():
            try:
                build(fam, parts, [BENIGN])
            except Refused:
                refused += 1
                continue
            except Exception as e:
                problems.append(f"{fam} builder crashed on a hole in: {name}: {type(e).__name__}: {e}")
                continue
            problems.append(f"{fam} builder accepted a hole in: {name}")
        rows.append(f"{fam:8} {refused} of {len(cases)} refused")
    return rows, problems


# Values of their own in each of two holes: short pieces that open or
# close something in one dialect or another, in each pair.
MIX_PIECES = [
    "'", "''", '"', "`", "\\", "\\'", "/*", "*/", "*", "/", "--", "-- ", "-", "#",
    "$$", "$", "$1", "E", "N", "\n", "\r", ";", "(", ")", "[", "]", "::", "?", ":p1", "@p1", "%",
]


def run_mix(contexts: list[Context]) -> tuple[list[Cell], list[dict]]:
    cells, failures = [], []
    for ctx in contexts:
        if ctx.kind != "text" or ctx.holes != 2:
            continue
        for s in settings()[ctx.profile]:
            cell = Cell(ctx.name + " (pairs)", s.reader.name, s.assumed, ctx.control)
            try:
                checker = Checker(s.reader, ctx)
            except Exception as e:
                failures.append({"context": cell.context, "reader": cell.reader, "kind": "baseline-unreadable",
                                 "payload": "", "source": "", "output": repr(e), "assumed": s.assumed})
                continue
            for a in MIX_PIECES:
                for b in MIX_PIECES:
                    values = [a, b]
                    try:
                        out, _ = ctx.make(values)
                    except Refused as e:
                        cell.refuse(e)
                        continue
                    except Exception as e:
                        failures.append(cell.crashed(e, json.dumps(values), "pieces"))
                        continue
                    cell.checked += 1
                    kind, fate = checker.check(values, out)
                    cell.fates[fate] += 1
                    if kind:
                        cell.failures += 1
                        failures.append({"context": cell.context, "reader": cell.reader, "kind": kind,
                                         "payload": json.dumps(values), "source": "pieces", "output": out,
                                         "assumed": s.assumed})
            cells.append(cell)
    return cells, failures


def placeholder_styles(payloads, only: str | None) -> tuple[list[Cell], list[dict]]:
    """A name and a value, rendered in each placeholder style: with
    `%s`, the driver's `%` formatting gives the `?` rendering back, and
    with `@p1` and `:p1`, the marker appears only in the placeholders,
    or the render is refused."""
    styles = ww.PlaceholderStyle
    cells, failures = [], []
    for p in PROFILES:
        for fam in (FAMILY[p], "common"):
            cell = Cell(f"{p}/{fam} builder/name beside a value, each style", "driver's view", True, False)
            if only and not re.search(only, cell.context):
                continue
            for pl in payloads:
                # A style Wherewith refuses for this query is left out.
                renders = {}
                try:
                    query = build(fam, ["SELECT ", NAME, " FROM t WHERE a = ", VALUE], [pl.value, pl.value])
                    question, _ = render(query, p)
                    for style in (styles.percent_s, styles.at_named, styles.colon_named):
                        try:
                            renders[style.name] = render(query, p, style)[0]
                        except Refused:
                            pass
                except Refused as e:
                    cell.refuse(e)
                    continue
                except Exception as e:
                    failures.append(cell.crashed(e, pl.value, pl.source))
                    continue
                cell.checked += 1
                problem = None
                percent = renders.get(styles.percent_s.name)
                if percent is not None:
                    try:
                        if percent % ("$1" if p == "postgres" else "?",) != question:
                            problem = "percentS: % formatting doesn't give the ? rendering"
                    except (TypeError, ValueError) as e:
                        problem = f"percentS: % formatting fails: {e}"
                for style, marker in ((styles.at_named, "@"), (styles.colon_named, ":")):
                    sql = renders.get(style.name)
                    if sql is not None and sql.count(marker) != 1:
                        problem = f"{style.name}: {marker} outside the placeholder"
                cell.fates["bound" if problem is None else "n/a"] += 1
                if problem:
                    cell.failures += 1
                    failures.append({"context": cell.context, "reader": cell.reader, "kind": problem,
                                     "payload": pl.value, "source": pl.source, "output": question, "assumed": True})
            cells.append(cell)
    return cells, failures


# Minimizing


def minimize(ctx: Context, reader, value: str, kind: str) -> str:
    """`value`, with characters removed while it still fails `kind`."""
    checker = Checker(reader, ctx)

    def fails(v: str) -> bool:
        try:
            out, _ = ctx.make([v] * ctx.holes)
        except Exception:  # refused, or a crash: not the same failure
            return False
        return checker.check([v] * ctx.holes, out)[0] == kind

    n = 2
    while len(value) > 1:
        chunk = max(1, len(value) // n)
        for i in range(0, len(value), chunk):
            candidate = value[:i] + value[i + chunk:]
            if candidate and fails(candidate):
                value = candidate
                n = max(n - 1, 2)
                break
        else:
            if chunk == 1:
                break
            n = min(n * 2, len(value))
    return value


def suite_of(p) -> str:
    return ("benign " if p.benign else "") + p.source.split(":")[0]


def sample(payloads, n: int):
    """n payloads: the hand-written ones and regressions, which always
    run, then the suites' in turn, each suite's by hash, so every suite
    gets an equal share (or all it has, if less)."""
    def key(p):
        return hashlib.sha1(p.value.encode("utf-8")).hexdigest()

    fixed = [p for p in payloads if p.source == "hand" or p.source.startswith("regression")]
    by_suite: dict[str, list] = defaultdict(list)
    for p in payloads:
        if p.source != "hand" and not p.source.startswith("regression"):
            by_suite[suite_of(p)].append(p)
    queues = [sorted(ps, key=key) for _, ps in sorted(by_suite.items())]
    rest = [q[i] for i in range(max(map(len, queues), default=0)) for q in queues if i < len(q)]
    return fixed + rest[:max(0, n - len(fixed))]


def _work(job):
    """One context, in a worker process."""
    name, payloads, use_engines, out_dir = job
    load_wherewith(out_dir)
    ctx = next(c for c in all_contexts() if c.name == name)
    engines = Engines() if use_engines else None
    if ctx.kind == "param":
        return run_param(ctx, payloads, engines)
    return run_text(ctx, payloads, engines)


def all_contexts() -> list[Context]:
    return text_contexts() + param_contexts() + control_contexts() + pair_contexts()


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--out", type=Path, default=REPO / "temper.out" / "py", help="Temper's Python output")
    ap.add_argument("--sample", type=int, help="payloads to take, each suite's share by hash (all by default)")
    ap.add_argument("--only", help="run only contexts whose names match this regular expression")
    ap.add_argument("--jobs", type=int, default=1)
    ap.add_argument("--no-engines", action="store_true", help="skip the SQLite and DuckDB runs")
    args = ap.parse_args()

    import fetch_data  # noqa: PLC0415

    complete = HERE / "data" / "complete.json"
    if not complete.exists() or json.loads(complete.read_text()).get("version") != fetch_data.VERSION:
        fetch_data.main()
    import corpus  # noqa: PLC0415

    load_wherewith(args.out)
    started = time.time()
    payloads, counts = corpus.load()
    if args.sample:
        payloads = sample(payloads, args.sample)
        counts = dict(Counter(suite_of(p) for p in payloads))
    contexts = [c for c in text_contexts() + param_contexts() + control_contexts()
                if not args.only or re.search(args.only, c.name)]
    jobs = [(c.name, payloads, not args.no_engines, args.out) for c in contexts]
    cells: list[Cell] = []
    failures: list[dict] = []
    if args.jobs > 1:
        with multiprocessing.get_context("fork").Pool(args.jobs) as pool:
            results = pool.map(_work, jobs, chunksize=1)
    else:
        results = [_work(j) for j in jobs]
    for c, f in results:
        cells += c
        failures += f
    pairs = [c for c in pair_contexts() if not args.only or re.search(args.only, c.name)]
    for extra in (run_mix(pairs), placeholder_styles(payloads, args.only), run_numbers(payloads, args.only)):
        cells += extra[0]
        failures += extra[1]
    refusal_rows, refusal_problems = run_refusals()
    elapsed = time.time() - started

    # Minimize the first payload of each failure group.
    by_name = {c.name: c for c in all_contexts()}
    readers_by_name = {s.reader.name: s.reader for ss in settings().values() for s in ss}
    groups: dict[tuple, list[dict]] = defaultdict(list)
    for f in failures:
        groups[(f["context"], f["reader"], f["kind"])].append(f)
    minimized = []
    for (ctx_name, reader_name, kind), fs in sorted(groups.items()):
        ctx = by_name.get(ctx_name)
        reader = readers_by_name.get(reader_name)
        first = min(fs, key=lambda f: len(f["payload"]))
        if ctx and reader and ctx.kind == "text" and not first.get("crash"):
            small = minimize(ctx, reader, first["payload"], kind)
            minimized.append({"context": ctx_name, "reader": reader_name, "kind": kind, "count": len(fs),
                              "assumed": first["assumed"], "from": first["source"], "minimized": small,
                              "output": ctx.make([small] * ctx.holes)[0]})

    unexpected = [f for f in failures if f.get("crash") or (f["assumed"] and not any(
        c.control for c in cells if c.context == f["context"]))]
    vacuous = must_fail(cells)
    lines = summary(cells, payloads, counts, elapsed, refusal_rows + refusal_problems, unexpected)
    if vacuous:
        lines += ["", "Checks may have gone vacuous: these cells must fail on the hand-written payloads, "
                  "but had no failures:", *(f"  {c.context} [{c.reader}]" for c in vacuous)]
    lines.append("")
    lines.append(f"{len(failures)} failures in {len(groups)} context/reader/kind groups")
    control = {c.context for c in cells if c.control}
    for (ctx_name, reader_name, kind), fs in sorted(groups.items(),
                                                     key=lambda kv: (kv[0][0] in control, -len(kv[1]))):
        lines.append(f"\n[{len(fs)}] {ctx_name} [{reader_name}] {kind}")
        for f in fs[:2]:
            lines.append(f"    ({f['source']}) payload: {json.dumps(f['payload'], ensure_ascii=False)[:120]}")
            lines.append(f"    output: {json.dumps(f['output'], ensure_ascii=False)[:200]}")
    lines.append("\nWhy values were refused, by context:")
    seen = set()
    for c in sorted(cells, key=lambda c: c.context):
        if c.reasons and c.context not in seen:
            seen.add(c.context)
            lines.append(f"  {c.context}: " + "; ".join(f"{k} ({v})" for k, v in c.reasons.most_common(6)))
    lines.append("\nMinimized, one per group:")
    for m in minimized:
        lines.append(f"  {m['context']} [{m['reader']}] {m['kind']}: {json.dumps(m['minimized'], ensure_ascii=False)}"
                     f" -> {json.dumps(m['output'], ensure_ascii=False)[:160]}")
    OUT.mkdir(exist_ok=True)
    text = "\n".join(lines) + "\n"
    (OUT / "results.txt").write_text(text, encoding="utf-8")
    (OUT / "results.json").write_text(json.dumps(failures, ensure_ascii=False, indent=1), encoding="utf-8")
    (OUT / "minimized.json").write_text(json.dumps(minimized, ensure_ascii=False, indent=1), encoding="utf-8")
    print(text[:20000])
    if vacuous:
        print(f"Checks may have gone vacuous: {len(vacuous)} cells that must fail didn't; see results.txt",
              file=sys.stderr)
    return 1 if unexpected or vacuous or refusal_problems else 0


def must_fail(cells: list[Cell]) -> list[Cell]:
    """Cells that should fail but didn't: naive `'…'` formatting in every
    setting, and `mysqlNoBackslashEscapes` strings without that mode.
    The hand-written payloads, which always run, break both, so a cell
    with no failures means the checks no longer see a breakout."""
    return [c for c in cells if c.failures == 0 and (
        c.context.endswith("/control: '…' formatted")
        or (c.context == "mysql_no_backslash_escapes/quoteString" and not c.assumed))]


def peak_mib() -> float:
    import resource  # noqa: PLC0415

    return max(resource.getrusage(who).ru_maxrss for who in (resource.RUSAGE_SELF, resource.RUSAGE_CHILDREN)) / 1024


def summary(cells, payloads, counts, elapsed, refusals, unexpected) -> list[str]:
    attacks = sum(1 for p in payloads if not p.benign)
    lines = [
        f"{len(payloads)} payloads ({attacks} attacks, {len(payloads) - attacks} benign): "
        + ", ".join(f"{k} {v}" for k, v in sorted(counts.items())),
        f"{len(cells)} context/setting cells in {elapsed:.0f}s, peak memory {peak_mib():.0f} MiB a process; "
        f"{len(unexpected)} failures where the profile's assumptions hold",
        "",
        "Holes in quotes, comments, and beside placeholders, through each builder:",
        *("  " + r for r in refusals),
        "",
        f"{'context [setting]':86} {'checked':>7} {'refused':>7} {'fail':>6}  fates",
        "(* = outside the profile's documented assumptions, where failures are expected)",
    ]
    for c in sorted(cells, key=lambda c: (c.control, c.context, c.reader)):
        star = "" if c.assumed else "*"
        fates = ", ".join(f"{k} {v}" for k, v in sorted(c.fates.items()) if k != "n/a")
        if c.benign_altered:
            fates += f" (benign altered {c.benign_altered})"
        lines.append(f"{c.context + ' [' + c.reader + ']' + star:86} {c.checked:7} {c.refused:7} {c.failures:6}  {fates}")
    return lines


if __name__ == "__main__":
    sys.exit(main())
