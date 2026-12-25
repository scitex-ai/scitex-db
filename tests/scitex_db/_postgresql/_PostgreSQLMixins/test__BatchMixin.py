#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Tests for scitex_db._postgresql._PostgreSQLMixins._BatchMixin.

The mixin owns pure helpers that build PostgreSQL INSERT SQL strings,
flatten record dicts into positional parameter tuples, map pandas dtypes
to Postgres column types, and validate dataframe_to_sql's if_exists
choice. These exercise the mixin against real Python data — no live
database, no mocks (STX-NM* / TQ001/TQ002/TQ003/TQ007 clean).
"""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

import pandas as pd
import pytest

# Skip the entire module if psycopg2 is not importable: the
# _PostgreSQLMixins package __init__ pulls in _BlobMixin which `import
# psycopg2` at module load.
psycopg2 = pytest.importorskip("psycopg2")

from scitex_db._postgresql._PostgreSQLMixins._BatchMixin import _BatchMixin
from scitex_db._postgresql._PostgreSQLMixins._ConnectionMixin import _ConnectionMixin

# ----------------------------------------------------------------------------
# _prepare_insert_query — pure SQL string builder
# ----------------------------------------------------------------------------


def test_prepare_insert_query_uses_table_name_in_insert_clause():
    # Arrange
    mixin = _BatchMixin()
    record = {"a": 1}
    # Act
    query = mixin._prepare_insert_query("users", record)
    # Assert
    assert query == "INSERT INTO users (a) VALUES (%s)"


def test_prepare_insert_query_orders_columns_by_record_key_order():
    # Arrange
    mixin = _BatchMixin()
    record = {"col1": "v1", "col2": 2, "col3": True}
    # Act
    query = mixin._prepare_insert_query("t", record)
    # Assert
    assert query == "INSERT INTO t (col1, col2, col3) VALUES (%s, %s, %s)"


def test_prepare_insert_query_produces_one_placeholder_per_column():
    # Arrange
    mixin = _BatchMixin()
    record = {"a": 1, "b": 2, "c": 3, "d": 4, "e": 5}
    # Act
    query = mixin._prepare_insert_query("t", record)
    # Assert
    assert query.count("%s") == 5


# ----------------------------------------------------------------------------
# _prepare_batch_parameters — record-dict → positional tuple flattening
# ----------------------------------------------------------------------------


def test_prepare_batch_parameters_returns_empty_list_for_no_records():
    # Arrange
    mixin = _BatchMixin()
    # Act
    params = mixin._prepare_batch_parameters([])
    # Assert
    assert params == []


def test_prepare_batch_parameters_returns_tuple_per_record():
    # Arrange
    mixin = _BatchMixin()
    records = [{"a": 1, "b": 2}, {"a": 3, "b": 4}, {"a": 5, "b": 6}]
    # Act
    params = mixin._prepare_batch_parameters(records)
    # Assert
    assert params == [(1, 2), (3, 4), (5, 6)]


def test_prepare_batch_parameters_orders_values_by_first_record_keys():
    # Arrange
    mixin = _BatchMixin()
    # Second record has keys in a different order; the helper must use
    # the first record's key order to keep column alignment with the
    # INSERT statement built from the same first record.
    records = [
        {"name": "Alice", "age": 25},
        {"age": 30, "name": "Bob"},
    ]
    # Act
    params = mixin._prepare_batch_parameters(records)
    # Assert
    assert params == [("Alice", 25), ("Bob", 30)]


# ----------------------------------------------------------------------------
# _map_dtype_to_postgres — pandas dtype → Postgres column type
# ----------------------------------------------------------------------------


def test_map_dtype_to_postgres_returns_bigint_for_int64_dtype():
    # Arrange
    mixin = _BatchMixin()
    dtype = pd.Series([1, 2, 3]).dtype
    # Act
    mapped = mixin._map_dtype_to_postgres(dtype)
    # Assert
    assert mapped == "BIGINT"


def test_map_dtype_to_postgres_returns_double_precision_for_float64_dtype():
    # Arrange
    mixin = _BatchMixin()
    dtype = pd.Series([1.0, 2.5]).dtype
    # Act
    mapped = mixin._map_dtype_to_postgres(dtype)
    # Assert
    assert mapped == "DOUBLE PRECISION"


def test_map_dtype_to_postgres_returns_timestamp_for_datetime_dtype():
    # Arrange
    mixin = _BatchMixin()
    dtype = pd.Series(pd.to_datetime(["2024-01-01", "2024-02-01"])).dtype
    # Act
    mapped = mixin._map_dtype_to_postgres(dtype)
    # Assert
    assert mapped == "TIMESTAMP"


def test_map_dtype_to_postgres_returns_boolean_for_bool_dtype():
    # Arrange
    mixin = _BatchMixin()
    dtype = pd.Series([True, False, True]).dtype
    # Act
    mapped = mixin._map_dtype_to_postgres(dtype)
    # Assert
    assert mapped == "BOOLEAN"


def test_map_dtype_to_postgres_returns_text_for_object_dtype():
    # Arrange
    mixin = _BatchMixin()
    dtype = pd.Series(["x", "y", "z"]).dtype
    # Act
    mapped = mixin._map_dtype_to_postgres(dtype)
    # Assert
    assert mapped == "TEXT"


# ----------------------------------------------------------------------------
# dataframe_to_sql — if_exists guard
# ----------------------------------------------------------------------------


def test_dataframe_to_sql_rejects_unknown_if_exists_value():
    # Arrange
    mixin = _BatchMixin()
    df = pd.DataFrame({"a": [1, 2]})
    # Act
    ctx = pytest.raises(ValueError)
    # Assert
    with ctx:
        mixin.dataframe_to_sql(df, "t", if_exists="bogus")


@pytest.mark.parametrize(
    "records",
    [[{"a": 1}, {"a": 2, "b": 99}], [{"a": 1, "b": 5}, {"a": 2}]],
)
def test_prepare_batch_parameters_refuses_records_with_different_keys(records):
    # Arrange
    mixin = _BatchMixin()
    # Act
    ctx = pytest.raises(ValueError, match="same keys")
    # Assert
    with ctx:
        mixin._prepare_batch_parameters(records)


def test_prepare_batch_parameters_refuses_a_batch_that_differs_from_the_statement():
    # Arrange
    mixin = _BatchMixin()
    # Act
    ctx = pytest.raises(ValueError, match="same keys")
    # Assert
    with ctx:
        mixin._prepare_batch_parameters([{"b": 1}], ["a"])


# ----------------------------------------------------------------------------
# dataframe_to_sql against a real, throw-away PostgreSQL server
# ----------------------------------------------------------------------------


def _server_programs():
    """Folder with initdb and pg_ctl, or None."""
    found = shutil.which("initdb")
    folders = [Path(found).parent] if found else []
    folders += sorted(Path("/usr/lib/postgresql").glob("*/bin"), reverse=True)
    for folder in folders:
        if (folder / "initdb").exists() and (folder / "pg_ctl").exists():
            return folder
    return None


class _Database(_BatchMixin, _ConnectionMixin):
    """The two parts under test, on a connection made by the fixture."""

    def __init__(self, connection):
        self.conn = connection
        self.cursor = connection.cursor()


@pytest.fixture(scope="module")
def server(tmp_path_factory):
    programs = _server_programs()
    if programs is None:
        pytest.skip("no PostgreSQL server programs")
    root = tmp_path_factory.mktemp("pg")
    data = root / "data"
    # A socket path has a length limit, so the socket goes to a short folder.
    socket = Path(subprocess.check_output(["mktemp", "-d", "/tmp/pgXXXXXX"], text=True).strip())
    subprocess.run(
        [programs / "initdb", "-D", data, "-U", "tester", "-A", "trust", "--no-sync"],
        check=True,
        capture_output=True,
    )
    subprocess.run(
        [programs / "pg_ctl", "-D", data, "-w", "-l", root / "log"]
        + ["-o", f"-k {socket} -c listen_addresses='' -c fsync=off", "start"],
        check=True,
        capture_output=True,
    )
    yield str(socket)
    subprocess.run(
        [programs / "pg_ctl", "-D", data, "-m", "immediate", "stop"],
        check=True,
        capture_output=True,
    )
    shutil.rmtree(socket, ignore_errors=True)


@pytest.fixture
def database(server):
    connection = psycopg2.connect(host=server, user="tester", dbname="postgres")
    connection.cursor().execute("DROP TABLE IF EXISTS t")
    connection.commit()
    yield _Database(connection)
    connection.close()


def _rows(database, query="SELECT count(*) FROM t"):
    database.conn.rollback()
    database.cursor.execute(query)
    return database.cursor.fetchone()[0]


FRAME = pd.DataFrame({"a": [1, 2], "b": ["x", "y"]})


def test_default_creates_a_missing_table(database):
    # Arrange
    frame = FRAME
    # Act
    database.dataframe_to_sql(frame, "t")
    # Assert
    assert _rows(database) == 2


def test_default_refuses_an_existing_table(database):
    # Arrange
    database.dataframe_to_sql(FRAME, "t", if_exists="replace")
    # Act
    call = lambda: database.dataframe_to_sql(FRAME, "t")
    # Assert
    with pytest.raises(ValueError, match="already exists"):
        call()


def test_refused_call_adds_no_rows(database):
    # Arrange
    database.dataframe_to_sql(FRAME, "t", if_exists="replace")
    # Act
    try:
        database.dataframe_to_sql(FRAME, "t")
    except ValueError:
        pass
    # Assert
    assert _rows(database) == 2


def test_append_adds_rows_to_an_existing_table(database):
    # Arrange
    database.dataframe_to_sql(FRAME, "t", if_exists="replace")
    # Act
    database.dataframe_to_sql(FRAME, "t", if_exists="append")
    # Assert
    assert _rows(database) == 4


def test_time_with_zone_comes_back_as_the_same_instant(database):
    # Arrange
    instant = pd.Timestamp("2026-12-25 20:00", tz="Asia/Tokyo")
    database.execute("SET SESSION TIME ZONE 'Asia/Tokyo'")
    # Act
    database.dataframe_to_sql(pd.DataFrame({"at": [instant]}), "t", if_exists="replace")
    # Assert
    assert _rows(database, "SELECT extract(epoch FROM at) FROM t") == instant.timestamp()


@pytest.mark.parametrize(
    "dtype, value",
    [
        ("int64", 9007199254740993),
        ("Int64", 9007199254740993),
        ("uint32", 4294967295),
        ("uint64", 18446744073709551615),
        ("int32", -2147483648),
        ("float64", 1766643912.123),
        ("float32", 0.5),
    ],
)
def test_number_comes_back_unchanged(database, dtype, value):
    # Arrange
    frame = pd.DataFrame({"a": pd.Series([value], dtype=dtype)})
    # Act
    database.dataframe_to_sql(frame, "t", if_exists="replace")
    # Assert
    assert _rows(database, "SELECT a FROM t") == value
