"""Can every row, array and blob of a SQLite file be read back?

The file is opened read-only. All rows are read one at a time, so memory holds
one stored value at once. Pickled blobs are decompressed, never unpickled:
unpickling a file one does not trust would run code from it.
"""

import hashlib
import sqlite3
import zlib
from ast import literal_eval
from contextlib import closing
from pathlib import Path
from typing import Callable, Iterator, List, Optional, Tuple

import numpy as np

_BLOB_COLUMNS = {"key", "data", "compressed", "data_type"}


def quote(name: str) -> str:
    """Quote a table or column name for SQL."""
    return '"' + name.replace('"', '""') + '"'


def _columns(connection, table: str) -> List[str]:
    return [row[1] for row in connection.execute(f"PRAGMA table_info({quote(table)})")]


def _raw(value: bytes, compressed) -> bytes:
    return zlib.decompress(value) if compressed in (1, "1") else value


def _array(value: bytes, dtype: str, shape: str) -> np.ndarray:
    return np.frombuffer(value, dtype=np.dtype(dtype)).reshape(literal_eval(shape))


def _summary(where: str, unit: str, results: Iterator[Optional[str]]) -> List[str]:
    """One line for a place with faults: how many, and the first of them."""
    total, faults, first = 0, 0, ""
    for total, fault in enumerate(results, start=1):
        if fault is not None:
            faults += 1
            first = first or f"value {total}: {fault}"
    return [f"{where}: {faults} of {total} {unit} ({first})"] if faults else []


def _attempt(read: Callable[[], None]) -> Optional[str]:
    try:
        read()
    except Exception as error:  # any failure to decode is the finding itself
        return f"{type(error).__name__}: {error}"
    return None


def row_faults(connection, table: str) -> List[str]:
    """Read all values that are not blobs."""
    declared = connection.execute(f"PRAGMA table_info({quote(table)})").fetchall()
    names = [quote(row[1]) for row in declared if row[2].upper() != "BLOB"] or ["1"]
    for _ in connection.execute(f"SELECT {','.join(names)} FROM {quote(table)}"):
        pass
    return []


def array_faults(connection, table: str) -> List[str]:
    """Decode every array of ``save_array`` and compare it with its hash."""
    columns, faults = _columns(connection, table), []
    for column in columns:
        needed = [f"{column}{suffix}" for suffix in ("_dtype", "_shape", "_is_compressed")]
        if not set(needed) <= set(columns):
            continue
        has_hash = f"{column}_hash" in columns
        names = [column, *needed, *([f"{column}_hash"] if has_hash else [])]

        def check(row) -> None:
            value, dtype, shape, compressed = row[:4]
            array = _array(_raw(value, compressed), dtype, shape)
            stored = row[4] if has_hash else None
            if stored and hashlib.sha256(array.tobytes()).hexdigest()[:16] != stored:
                raise ValueError("the content does not match the hash stored with it")

        rows = connection.execute(
            f"SELECT {','.join(map(quote, names))} FROM {quote(table)} "
            f"WHERE {quote(column)} IS NOT NULL AND {quote(needed[0])} IS NOT NULL"
        )
        faults += _summary(
            f"table {table!r}, column {column!r}",
            "arrays cannot be read",
            (_attempt(lambda: check(row)) for row in rows),
        )
    return faults


def blob_faults(connection, table: str) -> List[str]:
    """Decode every object of ``save_blob``; a pickle is only decompressed."""
    if not _BLOB_COLUMNS <= set(_columns(connection, table)):
        return []

    def check(row) -> None:
        value, compressed, data_type = row
        value = _raw(value, compressed)
        if data_type.startswith("ndarray:"):
            _array(value, *data_type.split(":", 2)[1:])

    rows = connection.execute(
        f"SELECT data, compressed, data_type FROM {quote(table)} WHERE data IS NOT NULL"
    )
    return _summary(
        f"table {table!r}", "blobs cannot be read", (_attempt(lambda: check(row)) for row in rows)
    )


def find_faults(
    db_path: str,
    check: Callable[[sqlite3.Connection, str], List[str]],
    table_name: Optional[str] = None,
) -> List[str]:
    """Run one check on a table, or on all of them; an empty list means good."""
    try:
        uri = Path(db_path).resolve().as_uri() + "?mode=ro"
        with closing(sqlite3.connect(uri, uri=True, timeout=10.0)) as connection:
            query = "SELECT name FROM sqlite_master WHERE type='table'"
            tables = [row[0] for row in connection.execute(query)]
            if table_name is not None:
                if table_name not in tables:
                    return [f"table {table_name!r} does not exist"]
                tables = [table_name]
            faults = []
            for table in tables:
                try:
                    faults += check(connection, table)
                except Exception as error:
                    faults.append(f"table {table!r}: {type(error).__name__}: {error}")
            return faults
    except sqlite3.Error as error:
        return [f"{type(error).__name__}: {error}"]
