"""Owned native files verify temporary-copy identity and cleanup isolation."""

import sqlite3
import tempfile
from contextlib import closing
from pathlib import Path

import pytest

from scitex_db import SQLite3
from scitex_db._sqlite3._SQLite3Mixins._ConnectionMixin import _ConnectionMixin


def _seed(path, value):
    with closing(sqlite3.connect(path)) as conn:
        conn.execute("CREATE TABLE signal(sample INTEGER)")
        conn.execute("INSERT INTO signal VALUES (?)", (value,))
        conn.commit()


def _rows(path):
    with closing(sqlite3.connect(Path(path).as_uri() + "?mode=ro", uri=True)) as conn:
        return conn.execute("SELECT sample FROM signal").fetchall()


@pytest.fixture
def copy_directory(tmp_path_factory):
    # The cleanup assertions compare the copy directory's full listing before
    # and after. The shared system temp dir (on CI, RUNNER_TEMP) is written by
    # concurrent xdist workers and other jobs, so that comparison raced. Use
    # the stdlib's documented `tempfile.tempdir` setting to give this test a
    # directory it owns; the real mkstemp still allocates the copies there.
    owned = tmp_path_factory.mktemp("copies")
    previous = tempfile.tempdir
    tempfile.tempdir = str(owned)
    try:
        assert Path(tempfile.gettempdir()) == owned
        yield owned
    finally:
        tempfile.tempdir = previous


@pytest.fixture(params=["missing", "directory"])
def invalid_source(tmp_path, request):
    source = tmp_path / "source.db"
    if request.param == "directory":
        source.mkdir()
    return source


def _copy_error(owner, source):
    try:
        owner._create_temp_copy(str(source))
    except OSError as error:
        return error
    return None


def _readonly_error(db):
    try:
        db.conn.execute("INSERT INTO signal VALUES (84)")
    except sqlite3.OperationalError as error:
        return error
    return None


def _owner():
    owner = _ConnectionMixin.__new__(_ConnectionMixin)
    owner.temp_path = None
    return owner


@pytest.mark.parametrize("filename", ["signal.db", "recording?.db", "日本語 signal.db"])
def test_same_basename_copies_preserve_each_owners_rows_and_cleanup(
    tmp_path, copy_directory, filename
):
    # Arrange
    left, right = tmp_path / "left", tmp_path / "right"
    left.mkdir()
    right.mkdir()
    first, second = (
        left / (tmp_path.name + filename),
        right / (tmp_path.name + filename),
    )
    _seed(first, 42)
    _seed(second, 84)
    original = first.read_bytes(), second.read_bytes()
    owner1, owner2 = _owner(), _owner()
    entries = set(copy_directory.iterdir())
    # Act
    try:
        copy1 = Path(owner1._create_temp_copy(str(first)))
        copy2 = Path(owner2._create_temp_copy(str(second)))
        observed = copy1 != copy2, _rows(copy1), _rows(copy2)
        owner1.close()
        other_survives = copy2.exists()
    finally:
        owner1.close()
        owner2.close()
    # Assert
    assert (
        observed,
        other_survives,
        first.read_bytes(),
        second.read_bytes(),
        set(copy_directory.iterdir()),
    ) == ((True, [(42,)], [(84,)]), True, *original, entries)


def test_temporary_copy_does_not_overwrite_or_remove_legacy_named_file(
    tmp_path, copy_directory
):
    # Arrange
    source = tmp_path / (tmp_path.name + "signal.db")
    _seed(source, 42)
    witness = copy_directory / ("temp_" + source.name)
    with witness.open("xb") as file:
        file.write(b"owned unrelated witness")
    owner = _owner()
    # Act
    try:
        try:
            owner._create_temp_copy(str(source))
        finally:
            owner.close()
        preserved = witness.read_bytes() if witness.exists() else None
    finally:
        witness.unlink(missing_ok=True)
    # Assert
    assert preserved == b"owned unrelated witness"


