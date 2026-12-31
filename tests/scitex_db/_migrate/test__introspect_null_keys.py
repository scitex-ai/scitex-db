"""SQLite permits NULLs in some primary keys that PostgreSQL rejects."""

import sqlite3
from contextlib import closing

import pytest

from scitex_db._migrate._introspect import connect_readonly, read_rows
from scitex_db._migrate._plan import Disposition, TablePlan
from scitex_db._migrate._preflight import preflight


@pytest.fixture(params=["id", "grp, id"])
def source(tmp_path, request):
    path = tmp_path / "source.db"
    key = request.param
    with closing(sqlite3.connect(path)) as conn, conn:
        conn.execute(f"CREATE TABLE t(grp TEXT, id TEXT, n INT, PRIMARY KEY({key}))")
        conn.executemany(
            "INSERT INTO t VALUES ('a', ?, ?)",
            [(None, 1), (None, 2), ("x", 3), ("y", 4), ("z", 5)],
        )
    yield path, key.split(", ")


@pytest.mark.parametrize("batch_size", [1, 2, 3])
def test_read_rows_continues_past_null_keys(source, batch_size):
    # Arrange
    path, keys = source
    with closing(connect_readonly(path)) as conn:
        # Act
        rows = read_rows(conn, "t", ["grp", "id", "n"], keys, batch_size=batch_size)
        values = sorted(row["n"] for row in rows)
    # Assert
    assert values == [1, 2, 3, 4, 5]


def test_preflight_identifies_null_primary_keys(source):
    # Arrange
    path, _ = source
    plan = {"t": TablePlan("t", Disposition.MIGRATE)}
    # Act
    report = preflight(str(path), plan)
    # Assert
    assert (report.ok, "NULL" in report.summary()) == (False, True)


def test_read_rows_quotes_table_and_column_names(tmp_path):
    # Arrange
    path = tmp_path / "quoted.db"
    with closing(sqlite3.connect(path)) as conn, conn:
        conn.execute('CREATE TABLE "a""b" ("x""y" INTEGER PRIMARY KEY)')
        conn.execute('INSERT INTO "a""b" VALUES (7)')
    # Act
    with closing(connect_readonly(path)) as conn:
        rows = list(read_rows(conn, 'a"b', ['x"y'], ['x"y']))
    # Assert
    assert rows == [{'x"y': 7}]
