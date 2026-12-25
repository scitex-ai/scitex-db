#!/usr/bin/env python3
"""Values come back as written, and a failed transaction leaves nothing behind."""

import sqlite3
import threading

import numpy as np
import pytest

from scitex_db import SQLite3


def _make(path, *statements):
    with SQLite3(str(path)) as db:
        for statement in statements:
            db.execute(statement)
    return str(path)


def _read(path, sql):
    connection = sqlite3.connect(path)
    try:
        return connection.execute(sql).fetchall()
    finally:
        connection.close()


def _run_failing_block(path, action):
    """Run ``action`` inside a transaction that then fails."""
    def _block():
        with db.transaction():
            action(db)
            raise RuntimeError("stop")

    with SQLite3(path) as db:
        _refusal(RuntimeError, _block)


def _refusal(error, action):
    """The message of the expected error, or None when ``action`` succeeds."""
    try:
        action()
    except error as raised:
        return str(raised)
    return None


def _finishes(action, seconds=5):
    """Whether ``action`` ends; a deadlock leaves the daemon thread behind."""
    worker = threading.Thread(target=action, daemon=True)
    worker.start()
    worker.join(seconds)
    return not worker.is_alive()


@pytest.fixture
def table(tmp_path):
    return _make(tmp_path / "t.db", "CREATE TABLE t (id INTEGER PRIMARY KEY, v, f)")


@pytest.fixture
def arrays(tmp_path):
    path = _make(
        tmp_path / "a.db",
        "CREATE TABLE a (id INTEGER PRIMARY KEY, name TEXT, data BLOB)",
        "INSERT INTO a (id, name) VALUES (1, 'x'), (2, 'y'), (3, 'z')",
    )
    return path


_WRITES = {
    "executemany": lambda db: db.executemany("INSERT INTO t (v) VALUES (?)", [(1,), (2,)]),
    "insert_many": lambda db: db.insert_many("t", [{"v": 1}, {"v": 2}]),
    "delete_where": lambda db: db.delete_where("t", "v = 0"),
    "save_blob": lambda db: db.save_blob("b", {"k": 1}, key="k"),
}


@pytest.mark.parametrize("name", sorted(_WRITES))
def test_transaction_that_fails_leaves_the_database_unchanged(table, name):
    # Arrange
    _make(table, "INSERT INTO t (v) VALUES (0)")
    before = _read(table, "SELECT * FROM t")
    # Act
    ended = _finishes(lambda: _run_failing_block(table, _WRITES[name]))
    # Assert
    assert (ended, _read(table, "SELECT * FROM t")) == (True, before)


def test_blob_saved_in_a_failed_transaction_is_not_kept(tmp_path):
    # Arrange
    path = _make(tmp_path / "b.db")
    # Act
    _run_failing_block(path, _WRITES["save_blob"])
    # Assert
    assert _read(path, "SELECT name FROM sqlite_master WHERE name = 'b'") == []


def test_batches_before_a_failing_batch_are_undone(tmp_path):
    # Arrange
    path = _make(tmp_path / "u.db", "CREATE TABLE t (v UNIQUE)")
    rows = [{"v": 1}, {"v": 2}, {"v": 3}, {"v": 1}]
    # Act
    with SQLite3(path) as db:
        _refusal(ValueError, lambda: db.insert_many("t", rows, batch_size=2))
    # Assert
    assert _read(path, "SELECT * FROM t") == []


def test_failed_batch_inside_a_transaction_keeps_the_outer_writes(tmp_path):
    # Arrange
    path = _make(tmp_path / "n.db", "CREATE TABLE t (v UNIQUE)")

    def _outer():
        with SQLite3(path) as db, db.transaction():
            db.execute("INSERT INTO t VALUES (9)")
            _refusal(ValueError, lambda: db.insert_many("t", [{"v": 1}, {"v": 9}]))

    # Act
    ended = _finishes(_outer)
    # Assert
    assert (ended, _read(path, "SELECT * FROM t")) == (True, [(9,)])


