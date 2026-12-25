#!/usr/bin/env python3
# -*- coding: utf-8 -*-
# Timestamp: "2025-02-27 22:14:16 (ywatanabe)"
# File: /home/ywatanabe/proj/scitex_dev/src/scitex/db/_PostgreSQLMixins/_BatchMixin.py

THIS_FILE = (
    "/home/ywatanabe/proj/scitex_repo/src/scitex/db/_PostgreSQLMixins/_BatchMixin.py"
)

from typing import List, Any, Optional, Dict, Union
import numpy as np
import pandas as pd
from ..._BaseMixins._BaseBatchMixin import _BaseBatchMixin


def _plain_number(value):
    if isinstance(value, np.generic) and value.dtype.kind in "biuf":
        return value.item()
    return value


def _require_same_keys(records: List[Dict[str, Any]], columns: List[str]) -> None:
    """Raise when the keys of a record differ from the columns of the statement."""
    expected = set(columns)
    for index, record in enumerate(records):
        if set(record.keys()) != expected:
            raise ValueError(
                "All records must have the same keys as the first record: "
                f"record {index} has {sorted(map(str, record.keys()))}, "
                f"the statement has {sorted(map(str, expected))}"
            )


class _BatchMixin(_BaseBatchMixin):
    def insert_many(
        self,
        table: str,
        records: List[Dict[str, Any]],
        batch_size: Optional[int] = None,
    ) -> None:
        if not records:
            return

        # The statement is built from the first record, so every record is
        # checked against it before the first batch is sent.
        columns = list(records[0].keys())
        _require_same_keys(records, columns)
        query = self._prepare_insert_query(table, records[0])
        if batch_size and batch_size > 0:
            for i in range(0, len(records), batch_size):
                batch = records[i : i + batch_size]
                parameters = self._prepare_batch_parameters(batch, columns)
                self.executemany(query, parameters)
        else:
            parameters = self._prepare_batch_parameters(records, columns)
            self.executemany(query, parameters)

    def _prepare_insert_query(self, table: str, record: Dict[str, Any]) -> str:
        columns = list(record.keys())
        placeholders = ["%s"] * len(columns)
        columns_str = ", ".join(columns)
        placeholders_str = ", ".join(placeholders)
        return f"INSERT INTO {table} ({columns_str}) VALUES ({placeholders_str})"

    def _prepare_batch_parameters(
        self, records: List[Dict[str, Any]], columns: Optional[List[str]] = None
    ) -> List[tuple]:
        if not records:
            return []

        if columns is None:
            columns = list(records[0].keys())
        _require_same_keys(records, columns)
        return [tuple(_plain_number(record[col]) for col in columns) for record in records]

    def dataframe_to_sql(
        self, df: pd.DataFrame, table: str, if_exists: str = "fail"
    ) -> None:
        """Write a DataFrame to a table.

        ``if_exists="fail"`` (default) creates the table and raises ValueError
        when it is already there; ``"replace"`` drops and creates it;
        ``"append"`` adds the rows to an existing table.
        """
        if if_exists not in ["fail", "replace", "append"]:
            raise ValueError("if_exists must be one of 'fail', 'replace', or 'append'")

        if if_exists == "fail":
            # to_regclass reads the name as the statements below do.
            self.execute("SELECT to_regclass(%s) IS NOT NULL", (table,))
            if self.cursor.fetchone()[0]:
                raise ValueError(
                    f"Table {table} already exists; use if_exists='append' or 'replace'"
                )
        elif if_exists == "replace":
            self.execute(f"DROP TABLE IF EXISTS {table}")

        if if_exists != "append":
            # Create table based on DataFrame schema
            columns = []
            for col, dtype in df.dtypes.items():
                pg_type = self._map_dtype_to_postgres(dtype)
                columns.append(f"{col} {pg_type}")
            columns_str = ", ".join(columns)
            self.execute(f"CREATE TABLE {table} ({columns_str})")

        records = df.to_dict("records")
        self.insert_many(table, records)

    def _map_dtype_to_postgres(self, dtype) -> str:
        """Column type that holds every value of the dtype without rounding."""
        dtype_str = str(dtype)
        name = dtype_str.lower()  # "Int64" and "Float64" allow missing values
        if name in ("int8", "int16", "int32", "uint8", "uint16"):
            return "INTEGER"
        elif name in ("int64", "uint32"):
            return "BIGINT"
        elif name == "uint64":
            return "NUMERIC(20)"
        elif name in ("float16", "float32"):
            return "REAL"
        elif name == "float64":
            return "DOUBLE PRECISION"
        elif isinstance(dtype, pd.DatetimeTZDtype):
            return "TIMESTAMPTZ"
        elif "datetime" in dtype_str:
            return "TIMESTAMP"
        elif "bool" in dtype_str:
            return "BOOLEAN"
        else:
            return "TEXT"


# EOF
