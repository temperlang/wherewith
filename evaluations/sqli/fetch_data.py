"""Downloads the payload suites into data/, each pinned to a commit or,
for Superviz25-SQL, a Zenodo record version.

    uv run evaluations/sqli/fetch_data.py [superviz25]

With `superviz25`, it downloads only that suite. data/ is ignored, so
the suites, sqlmap's GPL-2.0 payloads among them, are never committed;
README.md lists each suite's license.
"""

import csv
import hashlib
import http.client
import io
import json
import sys
import time
import urllib.parse
import urllib.request
from pathlib import Path

HERE = Path(__file__).resolve().parent
DATA = HERE / "data"
# Bump when the suites below change, so run.py fetches again.
VERSION = 2

PATT = "08ea40e77db3f42ef8f20c65196f3936a19b6c86"
SECLISTS = "9da935688c0f18a57964f436962aab9e106b1855"
SQLMAP = "e2efd61a01f0931ec90484e42e2ddb3e88eabaea"
LIBINJECTION = "e86ff4019a4343579cc307d96d79272d5efcd1be"
HTTPPARAMS = "926670a710283f87c05b554680facf3f9530548c"
WSTG = "dd33419e10edb22b78d89325a6c2aad9f184e3a2"  # tag v4.2
# Superviz25-SQL, version DOI 10.5281/zenodo.17086037: one 1.05 GB CSV,
# its attack rows first (the first 27% or so), then the normal ones.
SUPERVIZ25 = "https://zenodo.org/api/records/17086037/files/dataset.csv/content"
SUPERVIZ25_HEADER = [
    "full_query", "label", "user_inputs", "attack_stage", "tamper_method", "attack_status",
    "statement_type", "query_template_id", "attack_id", "attack_technique", "split",
]
# Normal rows to read after the attacks, for ordinary values.
SUPERVIZ25_NORMAL_ROWS = 50_000
# What the rows give, to check the download: the attack rows, and the
# SHA-256 of attacks.jsonl and normal.jsonl.
SUPERVIZ25_ATTACK_ROWS = 335_192
SUPERVIZ25_ATTACKS_SHA256 = "f9c701ce2aedede91376ab1664d30a96c4733adbe677d7abfda78787784e66ec"
SUPERVIZ25_NORMAL_SHA256 = "5678df21710aee2bd0f0903ce89a63b8a58e5a8894461b74a36dd063e6ad5320"

PATT_FILES = [
    "Auth_Bypass.txt", "Auth_Bypass2.txt", "FUZZDB_MSSQL-WHERE_Time.txt",
    "FUZZDB_MSSQL.txt", "FUZZDB_MSSQL_Enumeration.txt", "FUZZDB_MYSQL.txt",
    "FUZZDB_MySQL-WHERE_Time.txt", "FUZZDB_MySQL_ReadLocalFiles.txt",
    "FUZZDB_Oracle.txt", "FUZZDB_Postgres_Enumeration.txt",
    "Generic_ErrorBased.txt", "Generic_Fuzz.txt", "Generic_TimeBased.txt",
    "Generic_UnionSelect.txt", "SQL-Injection", "SQLi_Polyglots.txt",
    "payloads-sql-blind-MSSQL-INSERT", "payloads-sql-blind-MSSQL-WHERE",
    "payloads-sql-blind-MySQL-INSERT", "payloads-sql-blind-MySQL-ORDER_BY",
    "payloads-sql-blind-MySQL-WHERE",
]
SECLISTS_FILES = [
    "Generic-BlindSQLi.fuzzdb.txt", "Generic-SQLi.txt", "MSSQL.fuzzdb.txt",
    "MySQL-SQLi-Login-Bypass.fuzzdb.txt", "MySQL.fuzzdb.txt",
    "Oracle.fuzzdb.txt", "SQLi-Polyglots.txt", "quick-SQLi.txt",
    "sqli.auth.bypass.txt",
]
SQLMAP_PAYLOADS = [
    "boolean_blind", "error_based", "inline_query", "stacked_queries",
    "time_blind", "union_query",
]
WSTG_PAGES = [
    "05-Testing_for_SQL_Injection", "05.2-Testing_for_MySQL",
    "05.4-Testing_PostgreSQL",
]


def get(url: str) -> bytes:
    request = urllib.request.Request(url, headers={"User-Agent": "wherewith-sqli-eval"})
    with urllib.request.urlopen(request, timeout=120) as response:
        return response.read()


def github(repo: str, ref: str, path: str, dest: Path) -> None:
    quoted = urllib.parse.quote(path)
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_bytes(get(f"https://raw.githubusercontent.com/{repo}/{ref}/{quoted}"))


