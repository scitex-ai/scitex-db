#!/usr/bin/env python3
"""Reordering or dropping columns keeps the rest of the table definition."""

import sqlite3

import pytest

from scitex_db import SQLite3
from scitex_db._sqlite3._rebuild_table import split_create_table

SCHEMA = """
CREATE TABLE parent (id INTEGER PRIMARY KEY);
CREATE TABLE "t" (
    z INTEGER PRIMARY KEY AUTOINCREMENT, -- the key, not the name
    email TEXT NOT NULL COLLATE NOCASE UNIQUE,
    amount NUMERIC(10, 2) DEFAULT (1 + 1) CHECK (amount >= 0),
    "a, b" TEXT DEFAULT 'x, )',
    parent_id INTEGER REFERENCES parent (id),
    twice INTEGER GENERATED ALWAYS AS (amount * 2) VIRTUAL,
    spare TEXT,
    extra TEXT,
    CONSTRAINT short_mail CHECK (length(email) < 20)
);
CREATE TABLE child (t_id INTEGER REFERENCES t (z) ON DELETE CASCADE);
CREATE TABLE log (email TEXT);
CREATE INDEX by_amount ON t (amount) WHERE amount > 5;
CREATE TRIGGER t_added AFTER INSERT ON t BEGIN
    INSERT INTO log VALUES (NEW.email);
END;
CREATE VIEW amounts AS SELECT amount FROM t;
INSERT INTO parent VALUES (1);
INSERT INTO t (z, email, amount, parent_id) VALUES (1, 'a@x', 3, 1), (9, 'b@x', 7, 1);
DELETE FROM t WHERE z = 9;
INSERT INTO child VALUES (1);
"""


@pytest.fixture
def db(tmp_path):
    path = tmp_path / "t.db"
    connection = sqlite3.connect(path)
    connection.executescript(SCHEMA)
    connection.close()
    with SQLite3(str(path)) as database:
        database.enable_foreign_keys()
        yield database


def _refused(db, sql):
    try:
        db.conn.execute(sql)
    except sqlite3.IntegrityError:
        return True
    finally:
        db.conn.rollback()
    return False


def _names(db, kind):
    rows = db.conn.execute("SELECT name FROM sqlite_master WHERE type = ?", (kind,))
    return {row[0] for row in rows if not row[0].startswith("sqlite_")}


BAD_ROWS = {
    "unique, without case": "INSERT INTO t (email) VALUES ('A@X')",
    "not null": "INSERT INTO t (email) VALUES (NULL)",
    "column check": "INSERT INTO t (email, amount) VALUES ('c@x', -1)",
    "table check": "INSERT INTO t (email) VALUES ('12345678901234567890')",
    "reference": "INSERT INTO t (email, parent_id) VALUES ('c@x', 99)",
}


@pytest.mark.parametrize("sql", BAD_ROWS.values(), ids=BAD_ROWS.keys())
def test_sorted_table_still_refuses_the_row(db, sql):
    # Arrange
    done = db.sort_columns("t")
    # Act
    refused = _refused(db, sql)
    # Assert
    assert (done, refused) == (True, True)


@pytest.mark.parametrize(
    "row", ["(1, 'x'), (2, 'x')", "(-1, 'y')"], ids=["duplicate", "negative"]
)
def test_sorted_plain_table_keeps_unique_and_check(db, row):
    # Arrange
    db.execute("CREATE TABLE plain (b INT CHECK (b > 0), a TEXT UNIQUE)")
    done = db.sort_columns("plain")
    # Act
    refused = _refused(db, f"INSERT INTO plain (b, a) VALUES {row}")
    # Assert
    assert (done, refused) == (True, True)


def test_sort_columns_sorts_the_columns(db):
    # Arrange
    expected = ["a, b", "amount", "email", "extra", "parent_id", "spare", "z"]
    # Act
    db.sort_columns("t")
    # Assert
    assert [c["name"] for c in db.get_column_info("t")] == expected


