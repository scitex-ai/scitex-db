#!/usr/bin/env python3
# -*- coding: utf-8 -*-
# Time-stamp: "2024-11-25 01:36:18 (ywatanabe)"
# File: ./scitex_repo/src/scitex/db/_SQLite3Mixins/_ImportExportMixin.py

THIS_FILE = "/home/ywatanabe/proj/scitex_repo/src/scitex/db/_SQLite3Mixins/_ImportExportMixin.py"

from numbers import Integral
from typing import List

import pandas as pd
import scitex_logging as slogging

log = slogging.getLogger(__name__)

# Marks for a missing number, as pandas reads them. In a text column they are text.
_MISSING_NUMBER = frozenset(
    ["#N/A", "#N/A N/A", "#NA", "-1.#IND", "-1.#QNAN", "-NaN", "-nan", "1.#IND"]
    + ["1.#QNAN", "<NA>", "N/A", "NA", "NULL", "NaN", "None", "n/a", "nan", "null"]
)
_BOOLEANS = {"True": 1, "TRUE": 1, "true": 1, "False": 0, "FALSE": 0, "false": 0}


def _affinity(declared: str) -> str:
    """SQLite's rule from a declared column type to the way values are stored."""
    declared = (declared or "").upper()
    if "INT" in declared:
        return "INTEGER"
    if any(word in declared for word in ("CHAR", "CLOB", "TEXT")):
        return "TEXT"
    if not declared or "BLOB" in declared:
        return "NONE"
    if any(word in declared for word in ("REAL", "FLOA", "DOUB")):
        return "REAL"
    return "NUMERIC"


def _parse_untyped(text):
    """Number of a CSV field for a column that has no type, else the text."""
    for parse in (int, float):
        try:
            value = parse(text)
        except (TypeError, ValueError):
            continue
        # "007" or "1_0" are codes: only a number written as itself is a number.
        if text in (str(value), repr(value)):
            return value
    return text


def _values_for(column: pd.Series, affinity: str) -> pd.Series:
    """Fields of a CSV column, read as text, as the values to store."""
    if affinity == "TEXT":
        return column
    column = column.where(~column.isin(_MISSING_NUMBER), None)
    if affinity == "NONE":
        # Series.map infers float64 for integers alongside missing fields.
        return pd.Series(
            [_parse_untyped(field) for field in column],
            index=column.index,
            dtype=object,
        )
    # SQLite itself turns the text of a number into INTEGER or REAL, exactly.
    return column.map(lambda field: _BOOLEANS.get(field, field), na_action="ignore")


class _ImportExportMixin:
    """Import/Export functionality"""

    def load_from_csv(
        self,
        table_name: str,
        csv_path: str,
        if_exists: str = "append",
        batch_size: int = 10_000,
        chunk_size: int = 100_000,
    ) -> None:
        """Import CSV with positive, non-bool integer batch and chunk sizes.

        Text columns keep every field as written ("007", "NA"); an empty field is
        NULL, so an empty string does not survive a round trip. In number columns
        marks such as NA are NULL. In a column without a type the text "5" becomes
        the number 5. CSV columns the table does not have are left out with a warning.
        Refuse invalid sizes or policies before transaction entry or CSV reads.
        Open the CSV reader before entering the transaction; always close it.
        """
        for name, size in (("batch_size", batch_size), ("chunk_size", chunk_size)):
            if not isinstance(size, Integral) or isinstance(size, bool) or size <= 0:
                raise ValueError(
                    f"Failed to import from CSV: {name} must be a positive integer"
                )
        if not isinstance(if_exists, str) or if_exists not in ("append", "replace", "fail"):
            raise ValueError(
                "Failed to import from CSV: if_exists must be 'append', 'replace' or 'fail'"
            )
        try:
            chunks = pd.read_csv(
                csv_path,
                chunksize=chunk_size,
                dtype=str,
                keep_default_na=False,
                na_values=[""],
            )
        except FileNotFoundError:
            raise FileNotFoundError(f"CSV file not found: {csv_path}")
        except Exception as err:
            raise ValueError(f"Failed to import from CSV: {err}")
        with chunks:
            with self.transaction():
                try:
                    # Determine target table columns so we can drop CSV columns
                    # the table doesn't have (e.g. exporting an `id` PRIMARY KEY
                    # and importing into a table without that column).
                    schema = self.get_table_schema(table_name)
                    types = dict(zip(schema["name"], schema["type"]))
                    extra = None
                    for chunk in chunks:
                        if extra is None:
                            extra = [c for c in chunk.columns if c not in types]
                            if extra:
                                log.warning(
                                    f"CSV columns not in table {table_name}, left out: {extra}"
                                )
                        chunk = chunk.drop(columns=extra).astype(object)
                        for name in chunk.columns:
                            chunk[name] = _values_for(chunk[name], _affinity(types[name]))
                        chunk.to_sql(
                            table_name,
                            self.conn,
                            if_exists=if_exists,
                            index=False,
                            chunksize=batch_size,
                            # "replace" creates the table again: keep its types.
                            dtype={name: types[name] for name in chunk.columns},
                        )
                        if_exists = "append"
                except FileNotFoundError:
                    raise FileNotFoundError(f"CSV file not found: {csv_path}")
                except Exception as err:
                    raise ValueError(f"Failed to import from CSV: {err}")

    def save_to_csv(
        self,
        table_name: str,
        output_path: str,
        columns: List[str] = None,
        where: str = None,
        batch_size: int = 10_000,
    ) -> None:
        """Export CSV using a positive, non-bool integer batch size.

        Invalid batch sizes raise ValueError before SQL or output changes.
        """
        # When the caller passes ["*"] (or no value), select all columns by
        # leaving columns=None so get_rows emits SELECT * — passing ["*"]
        # would produce SELECT "*" and a CSV with a literal "*" header.
        if columns is None or columns == ["*"]:
            columns = None
        try:
            if (
                not isinstance(batch_size, Integral)
                or isinstance(batch_size, bool)
                or batch_size <= 0
            ):
                raise ValueError("batch_size must be a positive integer")
            offset = 0
            while True:
                rows = self.get_rows(
                    columns=columns,
                    table_name=table_name,
                    where=where,
                    limit=batch_size,
                    offset=offset,
                    return_as="list",
                )
                names = [description[0] for description in self.cursor.description]
                # dtype=object: an integer column with a NULL must not become float.
                df = pd.DataFrame(rows, columns=names, dtype=object)
                if offset == 0 or rows:
                    df.to_csv(
                        output_path,
                        index=False,
                        mode="a" if offset else "w",
                        header=not offset,
                    )
                if len(rows) < batch_size:
                    break
                offset += batch_size
        except PermissionError:
            raise PermissionError(f"Cannot write to: {output_path}")
        except Exception as err:
            raise ValueError(f"Failed to export to CSV: {err}")


# EOF
