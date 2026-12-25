"""Native connection cleanup during a completed health check.

Python 3.13 diagnoses an unclosed sqlite3 connection during actual collection.
Older interpreters run the same controls but do not establish that diagnostic.
What the check finds is tested in ``test__loadability.py``.
"""

import json
import sqlite3
import subprocess
import sys
from contextlib import closing

import pytest

from scitex_db import check_health


@pytest.fixture(params=["healthy", "malformed"])
def health_resource_case(request, tmp_path):
    database = tmp_path / "health.db"
    if request.param == "healthy":
        with closing(sqlite3.connect(database)) as connection:
            connection.execute("CREATE TABLE samples(id INTEGER PRIMARY KEY)")
            connection.execute("INSERT INTO samples VALUES(7)")
            connection.commit()
    else:
        database.write_bytes(b"This is not a SQLite database.\n")
    yield database, tmp_path / "health-resource.json"


def _run_health_resource_probe(database, report_path):
    program = r'''
from pathlib import Path
import gc, json, sys, warnings
import scitex_db._check_health as health_module
path=Path(sys.argv[1]);before=path.read_bytes()
with warnings.catch_warnings(record=True) as seen:
    warnings.simplefilter("always", ResourceWarning)
    result=health_module.check_health(str(path), verbose=False)
    outcome="completed" if "status" in result else "incomplete"
    gc.collect()
    gc.collect()
observed={
    "outcome":outcome,
    "warnings":[{"category":w.category.__name__,"message":str(w.message)} for w in seen],
    "unclosed_databases":[str(w.message) for w in seen if issubclass(w.category,ResourceWarning) and "unclosed database" in str(w.message)],
    "database_bytes_unchanged":path.read_bytes()==before,
    "python":sys.version,
    "health_module":health_module.__file__,
}
Path(sys.argv[2]).write_text(json.dumps(observed,indent=2)+"\n")
print(json.dumps(observed))
'''
    return subprocess.run(
        [sys.executable, "-I", "-c", program, str(database), str(report_path)],
        cwd=database.parent,
        capture_output=True,
        text=True,
        timeout=60,
    )


def test_health_scan_closes_native_connection(health_resource_case):
    # Arrange
    database, report_path = health_resource_case
    # Act
    result = _run_health_resource_probe(database, report_path)
    report = json.loads(result.stdout)
    # Assert
    assert (
        result.returncode == 0
        and report["unclosed_databases"] == []
        and report["database_bytes_unchanged"]
        and report["outcome"] == "completed"
    )


# ----------------------------------------------------------------------------
# fix_issues: repair of a damaged index, on real files
# ----------------------------------------------------------------------------


def _with_stale_index(path):
    """A database whose index lacks a row that the table holds."""
    entry = "SELECT type, name, tbl_name, rootpage, sql FROM sqlite_master WHERE name = 'i'"
    with closing(sqlite3.connect(path, isolation_level=None)) as conn:
        conn.execute("CREATE TABLE t (a INTEGER)")
        conn.execute("CREATE INDEX i ON t (a)")
        conn.execute("INSERT INTO t VALUES (1)")
        saved = conn.execute(entry).fetchone()
        conn.execute("PRAGMA writable_schema = ON")
        conn.execute("DELETE FROM sqlite_master WHERE name = 'i'")
    with closing(sqlite3.connect(path, isolation_level=None)) as conn:
        conn.execute("INSERT INTO t VALUES (2)")
        conn.execute("PRAGMA writable_schema = ON")
        conn.execute("INSERT INTO sqlite_master VALUES (?, ?, ?, ?, ?)", saved)
    return str(path)


def _integrity(path):
    with closing(sqlite3.connect(path)) as conn:
        return conn.execute("PRAGMA integrity_check").fetchone()[0]


def test_damaged_index_is_reported_without_a_repair(tmp_path):
    # Arrange
    path = _with_stale_index(tmp_path / "x.db")
    # Act
    result = check_health(path, verbose=False)
    # Assert
    assert (result["integrity"], _integrity(path) == "ok") == ("CORRUPTED", False)


def test_fix_issues_rebuilds_a_damaged_index(tmp_path):
    # Arrange
    path = _with_stale_index(tmp_path / "x.db")
    # Act
    check_health(path, verbose=False, fix_issues=True)
    # Assert
    assert _integrity(path) == "ok"


def test_repaired_database_is_reported_as_sound(tmp_path):
    # Arrange
    path = _with_stale_index(tmp_path / "x.db")
    # Act
    result = check_health(path, verbose=False, fix_issues=True)
    # Assert
    assert (result["integrity"], result["issues"]) == ("OK", [])


def test_fix_issues_leaves_a_file_with_damaged_data_as_it_is(tmp_path):
    # Arrange
    path = tmp_path / "x.db"
    with closing(sqlite3.connect(path)) as conn, conn:
        conn.execute("CREATE TABLE t (a TEXT)")
        conn.executemany("INSERT INTO t VALUES (?)", [("x" * 500,)] * 200)
    damaged = bytearray(path.read_bytes())
    damaged[4096 * 5 : 4096 * 6] = b"\xff" * 4096
    path.write_bytes(damaged)
    # Act
    check_health(str(path), verbose=False, fix_issues=True)
    # Assert
    assert path.read_bytes() == bytes(damaged)