def test_copy_source_failure_leaves_no_allocated_file_or_owned_path(
    invalid_source, copy_directory
):
    # Arrange
    owner = _owner()
    entries = set(copy_directory.iterdir())
    # Act
    error = _copy_error(owner, invalid_source)
    observed = (
        isinstance(error, OSError),
        set(copy_directory.iterdir()),
        owner.temp_path,
    )
    owner.close()
    # Assert
    assert observed == (True, entries, None)


@pytest.mark.parametrize("mode", ["rw", "rwc"])
def test_writable_temporary_copy_preserves_original_and_cleans_its_file(
    tmp_path, copy_directory, mode
):
    # Arrange
    source = tmp_path / (tmp_path.name + "original.db")
    _seed(source, 42)
    original = source.read_bytes()
    entries = set(copy_directory.iterdir())
    # Act
    with SQLite3(str(source), use_temp=True, mode=mode) as db:
        temporary = Path(db.temp_path)
        initial = db.execute("SELECT sample FROM signal").fetchall()
        db.execute("INSERT INTO signal VALUES (84)")
        during = db.conn.execute("SELECT sample FROM signal ORDER BY sample").fetchall()
    # Assert
    assert (
        temporary.exists(),
        source.read_bytes(),
        _rows(source),
        initial,
        during,
        set(copy_directory.iterdir()),
    ) == (False, original, [(42,)], [(42,)], [(42,), (84,)], entries)


def test_readonly_temporary_copy_refuses_writes_preserves_original_and_cleans_its_file(
    tmp_path, copy_directory
):
    # Arrange
    source = tmp_path / (tmp_path.name + "original.db")
    _seed(source, 42)
    original = source.read_bytes()
    entries = set(copy_directory.iterdir())
    # Act
    with SQLite3(str(source), use_temp=True, mode="ro") as db:
        temporary = Path(db.temp_path)
        error = _readonly_error(db)
        during = db.execute("SELECT sample FROM signal").fetchall()
    # Assert
    assert (
        isinstance(error, sqlite3.OperationalError),
        temporary.exists(),
        source.read_bytes(),
        _rows(source),
        during,
        set(copy_directory.iterdir()),
    ) == (True, False, original, [(42,)], [(42,)], entries)


@pytest.fixture
def open_writer(tmp_path):
    """A WAL database whose newest committed row is not in the main file yet."""
    source = tmp_path / "live.db"
    with closing(sqlite3.connect(source)) as conn:
        conn.execute("PRAGMA journal_mode = WAL")
        conn.execute("CREATE TABLE signal(sample INTEGER)")
        conn.execute("INSERT INTO signal VALUES (42)")
        conn.commit()
        yield source, conn


def test_copy_holds_the_rows_committed_by_an_open_connection(open_writer):
    # Arrange
    source, _ = open_writer
    # Act
    with SQLite3(str(source), use_temp=True) as db:
        rows = db.execute("SELECT sample FROM signal").fetchall()
    # Assert
    assert rows == [(42,)]


def test_copy_leaves_out_rows_that_are_not_committed(open_writer):
    # Arrange
    source, writer = open_writer
    writer.execute("INSERT INTO signal VALUES (84)")
    # Act
    with SQLite3(str(source), use_temp=True) as db:
        rows = db.execute("SELECT sample FROM signal").fetchall()
    # Assert
    assert rows == [(42,)]


def test_copy_of_a_closed_wal_database_adds_no_file_beside_it(tmp_path):
    # Arrange
    folder = tmp_path / "source"
    folder.mkdir()
    source = folder / "closed.db"
    with SQLite3(str(source)) as db:
        db.execute("CREATE TABLE signal(sample INTEGER)")
    # Act
    with SQLite3(str(source), use_temp=True) as db:
        db.execute("SELECT * FROM signal")
    # Assert
    assert [p.name for p in folder.iterdir()] == ["closed.db"]


def test_copy_of_a_database_locked_by_a_writer_is_refused(tmp_path):
    # Arrange
    source = tmp_path / "locked.db"
    _seed(source, 42)
    with closing(sqlite3.connect(source)) as writer:
        writer.execute("BEGIN EXCLUSIVE")
        # Act
        call = lambda: SQLite3(str(source), use_temp=True, timeout=0.1)
        # Assert
        with pytest.raises(sqlite3.OperationalError, match="locked"):
            call()