def test_executemany_outside_a_transaction_is_committed_at_once(table):
    # Arrange
    with SQLite3(table) as db:
        # Act
        _WRITES["executemany"](db)
        # Assert
        assert _read(table, "SELECT v FROM t") == [(1,), (2,)]


def test_executemany_is_committed_after_a_transaction_ended_on_the_connection(table):
    # Arrange
    with SQLite3(table) as db:
        db.begin()
        db.conn.commit()
        db.execute("INSERT INTO t (v) VALUES (0)")
        # Act
        _WRITES["executemany"](db)
        # Assert
        assert _read(table, "SELECT v FROM t") == [(0,), (1,), (2,)]


def test_autocommit_does_not_end_an_open_transaction(table):
    # Arrange
    def _insert_then_fail(db):
        with db.transaction():
            db.execute("INSERT INTO t (v) VALUES (1)")
            raise RuntimeError("stop")

    # Act
    with SQLite3(table, autocommit=True) as db:
        _refusal(RuntimeError, lambda: _insert_then_fail(db))
    # Assert
    assert _read(table, "SELECT v FROM t") == []


@pytest.mark.parametrize("autocommit", [False, True])
def test_begin_written_by_the_caller_can_be_rolled_back(table, autocommit):
    # Arrange
    with SQLite3(table, autocommit=autocommit) as db:
        db.execute("BEGIN IMMEDIATE")
        _WRITES["executemany"](db)
        # Act
        db.rollback()
    # Assert
    assert _read(table, "SELECT v FROM t") == []


def test_save_array_works_inside_a_transaction(arrays):
    # Arrange
    def _save():
        with SQLite3(arrays) as db, db.transaction():
            db.save_array("a", np.arange(2.0), ids=1, verbose=False)

    # Act
    ended = _finishes(_save)
    # Assert
    assert (ended, _read(arrays, "SELECT COUNT(*) FROM a WHERE data IS NOT NULL")) == (True, [(1,)])


@pytest.mark.parametrize(
    "value, stored",
    [
        (np.int64(3), (3, "integer")),
        (np.int8(-1), (-1, "integer")),
        (np.uint32(7), (7, "integer")),
        (np.float32(0.5), (0.5, "real")),
        (np.float64(0.1), (0.1, "real")),
        (np.bool_(True), (1, "integer")),
        (np.str_("s"), ("s", "text")),
        (np.datetime64("2026-12-25T18:00:00"), ("2026-12-25T18:00:00", "text")),
    ],
)
def test_numpy_scalar_is_stored_as_the_plain_value(table, value, stored):
    # Arrange
    with SQLite3(table) as db:
        # Act
        db.insert_many("t", [{"v": value}])
    # Assert
    assert _read(table, "SELECT v, typeof(v) FROM t") == [stored]


def test_numpy_integer_finds_the_row_through_a_named_parameter(table):
    # Arrange
    _make(table, "INSERT INTO t (id, v) VALUES (3, 'found')")
    # Act
    with SQLite3(table) as db:
        found = db.execute("SELECT v FROM t WHERE id = :id", {"id": np.int64(3)}).fetchall()
    # Assert
    assert found == [("found",)]


@pytest.mark.parametrize("autocommit", [False, True])
def test_save_array_with_where_updates_the_selected_row(arrays, autocommit):
    # Arrange
    with SQLite3(arrays, autocommit=autocommit) as db:
        # Act
        db.save_array("a", np.arange(2.0), where="name = 'x'", verbose=False)
    # Assert
    assert _read(arrays, "SELECT id, data IS NOT NULL FROM a") == [(1, 1), (2, 0), (3, 0)]


def test_save_array_with_several_ids_updates_each_row(arrays):
    # Arrange
    with SQLite3(arrays) as db:
        # Act
        db.save_array("a", np.arange(2.0), ids=[1, np.int64(3)], verbose=False)
    # Assert
    assert _read(arrays, "SELECT id, data IS NOT NULL FROM a") == [(1, 1), (2, 0), (3, 1)]


