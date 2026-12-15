"""Readers: stand-ins for each database's lexer and parser.

A reader tokenizes SQL into `Tok`s with spans, finds where comments
start, and parses it into a plain tree (dicts, lists, and scalars, with
source positions left out), so two queries' trees can be compared.

- PostgreSQL: pglast, which is libpg_query, PostgreSQL's own scanner and
  parser, with `standard_conforming_strings` on, the default since 9.1.
- PostgreSQL with `standard_conforming_strings` off: SQLGlot's
  PostgreSQL dialect with `\\` as a string escape, since libpg_query
  doesn't take the setting, and `E'…'` read as text.
- MySQL: SQLGlot's MySQL dialect, in each combination of the two SQL
  modes that change where strings and names end, `NO_BACKSLASH_ESCAPES`
  and `ANSI_QUOTES`.
- SQLite: SQLGlot's SQLite dialect. The real engine runs the outputs too
  (`engines.py`).
- DuckDB: DuckDB itself, its tokenizer and `json_serialize_sql`, its
  parser's tree.

SQLGlot drops comments, so a comment starts wherever `/*`, `--`, or `#`
is outside every token; SQLGlot has already decided which of those start
comments (MySQL's `--` needs a space after it).
"""

import json
import re
from dataclasses import dataclass

import duckdb
from pglast import parser as pg_parser
from sqlglot import Dialect as SqlglotDialect
from sqlglot import exp
from sqlglot.dialects.mysql import MySQL
from sqlglot.dialects.postgres import Postgres
from sqlglot.dialects.sqlite import SQLite


@dataclass(frozen=True)
class Tok:
    kind: str
    start: int
    end: int  # exclusive


class Unreadable(Exception):
    """The reader can't tokenize or parse the SQL."""


# Token kinds that hold one value: strings, names, and numbers.
LITERAL_KINDS = {
    # SQLGlot
    "STRING", "NATIONAL_STRING", "BYTE_STRING", "RAW_STRING", "UNICODE_STRING",
    "HEX_STRING", "BIT_STRING", "HEREDOC_STRING", "IDENTIFIER", "NUMBER", "VAR",
    # pglast
    "SCONST", "USCONST", "BCONST", "XCONST", "IDENT", "UIDENT", "ICONST", "FCONST",
    # DuckDB
    "string_const", "identifier", "numeric_const",
}

_OPENER = re.compile(r"/\*|--|#")


class SqlglotReader:
    def __init__(self, name: str, dialect: type[SqlglotDialect], e_strings: bool = False):
        self.name = name
        self._dialect = dialect()
        self._tokenizer = self._dialect.tokenizer_class()
        # SQLGlot reads PostgreSQL's `E'…'` as a byte string, but it's
        # text, as `'…'` is, so it's compared as one.
        self._e_strings = e_strings

    def tokenize(self, sql: str) -> list[Tok]:
        try:
            tokens = self._tokenizer.tokenize(sql)
        except Exception as e:  # SQLGlot's TokenError
            raise Unreadable(str(e)) from e
        return [Tok(t.token_type.name, t.start, t.end + 1) for t in tokens]

    def comments(self, sql: str, toks: list[Tok]) -> list[int]:
        starts = []
        i = 0
        for m in _OPENER.finditer(sql):
            at = m.start()
            while i < len(toks) and toks[i].end <= at:
                i += 1
            if i < len(toks) and toks[i].start <= at < toks[i].end:
                continue
            starts.append(at)
        return starts

    def tree(self, sql: str):
        try:
            return [_plain_sqlglot(e, self._e_strings) for e in self._dialect.parse(sql)]
        except Exception as e:  # SQLGlot's ParseError and TokenError
            raise Unreadable(str(e)) from e


def _plain_sqlglot(node, e_strings: bool = False):
    if e_strings and isinstance(node, exp.ByteString):
        return {"_": "Literal", "this": node.this, "is_string": True}
    if isinstance(node, exp.Expression):
        out = {"_": type(node).__name__}
        for key, value in node.args.items():
            if value is not None and value != [] and value is not False:
                out[key] = _plain_sqlglot(value, e_strings)
        return out
    if isinstance(node, list):
        return [_plain_sqlglot(v, e_strings) for v in node]
    return node


def _without_locations(node):
    if isinstance(node, dict):
        return {k: _without_locations(v) for k, v in node.items()
                if k not in ("location", "query_location", "query_location_length", "stmt_location", "stmt_len")}
    if isinstance(node, list):
        return [_without_locations(v) for v in node]
    return node


