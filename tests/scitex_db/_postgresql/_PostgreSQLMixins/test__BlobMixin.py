"""PostgreSQL array updates must reach the selected rows."""

import numpy as np
import pytest

pytest.importorskip("psycopg2")

from scitex_db._postgresql._PostgreSQL import PostgreSQL


@pytest.fixture
def arrays(server):
    with PostgreSQL(dbname="postgres", host=server, user="tester") as db:
        db.execute(
            "CREATE TEMP TABLE arrays(id INTEGER PRIMARY KEY, data BYTEA, "
            "data_dtype TEXT, data_shape TEXT)"
        )
        db.execute("INSERT INTO arrays(id) VALUES (1), (2)")
        yield db


def test_update_array_by_predicate(arrays):
    # Arrange
    data = np.array([5])
    # Act
    arrays.save_array("arrays", data, where="id=2")
    rows = arrays.execute("SELECT id FROM arrays WHERE data IS NOT NULL").fetchall()
    # Assert
    assert rows == [(2,)]


@pytest.mark.parametrize("selection", [{"ids": [1, 77]}, {"where": "id=77"}])
def test_unmatched_update_keeps_all_rows(arrays, selection):
    # Arrange
    data = np.array([5])
    refused = False
    # Act
    try:
        values = [data, data] if "ids" in selection else data
        arrays.save_array("arrays", values, **selection)
    except ValueError as error:
        refused = "No row" in str(error)
    rows = arrays.execute("SELECT id FROM arrays WHERE data IS NOT NULL").fetchall()
    # Assert
    assert (refused, rows) == (True, [])


@pytest.mark.parametrize(
    "data",
    [
        np.array(["a", None, 3], dtype=object),
        np.ma.array([1.0, 2.0], mask=[False, True]),
        np.zeros(2, dtype=[("t", "f8"), ("n", "i4")]),
    ],
)
@pytest.mark.parametrize("batch", [True, False])
def test_lossy_array_is_refused_before_connecting(data, batch):
    # Arrange
    db = PostgreSQL()
    refused = False
    # Act
    try:
        if batch:
            db.save_array("arrays", [np.arange(2), data], ids=[1, 2])
        else:
            db.save_array("arrays", data)
    except ValueError:
        refused = True
    # Assert
    assert refused


def test_load_array_applies_where_to_selected_ids(arrays):
    # Arrange
    arrays.save_array("arrays", [np.array([1]), np.array([2])], ids=[1, 2])
    # Act
    result = arrays.load_array("arrays", "data", ids=[1, 2], where="id=2 OR id=3")
    # Assert
    assert result.tolist() == [[2]]


@pytest.mark.parametrize("data", [np.array([1, 2]), [np.array([1, 2])]])
def test_one_id_accepts_one_array(arrays, data):
    # Arrange
    row_id = 2
    # Act
    arrays.save_array("arrays", data, ids=[row_id])
    result = arrays.load_array("arrays", "data", ids=row_id)
    # Assert
    assert result.tolist() == [[1, 2]]


def test_order_by_applies_across_all_array_batches(arrays):
    # Arrange
    arrays.save_array("arrays", [np.array([1]), np.array([2])], ids=[1, 2])
    # Act
    result = arrays.load_array("arrays", "data", order_by="id DESC", batch_size=1)
    # Assert
    assert result.tolist() == [[2], [1]]


def test_binary_to_array_rejects_nonliteral_shape():
    # Arrange
    db = PostgreSQL()
    original = np.array([1, 2])
    # Act
    try:
        db.binary_to_array(original.tobytes(), original.dtype.str, "(1 + 1,)")
    except ValueError:
        refused = True
    else:
        refused = False
    # Assert
    assert refused
