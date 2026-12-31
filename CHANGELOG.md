# Changelog

All notable changes to `scitex-db` are documented here.

The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/);
versions follow [Semantic Versioning](https://semver.org/).

## [Unreleased]

## [0.7.1] - 2027-01-01

### Fixed

- Default SQLite deduplication refuses differences in generated columns, case-insensitive omitted text, and non-rowid integer keys. Migration also recognizes these keys correctly.
- SQLite array updates with autocommit now find the requested rows. PostgreSQL array updates honor `where` and report missing targets.
- PostgreSQL `save_array()` refuses object, structured and masked arrays whose raw bytes would lose values or masks.
- PostgreSQL batch inserts accept NumPy integer and floating-point values through the driver’s native number adapters.
- SQLite migration reads continue past NULL keys at batch boundaries, and preflight identifies NULL primary keys that PostgreSQL would reject.
- PostgreSQL `load_array()` applies `where` when filtering by explicit IDs.
- Rebuilt the bundled HTML documentation and replaced deployment examples with portable templates.
- `get_rows()` preserves large integers alongside NULL or fractional values on both backends, and SQLite CSV imports keep them in untyped columns.

## [0.7.0] — 2026-12-25

### Changed

These follow from the repairs below and can change what existing code does:

- PostgreSQL `dataframe_to_sql()` raises for an existing table unless `if_exists`
  is "append" or "replace".
- PostgreSQL refuses a transaction inside an open one. `load_from_csv()` and
  `save_array()` open their own.
- `load_from_csv()` on SQLite stores NA or None in a text column as text, not NULL.

### Fixed

- SQLite `save_to_csv()` and `load_from_csv()` keep the values: "007" came back as
  "7", "NA" and "None" as NULL, and a large integer beside a NULL lost its last
  digit. With `if_exists="replace"` the columns keep their declared types. CSV
  columns that the table does not have are named in a warning.
- `check_health(fix_issues=True)` never repaired anything. It now rebuilds damaged
  indexes and checks again; tables are not touched. When data itself is damaged,
  it changes nothing and recommends a restore from backup.
- PostgreSQL `transaction()`: every `execute()` and `executemany()` inside it was
  committed at once, so a failure undid nothing. Now nothing is kept before the
  end. `load_from_csv(if_exists="replace")` keeps the old rows when the import
  fails. A second transaction inside an open one is refused, as on SQLite, and
  a transaction with a failed statement raises instead of ending in silence.
- `SQLite3(path, use_temp=True)`: the temporary copy missed the newest committed
  rows while another connection had the database open (they were still in the
  `-wal` file). The copy now holds every committed row.
- PostgreSQL `dataframe_to_sql`: the default `if_exists="fail"` never looked
  whether the table exists, so a second call doubled the rows. It now raises
  `ValueError` for an existing table, and creates a missing one.
- PostgreSQL `dataframe_to_sql`: a time column with a zone became `TIMESTAMP`
  and lost the zone. It is now `TIMESTAMPTZ`.
- PostgreSQL `dataframe_to_sql`: float64 columns became `REAL`, which keeps about
  seven digits, and int64 columns `INTEGER`, which refuses values above 2147483647.
  They are now `DOUBLE PRECISION` and `BIGINT`; uint64 is `NUMERIC(20)`.

## [0.6.0] — 2026-12-25

### Fixed

- `reorder_columns()`, `sort_columns()`, `drop_columns()` and `drop_column(force_recreate=True)`
  on SQLite keep UNIQUE, CHECK, COLLATE, REFERENCES, AUTOINCREMENT, generated columns, indexes and
  triggers. Before, they returned `True` and the new table had lost them, so rows that the table
  had refused were accepted.
- These functions work with column names that need quotes, and no longer roll back the writes of
  an open transaction: inside one they change nothing and return `False`.

- The SQLite to PostgreSQL preflight accounts for table constraints. A UNIQUE constraint is carried
  as a unique index. CHECK, foreign keys, COLLATE, generated columns and a UNIQUE that ignores case
  are named as not carried, and the verdict is NOT READY until they are declined by name with a
  reason (`excluded_objects`). Before, they were lost and the verdict was READY.

### Changed

- A column that a constraint, an index or a trigger uses is not dropped by `drop_columns()` and
  `drop_column(force_recreate=True)`; they return `False`, as `drop_column()` already did.

## [0.5.0] — 2026-12-25

### Added

- `scitex_db.NotDuplicatesError`, the error `delete_sqlite3_duplicates()` raises, can be imported
  from the package.

### Fixed

- `delete_sqlite3_duplicates()` with the default `columns="all"` no longer deletes rows that are
  no duplicates. "all" compares the columns that are no primary key, no BLOB (unless
  `include_blob=True`) and do not end in `_at`. When rows that match in these columns differ in a
  left-out column other than a surrogate `INTEGER PRIMARY KEY`, preview and apply raise
  `NotDuplicatesError` (a `ValueError`) that names the columns, and nothing is deleted. Before,
  such rows were deleted. Default behaviour changes: the old result needs the columns by name, for
  example `columns=["name", "value"]`; columns given by name are used as given, without this check.
- `SQLite3.insert_many()` and `replace_many()` raise `ValueError` and write nothing when the rows
  do not all have the same keys. Before, the columns came from the first row only: a value under
  a key that only a later row had was dropped without notice, and a missing key was stored as
  NULL. An error was chosen over the union of the keys: one statement writes all rows, and a
  filled-in NULL would override the default of the column. Default behaviour changes: rows with
  different keys now raise. PostgreSQL `insert_many()` checks every record against the first one
  before the first batch is sent; before, each batch took the columns from its own first record.
- `SQLite3.update_many()` refuses a call without `where` with `ValueError` and changes no row.
  Before, every input row was written to the whole table and the last one won, so all rows
  ended with the same values. Default behaviour changes: a call without `where` now raises;
  give the predicate, for example `where="id = ?"`. An empty row list is still a no-op.
  With several rows, a `where` that does not depend on the row (`"1=1"`, `"active = 1"`) is refused
  for the same reason; rows with different keys are refused as in `insert_many()`. The value of
  each `?` is the row's value of the column in front of it, also without spaces (`"id=?"`).
- `SQLite3.transaction()` undoes everything written in the block when the block fails. Before,
  `executemany()`, `save_blob()` and `autocommit=True` committed in the middle, so earlier rows and
  earlier batches of `insert_many()` stayed. A batch, table or array write inside `transaction()`
  waited for ever on a lock the block already held; it now joins the transaction. An inner failure
  that the caller handles undoes the inner write only.
- numpy scalars are stored as numbers or text. Before, `np.int64(3)` and `np.float32(0.5)` were
  stored as raw bytes, and `WHERE id = 3` did not find the row. Rows written before keep their
  bytes. Named parameters (a `dict`) are converted too.
- `SQLite3.save_array()` honours `where` and every id in `ids`. Before, `where` was ignored and a
  new row was inserted, only the first id was updated, and an id without a row reported success.
  A selection without a row now raises `ValueError`. `save_arrays()` takes `where` too.
- Object, masked and structured arrays: `save_blob()` keeps their values and mask; `save_array()`
  refuses them with `ValueError`. Before, object arrays were stored as memory addresses and could
  not be read back, and a mask was dropped.
- `SQLite3.load_array()` returns rows in the order of a list of `ids`, and raises `ValueError` when an
  integer column has NULL rows. Before, the rows came in table order and NULL became
  -9223372036854775808. Tables without an `id` column still load.
- `SQLite3.load_blob(key=..., where=...)` puts the condition in brackets. Before, an `OR` in `where`
  could return the blob of another key.
- `SQLite3.get_rows(columns=...)` raises `sqlite3.OperationalError` for a column the table does not
  have. Before, the column came back filled with its own name.
- `scitex-db inspect-db` names the problem in one line when a table does not exist or the file is no
  SQLite database. Before, it printed a traceback.

## [0.4.0] — 2026-12-25

### Added

- `deploy/postgres/backup/basebackup-primary.sh` with a weekly timer: a full physical copy of the
  primary, confirmed on the second machine by SHA-256, the newest three kept. `--check-age` fails
  when no recent copy exists. Archived WAL can only be replayed from such a copy.

### Fixed

- `check_health()`, `batch_health_check()` and `scitex-db check-health` work without the `scitex`
  package. Before, they stopped at every existing file.
- The health check finds damaged data. Before, the array and blob checks ignored every error and
  always answered "loadable". Now every array and blob is decoded, arrays are compared with their
  stored hash, and the issue names table, column and value. Pickles are not loaded.
- A file with unreadable data or a failed integrity check is `CRITICAL`; it could be `HEALTHY`.
- A file of 0 bytes is `ISSUES_FOUND`, and one shorter than a SQLite header is `CRITICAL`. Both were
  `HEALTHY`, because SQLite opens them as new databases.
- Table names that need quoting no longer end the scan.

### Changed

- `scitex-db check-health` prints the status of each file, supports `--json`, and exits with 1
  when a file is not `HEALTHY`.

## [0.3.1] — 2026-12-25

### Added

- `dump-primary.sh`: `SCITEX_PG_OFFSITE_KEEP_DAYS` removes this instance's copies on the second
  machine after that many days, only when the run's own dumps are confirmed there. Unset, they stay
  for ever, as before. `--offsite-dry-run` names what would go.

### Security

- `scitex-pg-dump@.service` writes its files for the owner only (`UMask=0077`).

## [0.3.0] — 2026-12-24

**Behaviour change:** a `where` that cannot be evaluated in SQLite
`insert_many`/`replace_many` now raises `ValueError`. Code that relied on such
rows being skipped has to correct the filter or catch the error.

### Added

- `deploy/postgres/backup/scitex-pg-dump@.{service,timer}`: template units that
  run the nightly dump lane (`dump-primary.sh`, same 900 s bound, same
  `OnFailure=` alert) for any further cluster, e.g. one inside a container via
  `SCITEX_PG_EXEC="docker exec ..."`. Env `~/.scitex/pg/dump-NAME.env`, log
  `dump-NAME.log`; the timer has no default schedule and is refused by systemd
  until a `schedule.conf` drop-in states one.

### Fixed

- SQLite `insert_many`/`replace_many`: a `where` that cannot be evaluated for a
  row (misspelled column, missing field, syntax error) raises `ValueError` and
  writes nothing. Before, those rows were skipped with only a log warning, so
  data could be lost while the call returned normally.
- SQLite `insert_many`/`replace_many`/`update_many`: an empty list returns
  cleanly instead of raising `IndexError` (#160).
- The same three methods check `batch_size` before entering a transaction, so a
  bad size no longer commits the caller's pending writes (#161).
- `SQLite3.backup(progress=...)` is annotated as it is called, with two integers
  (#146).

## [0.2.4] — 2026-12-03

Re-release. `v0.2.2` and `v0.2.3` were tagged but never reached PyPI: their
release runs were cancelled after 24 h without a runner. 0.2.4 is the first
PyPI release after 0.2.1 and ships the current `develop` head, so it carries
the 0.2.2/0.2.3 content plus everything merged since.

Summary of what reaches PyPI users of 0.2.1:

- **Portable store seam and live schema changes** (from 0.2.2): `_url`,
  `describe_backend`, `portable_sql`, `execute_ddl`/`should_run_ddl` and
  `begin_write`; a public schema-change module with preflight, lock-cost,
  `add_deferrable_fk` and `observe_fk`.
- **Deployment assets**: declared PostgreSQL server/replica, WAL offsite and
  nightly dump lanes, `wal_level=logical` with more WAL senders/slots, atomic
  WAL archiving, and offsite WAL confirmation by size + sha256.
- **Dependencies**: the unused `scitex-core` dependency is dropped (0.2.3).
- **SQLite correctness** (since 0.2.3): literal path handling and preserved
  reconnect policy; array shape metadata parsed as literals (never executed);
  NULL/zero-row/all-NULL array handling aligned with the main reader;
  read-only inspection and duplicate previews; validation before transaction
  effects in CSV import/export, DDL flags/versions and batch sizes;
  exclusively allocated temporary copies; native exception classes preserved;
  configured busy timeout preserved; `VACUUM INTO` destinations bound.
- **Lint**: the leaf-owned STX-DB002 warning for direct store-related
  environment lookups passed to `Path`.
- **Documentation**: README, quick starts, CLI, installation, migration,
  mixin and observer guidance corrected against verified behavior; the
  bundled Sphinx HTML is refreshed from the strict build.

### Changed
- The release workflow no longer runs through the vendored Spartan-only
  `.github/ci/*-in-sif.sh` scripts (removed). Tests run through the same org
  `pytest-matrix` reusable as PR CI, on the tagged commit; build, PyPI trusted
  publishing and the GitHub Release run on GitHub-hosted runners. A preflight
  refuses a tag that is not on `main`, does not match `pyproject.toml`, or is
  already on PyPI.

### Fixed
- The temporary-copy cleanup tests compared full listings of the shared system
  temp directory, which concurrent xdist workers and other CI jobs also write
  (nightly `main` failure 2026-12-02). They now observe a directory each test
  owns via `tempfile.tempdir`; the real `mkstemp` still allocates there.
- Configure subprocess coverage declaratively via coverage `patch = ["subprocess"]`; `tests/conftest.py` no longer writes `.pth` files into site-packages or overwrites caller-owned coverage environment variables.

### Documentation
- Clarify SQLite input-row batch filtering, suppressed evaluation errors and
  transaction-entry commits of prior caller work; runtime behavior is unchanged.


### Fixed

- Return without a batch write when a valid SQLite `insert_many`/`replace_many` filter excludes every supplied row, instead of indexing an empty filtered list. Existing transaction policy is unchanged.

### Fixed

- Preserve native SQLite exception classes, arguments and error metadata through `get_rows`, matching `execute`. Remove the generic `Query execution failed:` wrapper while retaining successful result formats.

### Fixed

- Allocate SQLite temporary copies exclusively so same-basename sources cannot overwrite each other or share close-time cleanup. Remove allocated files on copy-source failure; this does not establish live-database snapshot consistency.

### Documentation

- Qualify SQLite query classification as keyword routing: PRAGMA assignments can mutate while read-classified, and trigger bodies can be split into classification fragments. Runtime access controls and parser behavior are unchanged.

### Fixed

- Preserve the configured SQLite connection timeout in writable modes instead
  of replacing it with an undocumented five-minute busy-handler budget.

- Refuse invalid CSV import `if_exists` policies before CSV reads or transaction
  entry, preserving pending caller work on invalid-policy refusal.

- Open the CSV reader before entering the import transaction so missing, empty
  and directory sources preserve pending caller work; close the reader on exit.

- Validate CSV import batch and chunk sizes before opening a transaction,
  preserving pending caller work and target schema/data on invalid-size refusal.

- Reject invalid SQLite CSV export batch sizes before SQL or output changes,
  preventing zero-size loops and accidental output truncation.

- Close SQLite backup destination connections even when a progress callback
  raises, preserving the existing callback and wrapped-error behavior.

- Bind SQLite `vacuum(into=...)` destinations as SQL values so filenames with
  apostrophes copy successfully while retaining the existing transaction boundary.


### Documentation

- Qualify observer dispatch, notifications before commit, live cursor ownership and
  callback exception isolation; preserve executable logic and public annotations.

- Qualify read-only worker guidance: WAL readers can create sidecars in writable
  directories while main-database content remains read-only.

- Qualify cutover quiescence and retirement guidance: equal row counts and a
  completion marker do not prove writers stopped; document bounded observation
  evidence, marker-stage refusal and per-path retirement verification.

- Update the portable-store proposal to current location/DDL/transaction/report
  contracts while retaining unmet lifecycle, native PostgreSQL and linter requirements.

- Consolidate CLI guidance and correct help depth, JSON flag scope, limited
  API/MCP inventories and skill installation destination/side-effect contracts.

- Replace invalid README database/repair examples with a disposable verified
  SQLite quick start,accurate backend composition and command-specific CLI scope.

- Correct installation dependencies,PostgreSQL driver and standalone namespace
  guidance; distinguish installed profile checks from umbrella/native adoption.

- Consolidate quick starts around a disposable verified SQLite example; correct
  context-manager, maintenance-keyword, backend and health-provider guidance.

- Correct migration observation imports, evidence/refusal boundaries, advisory
  locking and stored-schema-text guidance; state native PostgreSQL coverage limits.

- Correct the mixin guide's base-inheritance and backend method-name claims;
  replace stale coverage counts with source owners and actual test scope.

- Describe existing floating mixed-NULL reader results and the unresolved
  array-dictionary alignment gap, with native behavioral controls.

### Fixed

- Reject non-boolean DDL run flags before collecting statements or opening a
  cursor, preventing truthy strings such as `"False"` from running schema changes.

- Validate the required DDL version even when the observed store version is
  unknown, preventing invalid inputs from authorizing schema changes.

- Add the leaf-owned STX-DB002 warning for direct store-related environment
  lookups passed to Path, with explicit syntax and false-positive limits.

- Honor provided per-row compression flags with raw array dtype/shape fallback
  hints, retaining the existing no-flag and empty-frame paths.

- Fill NULL rows in floating array dictionaries with NaN arrays, matching the
  main reader while retaining existing non-floating handling.

- Honor explicit scalar `shape=()` fallback hints in binary and DataFrame array
  helpers by checking hint presence instead of truthiness.

- Return `None` for all-NULL payload columns in array dictionaries, matching
  the main reader's absence result while retaining populated neighboring arrays.

- Reject array-dictionary selections without dtype/shape metadata or usable hints
  instead of reusing a preceding column's arrays or raising an unbound-local error.

- Handle zero-row DataFrames in array helpers: the dictionary maps recognized
  columns to `None`, matching `load_arrays`, and the in-place decoder preserves
  the empty frame without a Pandas assignment error. Present zero-length
  NumPy arrays retain their shape and dtype.
- Infer default DataFrame array columns from dtype/shape companions rather
  than suffix filtering. Scalar/hash fields are excluded and actual payloads
  with metadata-like names remain discoverable; explicit columns and hint-based
  decoding retain their existing paths.
- Forward each row's compression flag in `get_array_dict` and normalize
  integer/text flags in `decode_array_columns`, matching the main array reader.
  Numeric DataFrames from `get_rows` can decode raw and compressed payloads
  from both wrapper-created and pre-existing native SQLite tables.
- Parse `binary_to_array` shape metadata with `ast.literal_eval`, matching the
  main array reader. Python expressions in shape strings are rejected instead
  of executed, including calls through the DataFrame decoding helpers.

## [0.2.1] — 2026-08-02

### Added

- `STX-DB001` — the `SQLite3(...)` construction rule, registered through the
  `scitex_dev.linter.plugins` entry point so scitex-linter discovers it. The
  rule states its own limits: plain AST detection, no seeing through wrapper
  functions, fires wherever `SQLite3(` literally appears.
- A gate pinning prose to the rule corpus: every `STX-DB###` named in `docs/`
  or the skill docs must be defined by the plugin, or listed as an open
  proposal with a written reason. A companion test fails if such an exemption
  outlives the rule landing, and the rule-id extractor is itself tested to fire
  and to not over-fire — a broken extractor would make both gates vacuous.

### Fixed

- `docs/portable-store-seam-surface.md`, published in 0.2.0, told another
  package to add `STX-DB002` "in the existing plugin beside `STX-DB001`" and to
  "state its limits as plainly as DB001 states its own" — while the plugin was
  on neither `main` nor `develop`. It had sat unmerged on a branch since
  2026-07-05, so the published surface pointed a reader at code this repository
  did not carry. Landing the rule makes the claim true; the new gate is what
  stops the next one.

### Note

The 0.2.0 gate (`tests/scitex_db/test__skills.py`) did not cover this: it scans
the skill docs for `db.<method>(` calls only, so `docs/` was unguarded. Two
gates now, over different prose and different claims.

## [0.2.0] — 2026-08-02

First release containing the SQLite→PostgreSQL migration toolkit. The work
landed on `develop` between 2026-07-25 and 2026-08-02 and had never reached
`main`; `v0.1.12` predates all of it.

### Added

- `scitex_db._migrate` — the migration toolkit: introspection, DDL translation,
  trigger handling, row copy, verification, refusal, provenance markers, and a
  destination model.
- `observe_source()` — quiescence by **sampling**, not snapshotting. Reports the
  window it watched (`"no writer observed over 60s at 0.2s sampling"`) rather
  than a bare verdict, because a writer that opens, writes and closes is
  invisible to a point-in-time check. `finalize()` refuses to mark a migration
  complete when a writer was observed on the source during the run.
- `16_sqlite-to-postgres` skill — porting guidance drawn from a real migration
  in which **nine of twelve defects produced no error at all**.
- `docs/portable-store-seam-surface.md` — the receiving surface for a proposed
  stdlib-only store seam (DSN-vs-path, DDL statement counts, per-dialect write
  locks, live-backend reporting, portable SQL spellings).
- `tests/scitex_db/test__skills.py` — a gate asserting every `db.<method>(` in
  the skill docs resolves to a method that is actually implemented.

### Fixed

- Skill documentation claimed an interchangeability the code does not have.
  `13_mixins.md` listed twelve method names existing on neither backend and
  stated "call those names on either class"; the quick-start had three lines
  that could not run. Measured: `SQLite3` leaves 23 of the 59 base methods
  unimplemented, and the two backends spell the same operations differently.
- `cla.yml` no longer uses `secrets: inherit`. Both of its triggers are
  unauthenticated, and the repository holds a credential the callee never
  references.

### Note

`SQLite3` and `PostgreSQL` are **not** interchangeable and this release does not
make them so. See `13_mixins.md` for the measured divergence.

## [0.1.11] — 2026-05-25

### Fixed

- Populated empty `_BaseMixins` / `_PostgreSQLMixins` test directories with real,
  no-mock test files (PS-207). `_BaseConnectionMixin` gets 6 single-assert AAA
  tests; `_BatchMixin` gets 12 single-assert AAA tests.
- Replaced broken `ecosystem-clone` audit template with single-package
  `audit-all` gate.
- Disabled Codecov PR comments.
- Made `_sphinx_html` commit-back CI step non-fatal.

## [0.1.10] — 2026-05-19 (unreleased — release workflow failed)

### Changed

- Resynced release pipeline from scitex-dev v0.11.20.
- Standardized CI workflow set to scitex-dev canonical.

## [0.1.9] — 2026-05-18

### Changed

- Test-quality cleanup: cleared PA-306 (no mocks) and PA-307 (TQ rules)
  violations. Deleted pure-theater mock tests; replaced with real-collaborator
  tests using `tmp_path` SQLite databases.

## [0.1.8]

- Initial CHANGELOG entry — see git log for prior history.
