"""Damage done to real files is found, named and never repaired silently."""

import sqlite3
from contextlib import closing

import numpy as np
import pytest

from scitex_db import SQLite3, check_health


def _change(path, query, *values):
    with closing(sqlite3.connect(path)) as connection, connection:
        connection.execute(query, values)


@pytest.fixture
def database(tmp_path):
    path = tmp_path / "arrays.db"
    with SQLite3(str(path), compress_by_default=True) as db:
        db.create_table("m", {"id": "INTEGER PRIMARY KEY", "data": "BLOB"})
        for i, compress in enumerate([True, False], start=1):
            db.save_array(
                "m",
                np.arange(2048.0) + i,
                additional_columns={"id": i},
                compress=compress,
                verbose=False,
            )
        db.save_blob("objects", {"a": 1}, key="pickle")
        db.save_blob("objects", np.ones(500), key="array")
    yield path


def test_undamaged_file_is_healthy(database):
    # Arrange
    before = database.read_bytes()
    # Act
    report = check_health(str(database), verbose=False)
    # Assert
    assert (report["status"], report["issues"], database.read_bytes() == before) == ("HEALTHY", [], True)


@pytest.mark.parametrize(
    "query, kind, words",
    [
        (
            "UPDATE m SET data = zeroblob(length(data)) WHERE id = 2",
            "arrays",
            ["table 'm'", "column 'data'", "1 of 2", "value 2", "hash"],
        ),
        (
            "UPDATE m SET data = substr(data, 1, 50) WHERE id = 1",
            "arrays",
            ["table 'm'", "1 of 2", "value 1"],
        ),
        (
            "UPDATE m SET data_shape = '(3,)' WHERE id = 2",
            "arrays",
            ["table 'm'", "value 2"],
        ),
        (
            "UPDATE objects SET data = x'00' WHERE key = 'array'",
            "blobs",
            ["table 'objects'", "1 of 2"],
        ),
    ],
)
def test_damage_is_critical_and_names_its_place(database, query, kind, words):
    # Arrange
    _change(database, query)
    # Act
    report = check_health(str(database), verbose=False)
    named = [issue for issue in report["issues"] if all(word in issue for word in words)]
    # Assert
    assert (report["status"], report["loadability"][kind], len(named)) == ("CRITICAL", False, 1)


def test_pickle_is_not_executed(database, tmp_path):
    # Arrange: a pickle that would create a file when it is loaded
    marker = tmp_path / "executed"
    payload = f"cbuiltins\nopen\n(V{marker}\nVw\ntR.".encode()
    _change(database, "UPDATE objects SET data = ?, compressed = 0 WHERE key = 'pickle'", payload)
    # Act
    report = check_health(str(database), verbose=False)
    # Assert
    assert (report["status"], marker.exists()) == ("HEALTHY", False)


def test_table_name_with_a_space_is_scanned(database):
    # Arrange
    _change(database, 'CREATE TABLE "odd name" (x INTEGER)')
    _change(database, 'INSERT INTO "odd name" VALUES (1)')
    # Act
    report = check_health(str(database), verbose=False)
    # Assert
    assert {"name": "odd name", "row_count": 1} in report["tables"]


def test_file_that_is_no_database_is_critical(tmp_path):
    # Arrange
    path = tmp_path / "text.db"
    path.write_bytes(b"This is not a SQLite database.\n")
    # Act
    report = check_health(str(path), verbose=False)
    # Assert
    assert report["status"] == "CRITICAL"


@pytest.mark.parametrize(
    "content, status", [(b"", "ISSUES_FOUND"), (b"x", "CRITICAL"), (b"x" * 99, "CRITICAL")]
)
def test_file_without_a_header_is_not_healthy(tmp_path, content, status):
    # Arrange
    path = tmp_path / "short.db"
    path.write_bytes(content)
    # Act
    report = check_health(str(path), verbose=False)
    # Assert
    assert report["status"] == status
