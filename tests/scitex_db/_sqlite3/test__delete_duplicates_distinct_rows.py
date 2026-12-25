"""The default column choice must never delete rows that differ elsewhere."""

import sqlite3
from contextlib import closing

import pytest

from scitex_db import delete_sqlite3_duplicates
from scitex_db._sqlite3._delete_duplicates import DistinctRowsError


def _make(path, script):
    with closing(sqlite3.connect(path)) as connection, connection:
        connection.executescript(script)
    return path


def _rows(path, table):
    with closing(sqlite3.connect(path)) as connection:
        return connection.execute(f"SELECT * FROM {table} ORDER BY 1").fetchall()


@pytest.fixture
def subjects(tmp_path):
    return _make(
        tmp_path / "subj.db",
        "CREATE TABLE subj(name TEXT PRIMARY KEY, age INTEGER);"
        "INSERT INTO subj VALUES('ann',30),('bob',30),('cat',30),('dan',41);",
    )


@pytest.fixture
def recordings(tmp_path):
    return _make(
        tmp_path / "rec.db",
        "CREATE TABLE rec(id INTEGER PRIMARY KEY, ch TEXT, data BLOB, recorded_at TEXT);"
        "INSERT INTO rec VALUES(1,'c1',x'01','t1'),(2,'c1',x'02','t2'),(3,'c1',x'03','t3');",
    )


def test_default_columns_refuse_rows_with_different_text_keys(subjects):
    # Arrange
    path = str(subjects)
    # Act and Assert
    with pytest.raises(DistinctRowsError, match="name"):
        delete_sqlite3_duplicates(path, "subj", dry_run=False)


def test_refused_apply_keeps_every_subject(subjects):
    # Arrange
    path = str(subjects)
    # Act
    try:
        delete_sqlite3_duplicates(path, "subj", dry_run=False)
    except DistinctRowsError:
        pass
    # Assert
    assert _rows(subjects, "subj") == [
        ("ann", 30),
        ("bob", 30),
        ("cat", 30),
        ("dan", 41),
    ]


def test_refused_apply_keeps_every_recording(recordings):
    # Arrange
    path = str(recordings)
    # Act
    try:
        delete_sqlite3_duplicates(path, "rec", dry_run=False)
    except DistinctRowsError:
        pass
    # Assert
    assert len(_rows(recordings, "rec")) == 3


def test_preview_refuses_rows_with_different_text_keys(subjects):
    # Arrange
    path = str(subjects)
    # Act and Assert
    with pytest.raises(DistinctRowsError, match="name"):
        delete_sqlite3_duplicates(path, "subj", dry_run=True)


def test_named_columns_delete_the_rows_the_caller_asked_for(subjects):
    # Arrange
    path = str(subjects)
    # Act
    counts = delete_sqlite3_duplicates(path, "subj", columns=["age"], dry_run=False)
    # Assert
    assert counts == (4, 2)


def test_default_columns_delete_true_duplicates_under_an_integer_key(tmp_path):
    # Arrange
    path = _make(
        tmp_path / "dup.db",
        "CREATE TABLE t(id INTEGER PRIMARY KEY, a TEXT, b INTEGER);"
        "INSERT INTO t VALUES(1,'x',1),(2,'x',1),(3,'y',2);",
    )
    # Act
    counts = delete_sqlite3_duplicates(str(path), "t", dry_run=False)
    # Assert
    assert counts == (3, 1)
