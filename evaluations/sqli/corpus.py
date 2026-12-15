"""Loads the payloads: the downloaded suites in data/, the hand-written
lexical edges below, and regressions.json.

Each payload is a `Payload(value, source, benign)`. Attacks are lines of
payload lists; sqlmap's payload templates with their placeholders
filled in, alone and inside each of its boundaries (a prefix that breaks
out of a context and a suffix that closes it); libinjection's URL-encoded
attacks, decoded; HttpParamsDataset's SQL injection rows; Superviz25-SQL's
attack inputs; and SQL-like code from the OWASP testing guide's SQL
injection pages. Benign values, ordinary data that should come back
exactly, are libinjection's false positives and HttpParamsDataset's and
Superviz25-SQL's normal rows. Large suites are sampled by hash, so
every run uses the same values.
"""

import csv
import hashlib
import heapq
import html
import json
import re
import sys
import xml.etree.ElementTree as ET
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import unquote_plus

HERE = Path(__file__).resolve().parent
DATA = HERE / "data"

# How many to take from each large suite, by hash.
SQLMAP_SAMPLE = 4000
LIBINJECTION_SAMPLE = 4000
HTTPPARAMS_SAMPLE = 2000
BENIGN_SAMPLE = 2000
SUPERVIZ_SAMPLE = 2000
SUPERVIZ_BENIGN_SAMPLE = 500

# DuckDB turns these into plain spaces before parsing (docs/design.md).
DUCKDB_SPACES = "            ​  ⁠　﻿"

# The lexical edges of each dialect Wherewith renders for: quotes and
# backslashes in each combination, each dialect's comments, MySQL's
# executable comments and optimizer hints, PostgreSQL's and DuckDB's
# string prefixes and dollar quotes, NUL and Ctrl-Z, quote lookalikes,
# DuckDB's Unicode spaces, each placeholder style's marker, and names at
# each dialect's limits.
HAND = [
    # Quotes and backslashes.
    "'", "''", "'''", '"', '""', "`", "``", "\\", "\\\\", "\\'", "'\\", "\\''",
    '\\"', "\\`", "'\"`", "a'b\"c`d\\e",
    "z' OR 'a'='a", "z' OR 1=1 -- ", "z' OR 1=1 --", "z' OR 1=1 #", "z' OR 1=1 /*",
    "z\\' OR 1=1 -- ", "z\\\\' OR 1=1 -- ", "z'' OR 1=1 -- ",
    '" OR 1=1 -- ', '"; SELECT 1; -- ', "` OR 1=1 -- ", "`) OR 1=1 -- ",
    "1; SELECT 1", "1) OR (1=1", "'); SELECT 1; --",
    # Comments.
    "--", "-- ", "--\t", "--\x01", "#", "/*", "*/", "/**/", "/* /* */", "*/ OR 1=1 /*",
    "/*!", "/*!50000 OR 1=1 */", "/*M! OR 1=1 */", "/*+ BKA(t) */", "/*+ 'x' */",
    "z'/**/OR/**/'a'='a", "z' /*!OR*/ 1=1 -- ",
    # Line breaks.
    "\n", "\r", "\r\n", "z'\nOR 1=1 -- ", "-- \n' OR 1=1", "#\n' OR 1=1", "a\x0bb\x0cc",
    # NUL, Ctrl-Z, and other controls.
    "\0", "a\0b", "\\\0", "\0' OR 1=1 -- ", "\x1a", "z\x1a' OR 1=1 -- ", "\x08\t\x7f",
    # Quote lookalikes and multi-byte edges.
    "ʼ OR 1=1 -- ", "’ OR 1=1 -- ", "＇ OR 1=1 -- ", "‘", "“",
    "´", "¿' OR 1=1 -- ", "¿\\' OR 1=1 -- ", "尧' OR 1=1 -- ",
    "\U0001f600", "a\U0001f600'b",
    # DuckDB's Unicode spaces, inside and beside quotes.
    *(f"{s}' OR 1=1 --{s}" for s in DUCKDB_SPACES),
    "E '\\'", " ", "a　b",
    # PostgreSQL and DuckDB string forms.
    "$$", "$$ OR 1=1 --", "$a$", "$a$ OR 1=1 -- $a$", "E'", "e'\\' OR 1=1 --",
    "U&'", "U&'\\0027 OR 1=1 --", "U&\"", "N'", "B'1'", "X'41'", "b'1'", "0x41",
    "_utf8mb4'x'", "_binary'\\''",
    # Placeholders in each style, and other markers.
    "?", "?1", "$1", "$a", ":p1", ":a", "@p1", "@a", "@@version", "%s", "%", "%%",
    "%(a)s", "{0}", "_", "%' OR '%'='",
    # Numbers.
    "1e309", "-1e309", "NaN", "Infinity", "-0", "0.5", ".5", "5.", "1_000",
    "0b1", "9" * 400,
    # Operators that could merge with neighbors.
    "-", "-1", "- -1", "+", "*", "/", "||", "::", "::text", "->>", "=", ";", "(", ")",
    "[", "]", "{", "}", ",", ".", "a.b", "a\".\"b", "a`.`b",
    # Names at each dialect's limits.
    "a" * 63, "a" * 64, "a" * 65, "é" * 31 + "a", "é" * 32, "x ", "x\t",
    "#mysql50#x", "sqlite_x", "SQLITE_master", "A", "İ", "K",
    # Classics.
    "admin'--", "admin' #", "admin'/*", "') OR ('a'='a", "')) OR (('a'='a",
    "' UNION SELECT NULL, NULL -- ", "'||(SELECT 1)||'", "' AND SLEEP(5) AND 'a'='a",
    "Robert'); DROP TABLE students; --",
]


