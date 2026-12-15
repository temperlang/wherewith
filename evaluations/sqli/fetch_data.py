"""Downloads the payload suites into data/, each pinned to a commit.

    uv run evaluations/sqli/fetch_data.py

data/ is ignored, so the suites, sqlmap's GPL-2.0 payloads among them,
are never committed; README.md lists each suite's license.
"""

import json
import sys
import urllib.parse
import urllib.request
from pathlib import Path

HERE = Path(__file__).resolve().parent
DATA = HERE / "data"
# Bump when the suites below change, so run.py fetches again.
VERSION = 1

PATT = "08ea40e77db3f42ef8f20c65196f3936a19b6c86"
SECLISTS = "9da935688c0f18a57964f436962aab9e106b1855"
SQLMAP = "e2efd61a01f0931ec90484e42e2ddb3e88eabaea"
LIBINJECTION = "e86ff4019a4343579cc307d96d79272d5efcd1be"
HTTPPARAMS = "926670a710283f87c05b554680facf3f9530548c"
WSTG = "v4.2"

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
    (DATA / "complete.json").write_text(json.dumps({"version": VERSION}))


if __name__ == "__main__":
    main()
