#!/usr/bin/env python3
# -*- coding: utf-8 -*-
# Time-stamp: "2024-11-29 04:36:14 (ywatanabe)"
# File: ./scitex_repo/src/scitex/db/_SQLite3Mixins/_BatchMixin.py

THIS_FILE = "/home/ywatanabe/proj/scitex_repo/src/scitex/db/_SQLite3Mixins/_BatchMixin.py"

"""
Functionality:
    * Provides batch database operations for SQLite3
    * Wraps batch inserts, updates and replacements in transaction()
    * Supports foreign key inheritance and where clause filtering

Input:
    * Table name, row data as dictionaries, and operation parameters
    * Support for batch size control and conditional operations

Output:
    * None; transaction entry can commit already pending connection work

Prerequisites:
    * SQLite3 database connection
    * Table schema must exist
    * Foreign key constraints must be enabled if using inherit_foreign
"""

from numbers import Integral
from typing import Any as _Any
from typing import Dict, List, Optional
from ..._BaseMixins._BaseBatchMixin import _BaseBatchMixin
import re
import sqlite3

import scitex_logging as slogging

log = slogging.getLogger(__name__)


def _keys_bound_in(where: str) -> List[str]:
    """Return the column names compared with a ``?`` placeholder, in order."""
    return re.findall(
        r'"?(\w+)"?\s*(?:==|=|<>|!=|<=|>=|<|>|\bIS\b|\bLIKE\b)\s*\?',
        where,
        flags=re.IGNORECASE,
    )


def _validate_batch_size(batch_size):
    if not isinstance(batch_size, Integral) or isinstance(batch_size, bool):
        raise ValueError("batch_size must be a positive integer")
    if batch_size <= 0:
        raise ValueError("Batch size must be positive")


