"""Tests for scitex_db._postgresql._PostgreSQLMixins._TransactionMixin."""

from __future__ import annotations

import pytest

psycopg2 = pytest.importorskip("psycopg2")

from scitex_db._postgresql._PostgreSQLMixins import _TransactionMixin, _ConnectionMixin


# ----------------------------------------------------------------------------
# transaction() against a real, throw-away PostgreSQL server
# ----------------------------------------------------------------------------


class _ServerDatabase(_TransactionMixin, _ConnectionMixin):
    """Transactions and execute(), on a connection made by the fixture."""

    def __init__(self, connection):
        self.conn = connection
        self.cursor = connection.cursor()


@pytest.fixture
def server_database(server):
    connection = psycopg2.connect(host=server, user="tester", dbname="postgres")
    database = _ServerDatabase(connection)
    database.execute("DROP TABLE IF EXISTS t")
    database.execute("CREATE TABLE t (a INTEGER)")
    yield database
    connection.close()


def _committed(server):
    """Rows another connection can see."""
    connection = psycopg2.connect(host=server, user="tester", dbname="postgres")
    try:
        cursor = connection.cursor()
        cursor.execute("SELECT a FROM t ORDER BY a")
        return [row[0] for row in cursor.fetchall()]
    finally:
        connection.close()


def test_failed_transaction_undoes_its_earlier_statements(server, server_database):
    # Arrange
    database = server_database
    # Act
    try:
        with database.transaction():
            database.execute("INSERT INTO t VALUES (1)")
            raise RuntimeError("stop")
    except RuntimeError:
        pass
    # Assert
    assert _committed(server) == []


def test_failed_transaction_undoes_an_executemany(server, server_database):
    # Arrange
    database = server_database
    # Act
    try:
        with database.transaction():
            database.executemany("INSERT INTO t VALUES (%s)", [(1,), (2,)])
            raise RuntimeError("stop")
    except RuntimeError:
        pass
    # Assert
    assert _committed(server) == []


def test_rows_are_not_visible_to_others_before_the_commit(server, server_database):
    # Arrange
    database = server_database
    # Act
    with database.transaction():
        database.execute("INSERT INTO t VALUES (1)")
        seen = _committed(server)
    # Assert
    assert seen == []


def test_finished_transaction_keeps_its_rows(server, server_database):
    # Arrange
    database = server_database
    # Act
    with database.transaction():
        database.execute("INSERT INTO t VALUES (1)")
        database.execute("INSERT INTO t VALUES (2)")
    # Assert
    assert _committed(server) == [1, 2]


def test_statement_outside_a_transaction_is_kept_at_once(server, server_database):
    # Arrange
    database = server_database
    with database.transaction():
        database.execute("INSERT INTO t VALUES (1)")
    # Act
    database.execute("INSERT INTO t VALUES (2)")
    # Assert
    assert _committed(server) == [1, 2]


def test_transaction_with_a_hidden_error_does_not_claim_success(server_database):
    # Arrange
    database = server_database

    def hide_an_error():
        with database.transaction():
            database.execute("INSERT INTO t VALUES (1)")
            try:
                database.execute("INSERT INTO missing VALUES (1)")
            except psycopg2.Error:
                pass

    # Act
    call = hide_an_error
    # Assert
    with pytest.raises(psycopg2.Error, match="rolled back"):
        call()


def test_second_transaction_inside_the_first_is_refused(server_database):
    # Arrange
    database = server_database
    # Act
    with database.transaction():
        call = database.begin
        # Assert
        with pytest.raises(psycopg2.Error, match="already open"):
            call()