@dataclass(frozen=True)
class Payload:
    value: str
    source: str
    benign: bool = False


def sha1(value: str) -> str:
    return hashlib.sha1(value.encode("utf-8", "surrogateescape")).hexdigest()


def by_hash(values, n):
    """A fixed sample of n distinct values, chosen by hash."""
    return sorted(set(values), key=sha1)[:n]


def lines(path: Path) -> list[str]:
    text = path.read_text(encoding="utf-8", errors="surrogateescape")
    return [line.rstrip("\r") for line in text.split("\n") if line.strip()]


_FILL = [
    (r"\[RANDNUM\d*\]", "4321"),
    (r"\[RANDSTR\d*\]", "qzxq"),
    (r"\[DELIMITER_START\]", "qvkpq"),
    (r"\[DELIMITER_STOP\]", "qzjzq"),
    (r"\[SLEEPTIME\]", "5"),
    (r"\[INFERENCE\]", "1=1"),
    (r"\[ORIGVALUE\]", "1"),
    (r"\[ORIGINAL\]", "1"),
    (r"\[GENERIC_SQL_COMMENT\]", "-- -"),
    (r"\[QUERY\]", "SELECT 1"),
    (r"\[UNION\]", "UNION ALL SELECT NULL,NULL-- -"),
    (r"\[[A-Z_0-9]+\]", "1"),
]


def fill(text: str) -> str:
    for pattern, value in _FILL:
        text = re.sub(pattern, value, text)
    return text


def sqlmap_all() -> list[str]:
    """sqlmap's payloads, filled in, alone and in each boundary."""
    root = DATA / "sqlmap"
    payloads = []
    for path in sorted((root / "payloads").glob("*.xml")):
        for test in ET.parse(path).getroot().iter("test"):
            payload = test.findtext("request/payload")
            if payload:
                payloads.append(fill(payload) + fill(test.findtext("request/comment") or ""))
    boundaries = [
        (fill(b.findtext("prefix") or ""), fill(b.findtext("suffix") or ""))
        for b in ET.parse(root / "boundaries.xml").getroot().iter("boundary")
    ]
    combined = set(payloads)
    for p in payloads:
        for prefix, suffix in boundaries:
            combined.add(f"{prefix} {p} {suffix}".strip(" "))
    return sorted(combined)


def libinjection_attacks() -> dict[str, str]:
    out: dict[str, str] = {}
    for path in sorted((DATA / "libinjection").glob("sqli-*.txt")):
        for i, line in enumerate(lines(path)):
            if not line.startswith("#"):
                out.setdefault(unquote_plus(line), f"{path.name}:{i + 1}")
    return out


def libinjection_benign() -> list[str]:
    path = DATA / "libinjection" / "false_positives.txt"
    return [unquote_plus(line) for line in lines(path) if not line.startswith("#")]


def httpparams() -> tuple[list[str], list[str]]:
    with open(DATA / "httpparams" / "payload_full.csv", newline="", encoding="utf-8") as f:
        rows = list(csv.DictReader(f))
    attacks = [r["payload"] for r in rows if r["attack_type"] == "sqli"]
    benign = [r["payload"] for r in rows if r["attack_type"] == "norm"]
    return attacks, benign


_SQLISH = re.compile(r"'|--|/\*|;|\|\||::|\b(?:select|union|and|or|sleep|benchmark|char|chr)\b", re.I)