class _BatchMixin:
    """Batch operations functionality"""

    def _run_many(
        self,
        sql_command,
        table_name: str,
        rows: List[Dict[str, _Any]],
        batch_size: int = 1000,
        inherit_foreign: bool = True,
        where: Optional[str] = None,
        columns: Optional[List[str]] = None,
    ) -> None:
        try:
            if batch_size <= 0:
                raise ValueError("Batch size must be positive")

            table_name = f'"{table_name.replace("`", "``")}"'

            # Validate table exists and get schema
            schema = self.get_table_schema(table_name)
            table_columns = set(schema["name"])

            # Replace the problematic code block with:
            if columns:
                valid_columns = [
                    col
                    for col in columns
                    if col in table_columns and col.isidentifier()
                ]
            else:
                if isinstance(rows, list) and not rows and table_columns:
                    return
                valid_columns = [
                    col
                    for col in rows[0].keys()
                    if col in table_columns and col.isidentifier()
                ]

            if not valid_columns:
                raise ValueError("No valid columns found")

            if not table_name or not isinstance(table_name, str):
                raise ValueError("Invalid table name")
            if not isinstance(rows, list):
                raise ValueError("Rows must be a list of dictionaries")
            if rows and not all(isinstance(row, dict) for row in rows):
                raise ValueError("All rows must be dictionaries")

            # Validate table exists
            self.execute(f"SELECT 1 FROM {table_name} LIMIT 1")

            assert sql_command.upper() in [
                "INSERT",
                "REPLACE",
                "INSERT OR REPLACE",
                "UPDATE",
            ]

            if not rows:
                return

            # One statement writes every row, so all rows need the keys of
            # the first: a missing key would be stored as NULL and an extra
            # key would be dropped without notice.
            expected_keys = set(rows[0].keys())
            for index, row in enumerate(rows):
                if set(row.keys()) != expected_keys:
                    raise ValueError(
                        "All rows must have the same keys as the first row: "
                        f"row {index} has {sorted(map(str, row.keys()))}, "
                        f"the first row has {sorted(map(str, expected_keys))}"
                    )

            if sql_command.upper() == "UPDATE":
                valid_columns = columns if columns else [col for col in rows[0].keys()]
                set_clause = ",".join([f"{col}=?" for col in valid_columns])
                if not where or not str(where).strip():
                    # Without a predicate each input row would be written
                    # to every row of the table, and the last one would win.
                    raise ValueError(
                        "update_many requires a `where` predicate that selects "
                        "the rows to change, for example where='id = ?'; "
                        "without it every row of the table would be overwritten"
                    )
                where_keys = _keys_bound_in(where)
                unknown = [key for key in where_keys if key not in rows[0]]
                if unknown or len(where_keys) != where.count("?"):
                    raise ValueError(
                        "Each placeholder in `where` must compare a key of the "
                        f"rows, for example 'id = ?': {where!r} with row keys "
                        f"{sorted(map(str, expected_keys))}"
                    )
                if not where_keys and len(rows) > 1:
                    # The same rows would match for every input row, and the
                    # last input row would win.
                    raise ValueError(
                        "update_many with several rows requires a `where` that "
                        "depends on the row, for example where='id = ?'; "
                        f"{where!r} selects the same rows for each of them"
                    )
                query = f"UPDATE {table_name} SET {set_clause} WHERE {where}"
                params = [
                    tuple(row[col] for col in [*valid_columns, *where_keys])
                    for row in rows
                ]
                self.executemany(query, params)
                return

            if where:
                filtered_rows = []
                for row in rows:
                    # A predicate that cannot be evaluated raises: skipping
                    # the row would lose data with only a log line.
                    test_query = f"SELECT 1 FROM (SELECT {','.join('? as ' + k for k in row.keys())}) WHERE {where}"
                    values = tuple(row.values())
                    if self.execute(test_query, values).fetchone():
                        filtered_rows.append(row)
                rows = filtered_rows
                if not rows:
                    return
            schema = self.get_table_schema(table_name)
            table_columns = set(schema["name"])
            valid_columns = [col for col in rows[0].keys()]

            if inherit_foreign:
                fk_query = f"PRAGMA foreign_key_list({table_name})"
                foreign_keys = self.execute(fk_query).fetchall()

                for row in rows:
                    for fk in foreign_keys:
                        ref_table, from_col, to_col = fk[2], fk[3], fk[4]
                        if from_col not in row or row[from_col] is None:
                            if to_col in row:
                                query = f"SELECT {from_col} FROM {ref_table} WHERE {to_col} = ?"
                                result = self.execute(query, (row[to_col],)).fetchone()
                                if result:
                                    row[from_col] = result[0]

            columns = valid_columns
            placeholders = ",".join(["?" for _ in columns])
            query = f"{sql_command} INTO {table_name} ({','.join(columns)}) VALUES ({placeholders})"

            for idx in range(0, len(rows), batch_size):
                batch = rows[idx : idx + batch_size]
                values = [[row.get(col) for col in valid_columns] for row in batch]
                self.executemany(query, values)

        except sqlite3.Error as e:
            # Every caller runs inside ``transaction()``, which undoes the batch.
            raise ValueError(f"Batch operation failed: {e}") from e

    def update_many(
        self,
        table_name: str,
        rows: List[Dict[str, _Any]],
        batch_size: int = 1000,
        where: Optional[str] = None,
        columns: Optional[List[str]] = None,
    ) -> None:
        _validate_batch_size(batch_size)
        with self.transaction():
            self._run_many(
                sql_command="UPDATE",
                table_name=table_name,
                rows=rows,
                batch_size=batch_size,
                inherit_foreign=False,
                where=where,
                columns=columns,
            )

    def insert_many(
        self,
        table_name: str,
        rows: List[Dict[str, _Any]],
        batch_size: int = 1000,
        inherit_foreign: bool = True,
        where: Optional[str] = None,
    ) -> None:
        """Filter supplied rows with ``where`` before writing selected rows.

        The predicate uses each input dictionary, not existing table rows.
        A predicate that cannot be evaluated for a row raises ``ValueError``
        and writes nothing. Transaction entry may commit already pending
        connection work, even if no input rows are selected.
        """
        _validate_batch_size(batch_size)
        with self.transaction():
            self._run_many(
                sql_command="INSERT",
                table_name=table_name,
                rows=rows,
                batch_size=batch_size,
                inherit_foreign=inherit_foreign,
                where=where,
            )

    def replace_many(
        self,
        table_name: str,
        rows: List[Dict[str, _Any]],
        batch_size: int = 1000,
        inherit_foreign: bool = True,
        where: Optional[str] = None,
    ) -> None:
        """Filter supplied rows with ``where`` before writing selected rows.

        The predicate uses each input dictionary, not existing table rows.
        A predicate that cannot be evaluated for a row raises ``ValueError``
        and writes nothing. Transaction entry may commit already pending
        connection work, even if no input rows are selected.
        """
        _validate_batch_size(batch_size)
        with self.transaction():
            self._run_many(
                sql_command="REPLACE",
                table_name=table_name,
                rows=rows,
                batch_size=batch_size,
                inherit_foreign=inherit_foreign,
                where=where,
            )

    def delete_where(
        self, table_name: str, where: str, limit: Optional[int] = None
    ) -> None:
        with self.transaction():
            if not where or not isinstance(where, str):
                raise ValueError("Invalid where clause")
            params = []
            query = f"DELETE FROM {table_name} WHERE {where}"
            if limit is not None:
                if not isinstance(limit, int) or limit <= 0:
                    raise ValueError("Limit must be a positive integer")
                query += f" LIMIT {limit}"
            self.execute(query, params)

    def update_where(
        self,
        table_name: str,
        updates: Dict[str, _Any],
        where: str,
        limit: Optional[int] = None,
    ) -> None:
        with self.transaction():
            if not updates:
                raise ValueError("Updates dictionary cannot be empty")
            set_clause = ", ".join([f"{col} = ?" for col in updates.keys()])
            query = f"UPDATE {table_name} SET {set_clause} WHERE {where}"
            if limit is not None:
                query += f" LIMIT {limit}"
            self.execute(query, tuple(updates.values()))


# EOF
