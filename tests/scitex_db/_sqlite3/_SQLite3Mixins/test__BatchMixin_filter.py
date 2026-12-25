"""Native conditional batches can legitimately select no input rows."""

from contextlib import closing
import sqlite3

import pytest

from scitex_db import SQLite3


_ROWS = [{"id": 2, "score": 1, "label": "low"}, {"id": 3, "score": 20, "label": "high"}]


def _seed(path):
    with closing(sqlite3.connect(path)) as conn:
        conn.executescript(
            "CREATE TABLE records(id INTEGER PRIMARY KEY,score INTEGER,label TEXT);"
            "CREATE INDEX preserve_score ON records(score);"
            "INSERT INTO records VALUES(1,50,'seed');"
        )


def _schema(db):
    return db.conn.execute("SELECT name,sql FROM sqlite_master ORDER BY name").fetchall()


def _call(db, method, predicate):
    try:
        result = getattr(db, method)("records", [dict(row) for row in _ROWS], where=predicate)
    except Exception as error:
        return type(error).__name__, None
    return None, result


@pytest.fixture(params=["ro", "rwc"])
def batch_db(tmp_path, request):
    path = tmp_path / "batch.db"
    _seed(path)
    with SQLite3(str(path), mode=request.param) as db:
        yield db


@pytest.mark.parametrize("method", ["insert_many", "replace_many"])
@pytest.mark.parametrize("predicate", ["score > 1000", "id < 0", "label = 'not present'"])
def test_batch_with_no_matching_input_returns_without_data_writes(batch_db, method, predicate):
    # Arrange
    schema = _schema(batch_db)
    statements = []
    batch_db.conn.set_trace_callback(statements.append)
    # Act
    try:
        outcome = _call(batch_db, method, predicate)
    finally:
        batch_db.conn.set_trace_callback(None)
    writes = [sql for sql in statements if sql.lstrip().upper().startswith(("INSERT", "REPLACE", "UPDATE", "DELETE", "DROP", "CREATE"))]
    rows = batch_db.conn.execute("SELECT * FROM records").fetchall()
    # Assert
    assert (outcome, rows, _schema(batch_db), writes) == ((None, None), [(1, 50, "seed")], schema, [])


@pytest.mark.parametrize("method", ["insert_many", "replace_many"])
def test_matching_input_still_writes_only_selected_rows(tmp_path, method):
    # Arrange
    path = tmp_path / "positive.db"
    _seed(path)
    # Act
    with SQLite3(str(path)) as db:
        schema = _schema(db)
        outcome = _call(db, method, "score > 10")
        rows = db.conn.execute("SELECT * FROM records ORDER BY id").fetchall()
        observed_schema = _schema(db)
    # Assert
    assert (outcome, rows, observed_schema) == ((None, None), [(1, 50, "seed"), (3, 20, "high")], schema)


@pytest.mark.parametrize("method", ["insert_many", "replace_many"])
def test_matching_input_keeps_native_readonly_refusal(tmp_path, method):
    # Arrange
    path = tmp_path / "readonly.db"
    _seed(path)
    # Act
    with SQLite3(str(path), mode="ro") as db:
        schema = _schema(db)
        outcome = _call(db, method, "score > 10")
        rows = db.conn.execute("SELECT * FROM records").fetchall()
        observed_schema = _schema(db)
    # Assert
    assert (outcome, rows, observed_schema) == (("ValueError", None), [(1, 50, "seed")], schema)


@pytest.mark.parametrize("method", ["insert_many", "replace_many"])
@pytest.mark.parametrize("predicate", ["scroe > 10", "score >"])
def test_predicate_that_cannot_be_evaluated_raises_and_writes_nothing(tmp_path, method, predicate):
    # Arrange
    path = tmp_path / "typo.db"
    _seed(path)
    # Act
    with SQLite3(str(path)) as db:
        outcome = _call(db, method, predicate)
        rows = db.conn.execute("SELECT * FROM records").fetchall()
    # Assert
    assert (outcome, rows) == (("ValueError", None), [(1, 50, "seed")])


def _seed_plain(path, script):
    with closing(sqlite3.connect(path)) as conn:
        conn.executescript(script)


def test_update_many_without_where_is_refused_and_changes_no_row(tmp_path):
    # Arrange
    path = tmp_path / "update.db"
    _seed_plain(path, "CREATE TABLE t(id INTEGER PRIMARY KEY, v INTEGER); INSERT INTO t VALUES(1,1),(2,2),(3,3);")
    # Act
    with SQLite3(str(path)) as db:
        with pytest.raises(ValueError, match="requires a `where`"):
            db.update_many("t", [{"id": 1, "v": 10}, {"id": 2, "v": 20}], columns=["v"])
        rows = db.conn.execute("SELECT * FROM t ORDER BY id").fetchall()
    # Assert
    assert rows == [(1, 1), (2, 2), (3, 3)]


def test_update_many_with_where_updates_only_the_matching_rows(tmp_path):
    # Arrange
    path = tmp_path / "update_where.db"
    _seed_plain(path, "CREATE TABLE t(id INTEGER PRIMARY KEY, v INTEGER); INSERT INTO t VALUES(1,1),(2,2),(3,3);")
    # Act
    with SQLite3(str(path)) as db:
        db.update_many("t", [{"id": 1, "v": 10}, {"id": 2, "v": 20}], columns=["v"], where="id = ?")
        rows = db.conn.execute("SELECT * FROM t ORDER BY id").fetchall()
    # Assert
    assert rows == [(1, 10), (2, 20), (3, 3)]


@pytest.mark.parametrize("method", ["insert_many", "replace_many"])
@pytest.mark.parametrize("rows", [[{"a": 1}, {"a": 2, "b": 99}], [{"a": 1, "b": 5}, {"a": 2}]])
def test_rows_with_different_keys_are_refused_and_nothing_is_written(tmp_path, method, rows):
    # Arrange
    path = tmp_path / "keys.db"
    _seed_plain(path, "CREATE TABLE t(a INTEGER, b INTEGER DEFAULT 7);")
    # Act
    with SQLite3(str(path)) as db:
        with pytest.raises(ValueError, match="same keys"):
            getattr(db, method)("t", rows)
        stored = db.conn.execute("SELECT * FROM t").fetchall()
    # Assert
    assert stored == []


@pytest.mark.parametrize("method", ["insert_many", "replace_many"])
def test_rows_with_the_same_keys_in_another_order_are_written(tmp_path, method):
    # Arrange
    path = tmp_path / "order.db"
    _seed_plain(path, "CREATE TABLE t(a INTEGER, b INTEGER);")
    # Act
    with SQLite3(str(path)) as db:
        getattr(db, method)("t", [{"a": 1, "b": 2}, {"b": 4, "a": 3}])
        stored = db.conn.execute("SELECT * FROM t ORDER BY a").fetchall()
    # Assert
    assert stored == [(1, 2), (3, 4)]