@pytest.mark.parametrize(
    ("kind", "names"),
    [
        ("index", {"by_amount"}),
        ("trigger", {"t_added"}),
        ("view", {"amounts"}),
        ("table", {"parent", "t", "child", "log"}),
    ],
)
def test_sort_columns_keeps_indexes_triggers_and_views(db, kind, names):
    # Arrange
    done = db.sort_columns("t")
    # Act
    found = _names(db, kind)
    # Assert
    assert (done, found) == (True, names)


@pytest.mark.parametrize(
    ("sql", "value"),
    [
        ("SELECT email, amount, twice FROM t", ("a@x", 3, 6)),
        ("SELECT COUNT(*) FROM child", (1,)),
        ("SELECT COUNT(*) FROM log", (2,)),
        ("SELECT seq FROM sqlite_sequence WHERE name = 't'", (9,)),
        ("PRAGMA foreign_keys", (1,)),
        ("PRAGMA legacy_alter_table", (0,)),
        ("SELECT amount FROM amounts", (3,)),
    ],
    ids=["row", "child row", "trigger silent", "counter", "fk on", "alter", "view"],
)
def test_sort_columns_leaves_everything_else(db, sql, value):
    # Arrange
    done = db.sort_columns("t")
    # Act
    found = db.conn.execute(sql).fetchone()
    # Assert
    assert (done, found) == (True, value)


@pytest.mark.parametrize(
    "drop",
    [
        lambda db: db.drop_columns("t", ["spare", "extra"]),
        lambda db: db.drop_column("t", "spare", force_recreate=True),
    ],
    ids=["two columns", "recreate"],
)
@pytest.mark.parametrize("sql", BAD_ROWS.values(), ids=BAD_ROWS.keys())
def test_table_without_the_column_still_refuses_the_row(db, drop, sql):
    # Arrange
    done = drop(db)
    # Act
    refused = _refused(db, sql)
    # Assert
    assert (done, refused) == (True, True)


@pytest.mark.parametrize(
    "drop",
    [
        lambda db: db.drop_columns("t", ["spare", "amount"]),
        lambda db: db.drop_column("t", "amount", force_recreate=True),
    ],
    ids=["two columns", "recreate"],
)
def test_column_in_use_is_not_dropped(db, drop):
    # Arrange
    before = db.conn.execute("SELECT sql FROM sqlite_master").fetchall()
    # Act
    done = drop(db)
    # Assert
    assert (done, db.conn.execute("SELECT sql FROM sqlite_master").fetchall()) == (
        False,
        before,
    )


def test_reorder_inside_a_transaction_keeps_the_open_writes(db):
    # Arrange
    db.begin()
    db.execute("INSERT INTO log VALUES ('mine')")
    # Act
    db.sort_columns("t")
    db.commit()
    # Assert
    assert db.conn.execute("SELECT 1 FROM log WHERE email = 'mine'").fetchone() == (1,)


@pytest.mark.parametrize(
    ("sql", "expected"),
    [
        (
            "CREATE TABLE t ([a b] INT, `c``d` TEXT, e) WITHOUT ROWID",
            (["a b", "c`d", "e"], [], "WITHOUT ROWID"),
        ),
        (
            "CREATE TABLE t (a, /* , ( */ b, UNIQUE (a, b), check (a > 0)) STRICT",
            (["a", "b"], ["UNIQUE (a, b)", "check (a > 0)"], "STRICT"),
        ),
        ('CREATE TABLE "x(y" (unique_id INT)', (["unique_id"], [], "")),
    ],
    ids=["quotes", "comments and constraints", "bracket in the name"],
)
def test_split_create_table(sql, expected):
    # Arrange
    statement = sql
    # Act
    columns, constraints, tail = split_create_table(statement)
    # Assert
    assert ([name for name, _ in columns], constraints, tail) == expected


# EOF