class PglastReader:
    name = "postgres (pglast)"

    def tokenize(self, sql: str) -> list[Tok]:
        try:
            return [Tok(t.name, t.start, t.end + 1) for t in pg_parser.scan(sql)]
        except Exception as e:
            raise Unreadable(str(e)) from e

    def comments(self, sql: str, toks: list[Tok]) -> list[int]:
        return [t.start for t in toks if t.kind in ("SQL_COMMENT", "C_COMMENT")]

    def tree(self, sql: str):
        try:
            return _without_locations(json.loads(pg_parser.parse_sql_json(sql))["stmts"])
        except Exception as e:
            raise Unreadable(str(e)) from e


class DuckdbReader:
    name = "duckdb"

    def __init__(self) -> None:
        self._conn = duckdb.connect()

    def tokenize(self, sql: str) -> list[Tok]:
        # DuckDB gives each token's start and kind; a token ends where the
        # next starts, less whitespace.
        try:
            found = duckdb.tokenize(sql)
        except Exception as e:
            raise Unreadable(str(e)) from e
        # Its offsets count UTF-8 bytes.
        char_at = {}
        offset = 0
        for i, c in enumerate(sql):
            char_at[offset] = i
            offset += len(c.encode("utf-8", "surrogatepass"))
        char_at[offset] = len(sql)
        starts = [(char_at[b], kind) for b, kind in found]
        out = []
        for i, (start, kind) in enumerate(starts):
            end = starts[i + 1][0] if i + 1 < len(starts) else len(sql)
            while end > start and sql[end - 1].isspace():
                end -= 1
            out.append(Tok(kind.name, start, end))
        return out

    def comments(self, sql: str, toks: list[Tok]) -> list[int]:
        return [t.start for t in toks if t.kind == "comment"]

    def tree(self, sql: str):
        found = json.loads(self._conn.execute("SELECT json_serialize_sql(?)", [sql]).fetchone()[0])
        if found.get("error"):
            raise Unreadable(found.get("error_message", "parse error"))
        return _without_locations(found["statements"])


def _mysql_mode(backslashes: bool, ansi_quotes: bool) -> type[SqlglotDialect]:
    class Tokenizer(MySQL.Tokenizer):
        # `"` escapes only in `"…"` strings, which ANSI_QUOTES makes names.
        STRING_ESCAPES = ["'"] + ([] if ansi_quotes else ['"']) + (["\\"] if backslashes else [])
        if ansi_quotes:
            QUOTES = ["'"]
            IDENTIFIERS = ["`", '"']

    return type("MySQLMode", (MySQL,), {"Tokenizer": Tokenizer})


def _postgres_scs_off() -> type[SqlglotDialect]:
    class Tokenizer(Postgres.Tokenizer):
        STRING_ESCAPES = ["'", "\\"]

    return type("PostgresScsOff", (Postgres,), {"Tokenizer": Tokenizer})


@dataclass(frozen=True)
class Setting:
    """A reader for one database setting, and whether a profile's
    documented assumptions hold there (`assumed`), so its output must
    read as written, or don't (outside), so failures show the setting
    matters."""
    reader: object
    assumed: bool


def settings() -> dict[str, list[Setting]]:
    """For each Wherewith profile, the settings its output is read in."""
    mysql = SqlglotReader("mysql (sqlglot)", _mysql_mode(True, False))
    nbe = SqlglotReader("mysql NO_BACKSLASH_ESCAPES (sqlglot)", _mysql_mode(False, False))
    ansi = SqlglotReader("mysql ANSI_QUOTES (sqlglot)", _mysql_mode(True, True))
    both = SqlglotReader("mysql NO_BACKSLASH_ESCAPES,ANSI_QUOTES (sqlglot)", _mysql_mode(False, True))
    return {
        "sqlite": [Setting(SqlglotReader("sqlite (sqlglot)", SQLite), True)],
        "postgres": [
            Setting(PglastReader(), True),
            Setting(SqlglotReader("postgres standard_conforming_strings=off (sqlglot)", _postgres_scs_off(),
                                  e_strings=True), True),
        ],
        "duckdb": [Setting(DuckdbReader(), True)],
        "mysql": [Setting(r, True) for r in (mysql, nbe, ansi, both)],
        "mysql_no_backslash_escapes": [
            Setting(mysql, False), Setting(nbe, True), Setting(ansi, False), Setting(both, True),
        ],
    }