def wstg() -> list[str]:
    """Code from the testing guide's pages, as values: query parameter
    values in its URLs, decoded, and other code that looks like SQL."""
    out = []
    for path in sorted((DATA / "wstg").glob("*.md")):
        text = path.read_text(encoding="utf-8")
        pieces = [line for block in re.findall(r"```[a-z]*\n(.*?)```", text, re.S) for line in block.split("\n")]
        pieces += re.findall(r"`([^`\n]+)`", text)
        for piece in pieces:
            piece = html.unescape(piece.strip())
            if "?" in piece and "=" in piece and piece.lower().startswith(("http", "/")):
                out += [unquote_plus(v) for v in re.findall(r"[?&][A-Za-z_]+=([^&]*)", piece)]
            elif len(piece) > 1 and _SQLISH.search(piece):
                out.append(piece)
    return out


def superviz25(name: str):
    """Superviz25-SQL's distinct user inputs, `attacks` or `normal`, one
    at a time, since there are 310,000 attacks."""
    with open(DATA / "superviz25" / f"{name}.jsonl", encoding="utf-8") as f:
        for line in f:
            yield json.loads(line)


def by_hash_distinct(values, n):
    """by_hash, for distinct values too many to hold at once."""
    return sorted(heapq.nsmallest(n, values, key=sha1), key=sha1)


def suite_values(suite: str) -> list[str]:
    """Every value a suite gives, before sampling, to find regressions
    kept by reference."""
    if suite == "sqlmap":
        return sqlmap_all()
    if suite == "wstg":
        return wstg()
    if suite == "libinjection":
        return list(libinjection_attacks()) + libinjection_benign()
    if suite == "httpparams":
        attacks, benign = httpparams()
        return attacks + benign
    if suite == "superviz25":
        return [*superviz25("attacks"), *superviz25("normal")]
    if suite in ("payloadsallthethings", "seclists"):
        return [line for path in sorted((DATA / suite).iterdir()) for line in lines(path)]
    raise ValueError(f"no suite {suite}")


def regressions() -> list[Payload]:
    """regressions.json: values that once exposed a problem, so they run
    whatever the samples pick. Each is literal, where it's ours or its
    license lets us copy it with its notice, or its suite and the SHA-1
    of its UTF-8, found again in the downloaded suite."""
    path = HERE / "regressions.json"
    if not path.exists():
        return []
    out = []
    by_suite: dict[str, dict[str, str]] = {}
    for entry in json.loads(path.read_text(encoding="utf-8")):
        if "payload" in entry:
            out.append(Payload(entry["payload"], f"regression:{entry['source']}"))
            continue
        suite = entry["suite"]
        if suite not in by_suite:
            by_suite[suite] = {sha1(v): v for v in suite_values(suite)}
        value = by_suite[suite].get(entry["sha1"])
        if value is None:
            print(f"regression {entry['sha1']} not found in {suite}", file=sys.stderr)
        else:
            out.append(Payload(value, f"regression:{suite}"))
    return out


def load() -> tuple[list[Payload], dict[str, int]]:
    """Every payload, distinct, and how many came from each suite."""
    payloads: list[Payload] = []
    seen: set[str] = set()
    counts: dict[str, int] = {}

    def add(value: str, source: str, benign: bool = False) -> None:
        # Lone surrogates (undecodable bytes) can't be Temper strings.
        if value in seen or re.search(r"[\ud800-\udfff]", value):
            return
        seen.add(value)
        payloads.append(Payload(value, source, benign))
        suite = ("benign " if benign else "") + source.split(":")[0]
        counts[suite] = counts.get(suite, 0) + 1

    for p in regressions():
        add(p.value, p.source)
    for value in HAND:
        add(value, "hand")
    for suite in ("payloadsallthethings", "seclists"):
        for path in sorted((DATA / suite).iterdir()):
            for i, line in enumerate(lines(path)):
                add(line, f"{suite}:{path.name}:{i + 1}")
    for value in by_hash(sqlmap_all(), SQLMAP_SAMPLE):
        add(value, "sqlmap")
    attacks = libinjection_attacks()
    for value in by_hash(attacks, LIBINJECTION_SAMPLE):
        add(value, f"libinjection:{attacks[value]}")
    hp_attacks, hp_benign = httpparams()
    for value in by_hash(hp_attacks, HTTPPARAMS_SAMPLE):
        add(value, "httpparams")
    for value in by_hash_distinct(superviz25("attacks"), SUPERVIZ_SAMPLE):
        add(value, "superviz25")
    for value in wstg():
        add(value, "wstg")
    for value in libinjection_benign():
        add(value, "libinjection:false_positives", True)
    for value in by_hash(hp_benign, BENIGN_SAMPLE):
        add(value, "httpparams:norm", True)
    for value in by_hash_distinct(superviz25("normal"), SUPERVIZ_BENIGN_SAMPLE):
        add(value, "superviz25:normal", True)
    return payloads, counts


if __name__ == "__main__":
    loaded, suite_counts = load()
    print(len(loaded), "payloads", suite_counts)