class Resuming(io.RawIOBase):
    """An HTTP download read as a stream, which picks up where it left off
    with a range request when the connection fails, as Zenodo's sometimes
    do. Reading stops wherever the reader stops."""

    def __init__(self, url: str) -> None:
        self.url = url
        self.pos = 0
        self.response = None

    def readable(self) -> bool:
        return True

    def readinto(self, buffer) -> int:
        for attempt in range(8):
            try:
                if self.response is None:
                    headers = {"User-Agent": "wherewith-sqli-eval", "Range": f"bytes={self.pos}-"}
                    request = urllib.request.Request(self.url, headers=headers)
                    self.response = urllib.request.urlopen(request, timeout=120)
                    if self.response.status != 206:
                        raise OSError(f"no range support: {self.response.status}")
                    # Not an OSError: a server that resumes elsewhere would
                    # do it again, so this isn't retried.
                    got = self.response.headers.get("Content-Range", "")
                    if not got.startswith(f"bytes {self.pos}-"):
                        raise ValueError(f"asked for bytes {self.pos}-, got Content-Range {got!r}")
                n = self.response.readinto(buffer)
                self.pos += n
                return n
            except (OSError, http.client.HTTPException) as e:
                if attempt == 7:
                    raise
                print(f"{self.url} at {self.pos}: {e}; retrying", file=sys.stderr)
                self.close_response()
                time.sleep(5 * (attempt + 1))
        raise AssertionError

    def close_response(self) -> None:
        if self.response is not None:
            self.response.close()
            self.response = None

    def close(self) -> None:
        self.close_response()
        super().close()


def superviz25(dest: Path) -> None:
    """The distinct user inputs of Superviz25-SQL's attack rows, and of the
    first normal rows after them. Reads only that much of the CSV."""
    csv.field_size_limit(1 << 30)
    attacks: set[str] = set()
    normal: set[str] = set()
    attack_rows = normal_rows = 0
    with io.TextIOWrapper(io.BufferedReader(Resuming(SUPERVIZ25), 1 << 20), encoding="utf-8", newline="") as f:
        rows = csv.reader(f)
        if next(rows) != SUPERVIZ25_HEADER:
            raise ValueError("Superviz25-SQL's columns changed")
        for row in rows:
            # The inputs, joined by spaces, with a space before and after.
            value = row[2][1:-1] if row[2].startswith(" ") and row[2].endswith(" ") else row[2]
            if row[1] == "1":
                if normal_rows:
                    raise ValueError("Superviz25-SQL has an attack row after its normal rows began")
                attack_rows += 1
                attacks.add(value)
            elif row[1] == "0":
                normal_rows += 1
                normal.add(value)
                if normal_rows == SUPERVIZ25_NORMAL_ROWS:
                    break
            else:
                raise ValueError(f"Superviz25-SQL has a row labeled {row[1]!r}")
    dest.mkdir(parents=True, exist_ok=True)
    text, normal_text = jsonl(attacks), jsonl(normal)
    digest = hashlib.sha256(text.encode("utf-8")).hexdigest()
    normal_digest = hashlib.sha256(normal_text.encode("utf-8")).hexdigest()
    print(f"Superviz25-SQL: {attack_rows} attack rows, {len(attacks)} distinct inputs, sha256 {digest}; "
          f"{normal_rows} normal rows, {len(normal)} distinct, sha256 {normal_digest}", file=sys.stderr)
    if (attack_rows, digest) != (SUPERVIZ25_ATTACK_ROWS, SUPERVIZ25_ATTACKS_SHA256):
        raise ValueError("Superviz25-SQL's attack rows aren't the ones pinned")
    if (normal_rows, normal_digest) != (SUPERVIZ25_NORMAL_ROWS, SUPERVIZ25_NORMAL_SHA256):
        raise ValueError("Superviz25-SQL's normal rows aren't the ones pinned")
    (dest / "attacks.jsonl").write_text(text, encoding="utf-8")
    (dest / "normal.jsonl").write_text(normal_text, encoding="utf-8")


def jsonl(values: set[str]) -> str:
    """One JSON string a line, sorted, so a sample needn't load them all."""
    return "".join(json.dumps(v, ensure_ascii=False) + "\n" for v in sorted(values))


def main() -> None:
    for f in PATT_FILES:
        github("swisskyrepo/PayloadsAllTheThings", PATT, f"SQL Injection/Intruder/{f}",
               DATA / "payloadsallthethings" / f)
    for f in SECLISTS_FILES:
        github("danielmiessler/SecLists", SECLISTS, f"Fuzzing/Databases/SQLi/{f}", DATA / "seclists" / f)
    for f in SQLMAP_PAYLOADS:
        github("sqlmapproject/sqlmap", SQLMAP, f"data/xml/payloads/{f}.xml", DATA / "sqlmap" / "payloads" / f"{f}.xml")
    github("sqlmapproject/sqlmap", SQLMAP, "data/xml/boundaries.xml", DATA / "sqlmap" / "boundaries.xml")
    listing = json.loads(get(f"https://api.github.com/repos/client9/libinjection/contents/data?ref={LIBINJECTION}"))
    for entry in listing:
        name = entry["name"]
        if name == "false_positives.txt" or (name.startswith("sqli-") and name.endswith(".txt")):
            github("client9/libinjection", LIBINJECTION, f"data/{name}", DATA / "libinjection" / name)
    github("client9/libinjection", LIBINJECTION, "COPYING", DATA / "libinjection" / "COPYING")
    github("Morzeux/HttpParamsDataset", HTTPPARAMS, "payload_full.csv", DATA / "httpparams" / "payload_full.csv")
    for page in WSTG_PAGES:
        github("OWASP/wstg", WSTG,
               f"document/4-Web_Application_Security_Testing/07-Input_Validation_Testing/{page}.md",
               DATA / "wstg" / f"{page}.md")
    superviz25(DATA / "superviz25")
    (DATA / "complete.json").write_text(json.dumps({"version": VERSION}))


if __name__ == "__main__":
    if sys.argv[1:] == ["superviz25"]:
        superviz25(DATA / "superviz25")
    else:
        main()
