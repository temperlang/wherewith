# SQL injection evaluation

This evaluation puts published SQL injection payloads, and ordinary
values, into every place Wherewith's API takes a value or a name, for
each dialect profile, and checks that no value changes a query's
structure, as each database would read it. It also checks that each
profile's documented assumptions are the ones that matter: outside them,
the same checks find breakouts.

It's an evaluation, not a test: it downloads third-party corpora at run
time and takes a few minutes, so the test workflow doesn't run it.
`.github/workflows/sqli.yml` runs it with `--sample 300` nightly, when
`src/`, this directory, `pyproject.toml`, `uv.lock`, or the workflow
changed since its last successful run, and by hand. It runs on the Python build, since
the best stand-ins for the databases' parsers are Python packages.

## Run it

You need `temper`, [uv](https://docs.astral.sh/uv/), and network access
to GitHub and Zenodo the first time:

    temper build -b py
    uv run --group sqli evaluations/sqli/run.py --jobs 2

The first run downloads the suites into `data/` (`fetch_data.py`),
which is ignored; Superviz25-SQL's part takes a few minutes.
`--sample 300` takes 300 payloads for a quick run: the hand-written
ones and regressions, then an equal share of each suite (attacks and
ordinary values apart), each by hash. `--only REGEX` runs only contexts
whose names match `REGEX` (`^mysql`, say, to split a run). Results go
to `out/` (ignored, since they quote the suites): `results.txt`, a
summary and the failures with examples; `results.json`, every failure;
and `minimized.json`, each failure group's shortest payload, made
shorter while it still fails the same way. The run exits 1 if anything
fails where a profile is documented to be safe, if Wherewith crashes
rather than refusing a value, or if the checks may have gone vacuous:
naive `'…'` formatting, and `mysqlNoBackslashEscapes` strings outside
that mode, must each fail on the hand-written payloads in every
setting.

## What runs where

Each output is read by a stand-in for its database's lexer and parser,
in each setting that changes where a literal ends:

| Profile | Read by | Profile's assumptions hold |
| --- | --- | --- |
| `sqlite` | [SQLGlot](https://github.com/tobymao/sqlglot)'s SQLite dialect, and SQLite itself (Python's `sqlite3`) | always |
| `postgres` | [pglast](https://github.com/lelit/pglast), which is PostgreSQL's own parser (libpg_query), with `standard_conforming_strings` on | always |
| | SQLGlot's PostgreSQL dialect with `\` escapes, as with it off | always |
| `mysql` | SQLGlot's MySQL dialect, in its default mode, `NO_BACKSLASH_ESCAPES`, `ANSI_QUOTES`, and both | in every mode |
| `mysqlNoBackslashEscapes` | the same four | only with `NO_BACKSLASH_ESCAPES` |
| `duckdb` | DuckDB itself: its tokenizer, its parser's tree (`json_serialize_sql`), and running the query | always |

Settings outside a profile's assumptions are in the run on purpose:
failures there show the setting is a real dimension, one a profile has
to get right, and that the checks would catch a profile that got it
wrong.

The contexts, for each profile:

- **Written into the SQL:** `quoteString` and `quoteName`; a name in a
  hole of the profile's own builder, and of a common query; and five
  names in one common query (`SELECT ${a}.${b} AS ${c} FROM ${d} …
  ORDER BY ${e}`), rendered for the profile. SQLite and DuckDB also run the quoted
  strings and names, and must give back exactly the value.
- **Bound as parameters:** values in each builder's templates: after
  `=`, in `IN (…)`, `LIKE` patterns, `VALUES (…)`, `UPDATE … SET`,
  `BETWEEN`, `CASE`, `COALESCE`, beside `-`, `||`, and a word, after
  each kind of comment, and, for PostgreSQL and DuckDB, before `::text`,
  in `ARRAY[…]`, and after `->>`; and integers and floats from the
  payloads, with edge values, in `LIMIT`, `OFFSET`, and comparisons.
  Each common template is built once and rendered for every profile,
  and as canonical common SQL.
  The SQL must be exactly the baseline's, and the parameters exactly
  the values; SQLite and DuckDB bind and return each value.
- **Pairs:** two name holes side by side and around a `.`, with each
  pair of 31 short pieces that open or close something (`'`, `\`,
  `/*`, `--`, `$$`, `?`, `:p1`, …), in both holes.
- **Placeholder styles:** a name beside a value, rendered in each
  style: with `%s`, the driver's `%` formatting must give the `?`
  rendering back; with `@p1` and `:p1`, the marker must appear only in
  the placeholder, or the render must be refused, as the design says.
- **Holes that must be refused:** in each builder, a hole in a string,
  a name, a comment, a dollar quote, after a stray placeholder, and the
  like must be a template problem.
- **Common queries** get the same positions as the builders, where
  common SQL has them: names alone, five together, in pairs, and
  beside a value in each style; values after `=`, in `IN (…)`, `LIKE`
  with `ESCAPE`, `VALUES`, `SET`, `BETWEEN`, `CASE`, `COALESCE`, `||`,
  `CAST`, `IS NULL`, `NOT LIKE`, and after each kind of comment; and
  the numbers. Each renders for every profile, read in each setting
  as that profile's own builder's output is. What's left out is SQL
  common queries refuse: `::`, `ARRAY[…]`, `->>`, `#` comments, a word
  such as `E` before a value, and text in arithmetic.
- **Controls:** naive formatting into `'…'` and a quoted name, and
  `SqlValue.toString` (which is for reading only), to show that the
  checks catch breakouts.

## Checks

Each output is compared with the baseline, the same context with
`zzbenign` in each hole (`zzbenign0`, `zzbenign1`, … with several). It
fails as:

1. **untokenizable**, if the reader can't tokenize it;
2. **comment**, if it has more comments than the baseline, or
   **executable-comment**, where one is MySQL's `/*!…*/`, MariaDB's
   `/*M!…*/`, or an optimizer hint;
3. **escaped-literal**, with one hole, if the text that differs from the
   baseline isn't all inside one string, name, or number token;
4. **tokens-changed**, if the tokens around it, or with several holes,
   all the tokens, differ in kind from the baseline's;
5. **unparsable** or **tree-changed**, if the parser can't parse it, or
   its tree (statements included) differs from the baseline's anywhere
   but in the leaves holding a hole's value.

A value whose leaf reads back as itself is **preserved**; one that
reads back differently is **altered**, which isn't a failure (MySQL
under `NO_BACKSLASH_ESCAPES` reads the `mysql` profile's `\\` as two
backslashes, as the design says). A value Wherewith won't write there
is **refused**: a NUL or lone surrogate, a name too long for a dialect,
a value a common query's checks refuse, and so on; `results.txt` lists
why, by context. A value counts as refused only when Wherewith's own
check (`templateProblem`, `renderProblem`, `stringProblem`,
`nameProblem`, or `identifierProblem`) gives a problem; any other
exception is a **crash**, a failure in every setting.

### What the checks can't see

- MySQL and MariaDB don't run: SQLGlot stands in for their lexers. It
  handles the edges that matter here (`--` needs a space, `#` comments,
  backslash escapes by mode), but isn't the server. MariaDB's lexer
  isn't checked separately.
- PostgreSQL with `standard_conforming_strings` off is SQLGlot, since
  libpg_query doesn't take the setting. SQLGlot reads `E'…'` as a byte
  string; it's compared as text, as PostgreSQL reads it. The
  PostgreSQL round trip (`tests/engines/`) checks quoted strings with
  the setting off on the real server.
- Character sets: outputs are checked as text, as a driver encoding for
  the connection's character set delivers them (see the design's
  `utf8mb4` note).
- Only the Python backend runs. The library's own tests run on every
  backend.
- Every hole gets the same value, except in the pairs.

## Suites

| Suite | License | Used |
| ----- | ------- | ---- |
| [PayloadsAllTheThings](https://github.com/swisskyrepo/PayloadsAllTheThings/tree/master/SQL%20Injection/Intruder), SQL Injection Intruder lists | MIT | all |
| [SecLists](https://github.com/danielmiessler/SecLists/tree/master/Fuzzing/Databases/SQLi) `Fuzzing/Databases/SQLi` | MIT | all |
| [sqlmap](https://github.com/sqlmapproject/sqlmap/tree/master/data/xml) payloads and boundaries | GPL-2.0 | 4,000 by hash |
| [libinjection](https://github.com/client9/libinjection/tree/master/data) `data/` | BSD-3-Clause | 4,000 attacks by hash, and its false positives as ordinary values |
| [HttpParamsDataset](https://github.com/Morzeux/HttpParamsDataset) | MIT | 2,000 attacks and 2,000 normal values by hash |
| [Superviz25-SQL](https://doi.org/10.5281/zenodo.17086037) (Quetel et al., 2025), `dataset.csv`'s user inputs | MIT | 2,000 attacks and 500 normal values by hash |
| [OWASP Web Security Testing Guide](https://github.com/OWASP/wstg) 4.2, the SQL injection, MySQL, and PostgreSQL pages | CC BY-SA 4.0 | its SQL-like code and URL parameters |

Each is pinned to a commit (the OWASP guide's is its `v4.2` tag's), or
for Superviz25-SQL, a Zenodo record version. Its CSV is 1.05 GB, with
its 335,192 SQL injection rows first, so `fetch_data.py` reads only
those (about 300 MB) and the next 50,000 normal rows, keeps each row's
distinct `user_inputs` (a query's inputs joined by spaces, as the
dataset gives them), and checks the rows' counts and hashes against its
pins. The record's other 1,089
malicious rows, insider-attack queries rather than injected inputs,
aren't read. sqlmap's payloads are templates:
`corpus.py` fills their placeholders and puts each alone and in each of
sqlmap's boundaries (a prefix that breaks out, and a suffix that closes
the context). libinjection's lines are URL-decoded. `corpus.py` also
has about 180 hand-written payloads aimed at the lexical edges: quotes
and backslashes in each combination, each dialect's comments, MySQL's
executable comments and hints, `$$`, `E'`, `U&'`, NUL and Ctrl-Z, quote
lookalikes, DuckDB's Unicode spaces, each placeholder style's marker,
and names at each dialect's length limits.

## Regressions and licenses

`regressions.json`, if present, keeps values that once exposed a
problem, so they run whatever the samples pick, each with its source,
license, and finding. Whether a value is copied there depends on its
suite's license (this isn't legal advice):

| Suite | In `regressions.json` |
| ----- | --------------------- |
| hand-written | literally |
| PayloadsAllTheThings, SecLists, HttpParamsDataset, Superviz25-SQL (MIT), libinjection (BSD-3-Clause) | literally, with the suite's notice added to `REGRESSIONS-NOTICES.md` |
| sqlmap (GPL-2.0), the OWASP guide (CC BY-SA 4.0), anything unlicensed | by reference: `{"suite", "sha1"}`, the SHA-1 of its UTF-8, found again in the downloaded suite |

Minimized payloads are usually a few characters, better kept as
hand-written values; a problem worth guarding for good belongs in a
test in `src/`.

## Prior art

This follows the design of the SQL injection evaluation Mike Samuel
wrote for the safe-composition SQL tags: the suites and their pinned
commits, the sqlmap expansion, the token checks, the MySQL modes as
SQLGlot subclasses, and the license policy for regressions come from
there. What's new here: the parse-tree comparison, the real SQLite and
DuckDB runs, the parameter contexts, and the profile-by-setting matrix.

## Results

Wherewith's `sqli-bench` branch on 2026-12-15, built to Python with
Temper at `a76209762` (the commit CI pins): 16,896 values (13,982
attacks and 2,914 ordinary), 232 context and setting cells, in 9.1
minutes with `--jobs 2`, at most 176 MiB a process. No failures where a
profile's assumptions hold. Superviz25-SQL, new in this run, added 2,000
attacks and 500 ordinary values and no failures outside the controls.
A rerun after counting crashes apart from refusals (7.2 minutes with
`--jobs 4`) gave the same numbers and no crashes; the common queries'
SQLite and DuckDB round trips now count the 422 values with a NUL as
refused, where they had counted them as preserved.

| What | Result |
| --- | --- |
| Values in every value position, every builder and common query, every profile | always bound: the SQL is the baseline's exactly, and the parameters exactly the values; SQLite and DuckDB return every value exactly, in each style they take |
| `quoteString`, every profile, where its assumptions hold | no failures; every value preserved, except under `NO_BACKSLASH_ESCAPES`, where `mysql`'s escapes come back doubled (543 values, 2 of them ordinary), as designed |
| `postgres` `quoteString`, `standard_conforming_strings` on and off | no failures; every value preserved in both, since a string with a `\` is written `E'…'` (before that, 107 values broke out with the setting off, such as `\'-- `) |
| `quoteName` and names in builder and common query holes, every profile and setting | no failures; every name preserved (SQLite and DuckDB agree), including pairs of pieces side by side and around a `.` |
| A name beside a value, in each placeholder style | no failures: `%s` formats back to the `?` rendering, and a name holding `@` or `:` is refused in its named style by every builder (before, 528 values each slipped through database builders) |
| Holes in quotes, comments, and beside placeholders | refused by every builder (37 cases) |
| `mysqlNoBackslashEscapes` without that mode | fails, as documented: 107 values, such as `\'-- ` |
| Controls: naive formatting, and `SqlValue.toString` | fail everywhere, as expected; `toString` only where doubling `'` isn't enough: MySQL's backslashes, `standard_conforming_strings` off, and NUL in PostgreSQL |

Refused, by design: NUL (except in `mysql` strings) and lone
surrogates; 10,391 of the payloads as names in builder holes, since
`Identifier` takes only names every database takes (64 characters,
no trailing whitespace, and so on), so the long payloads are covered
by SQLite's and DuckDB's `quoteName`, which take any length; and, in
common queries, values with a NUL (422) and `LIKE` patterns that use
the escape character other than before `%`, `_`, or itself (375),
which databases read differently.

Common queries, before and after the previous round of additions: names in 12
cells, now 24 (a name alone, beside five together), the 24 pair cells,
and 12 value positions in 4 templates rendered 20 ways, now 17 in 6
templates rendered 36 ways (beside words and after comments, and each
also as canonical common SQL).

Not yet run: MySQL and MariaDB servers as readers.