@pytest.mark.parametrize("selection", [{"ids": 77}, {"ids": [1, 77]}, {"ids": []}, {"where": "name = 'q'"}])
@pytest.mark.parametrize("autocommit", [False, True])
def test_save_array_refuses_a_selection_without_a_row(arrays, selection, autocommit):
    # Arrange
    before = _read(arrays, "SELECT * FROM a")
    # Act
    with SQLite3(arrays, autocommit=autocommit) as db:
        refusal = _refusal(
            ValueError,
            lambda: db.save_array("a", np.arange(2.0), verbose=False, **selection),
        )
    # Assert
    assert (refusal is None, _read(arrays, "SELECT * FROM a")) == (False, before)


@pytest.mark.parametrize(
    "data",
    [
        np.array(["a", None, 3], dtype=object),
        np.ma.masked_array([1.0, 2.0], mask=[False, True]),
        np.zeros(2, dtype=[("t", "f8"), ("n", "i4")]),
    ],
    ids=["object", "masked", "structured"],
)
def test_save_array_refuses_data_that_bytes_cannot_hold(arrays, data):
    # Arrange
    with SQLite3(arrays) as db:
        # Act
        refusal = _refusal(
            ValueError, lambda: db.save_array("a", data, ids=1, verbose=False)
        )
    # Assert
    assert "save_blob" in (refusal or "")


def _blob_round_trip(path, data):
    with SQLite3(str(path)) as db:
        db.save_blob("b", data, key="k")
        return db.load_blob("b", key="k")


def test_object_array_blob_comes_back(tmp_path):
    # Arrange
    data = np.array(["a", None, 3], dtype=object)
    # Act
    loaded = _blob_round_trip(tmp_path / "o.db", data)
    # Assert
    assert loaded.tolist() == ["a", None, 3]


def test_masked_array_blob_keeps_its_mask(tmp_path):
    # Arrange
    data = np.ma.masked_array([1.0, 2.0], mask=[False, True])
    # Act
    loaded = _blob_round_trip(tmp_path / "m.db", data)
    # Assert
    assert loaded.tolist() == [1.0, None]


def test_structured_array_blob_comes_back(tmp_path):
    # Arrange
    data = np.array([(1.5, 2)], dtype=[("t", "f8"), ("n", "i4")])
    # Act
    loaded = _blob_round_trip(tmp_path / "s.db", data)
    # Assert
    assert loaded.tolist() == [(1.5, 2)]


def test_blob_key_is_not_widened_by_an_or_in_where(tmp_path):
    # Arrange
    with SQLite3(str(tmp_path / "w.db")) as db:
        db.save_blob("b", "first", key="a")
        db.save_blob("b", "last", key="z")
        # Act
        loaded = db.load_blob("b", key="z", where="pid = 0 OR pid > 0")
    # Assert
    assert loaded == "last"


def test_integer_array_column_with_a_null_row_is_refused(arrays):
    # Arrange
    with SQLite3(arrays) as db:
        db.save_array("a", np.array([5, 6]), ids=1, verbose=False)

        # Act
        refusal = _refusal(
            ValueError, lambda: db.load_array("a", "data", verbose=False)
        )
    # Assert
    assert "[2, 3]" in (refusal or "")


def test_arrays_come_back_in_the_order_of_the_ids(arrays):
    # Arrange
    with SQLite3(arrays) as db:
        db.save_array("a", np.array([10]), ids=1, verbose=False)
        db.save_array("a", np.array([30]), ids=3, verbose=False)
        # Act
        loaded = db.load_array("a", "data", ids=[3, 1], verbose=False)
    # Assert
    assert loaded.ravel().tolist() == [30, 10]


def test_mistyped_column_is_an_error(arrays):
    # Arrange
    with SQLite3(arrays) as db:
        # Act
        refusal = _refusal(
            sqlite3.OperationalError,
            lambda: db.get_rows("a", columns=["id", "nmae"]),
        )
    # Assert
    assert "nmae" in (refusal or "")
