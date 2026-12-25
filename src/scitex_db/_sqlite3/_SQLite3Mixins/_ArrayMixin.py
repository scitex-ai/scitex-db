#!/usr/bin/env python3
# -*- coding: utf-8 -*-
# Timestamp: "2025-10-02 05:56:30 (ywatanabe)"
# File: /ssh:sp:/home/ywatanabe/proj/scitex_repo/src/scitex/db/_sqlite3/_SQLite3Mixins/_ArrayMixin.py
# ----------------------------------------
from __future__ import annotations
import os
__FILE__ = __file__
__DIR__ = os.path.dirname(__FILE__)
# ----------------------------------------

from ast import literal_eval
import hashlib
from numbers import Integral
import zlib
from typing import Any
from typing import Any as _Any
from typing import Dict, List, Optional, Tuple, Union

import numpy as np
import scitex_logging as slogging

logger = slogging.getLogger(__name__)


def _check_storable(column, array) -> None:
    """Refuse arrays whose raw bytes do not hold their values."""
    if not isinstance(array, np.ndarray):
        raise ValueError(f"{column} must be a NumPy array")
    if isinstance(array, np.ma.MaskedArray):
        raise ValueError(
            f"{column} is a masked array and its mask would be lost; "
            "save array.filled(...) or use save_blob"
        )
    if array.dtype.hasobject or array.dtype.names is not None:
        raise ValueError(
            f"{column} has dtype {array.dtype}, which raw bytes cannot hold; "
            "use save_blob"
        )


class _ArrayMixin:
    """Array data handling functionality"""

    def _rows_to_update(self, table_name, ids, where):
        """Return the WHERE clauses and parameters that select existing rows."""
        if ids is None:
            count = self.execute(
                f"SELECT COUNT(*) FROM {table_name} WHERE {where}"
            ).fetchone()[0]
            if not count:
                raise ValueError(f"No row of {table_name} matches where={where!r}")
            return [(f"({where})", ())]
        selected = [ids] if isinstance(ids, Integral) else list(ids)
        if not selected:
            raise ValueError("ids is empty; pass None to insert a new row")
        missing = [
            i
            for i in selected
            if self.execute(
                f"SELECT 1 FROM {table_name} WHERE id = ?", (i,)
            ).fetchone()
            is None
        ]
        if missing:
            raise ValueError(f"{table_name} has no row with id {missing}")
        return [("id = ?", (i,)) for i in selected]

    def verify_array_hash(
        self,
        table_name: str,
        column: str,
        row_id: int,
    ) -> bool:
        """Verify array integrity using stored hash.

        Parameters
        ----------
        table_name : str
            Name of the table
        column : str
            Name of the array column
        row_id : int
            ID of the row to verify

        Returns
        -------
        bool
            True if hash matches, False otherwise
        """
        # Load the array
        array = self.load_array(table_name, column, where=f"id = {row_id}")
        if array is None:
            return False

        # Get stored hash
        result = self.execute(
            f"SELECT {column}_hash FROM {table_name} WHERE id = ?", (row_id,)
        ).fetchone()

        if not result or not result[0]:
            return False

        stored_hash = result[0]

        # Calculate current hash
        current_hash = hashlib.sha256(array.tobytes()).hexdigest()[:16]

        return current_hash == stored_hash

    def save_arrays(
        self,
        table_name: str,
        data: Dict[str, np.ndarray],
        ids: Optional[Union[int, List[int]]] = None,
        additional_columns: Dict[str, Any] = None,
        compress: Optional[bool] = None,
        compress_level: int = 6,
        verbose: bool = True,
        where: Optional[str] = None,
    ) -> None:
        """Save multiple arrays to multiple columns in one operation.

        Object, masked and structured arrays raise ``ValueError``.

        Parameters
        ----------
        table_name : str
            Name of the table
        data : dict
            Dictionary mapping column names to numpy arrays
        ids : int, list of int, optional
            Row ID(s) to update; every row gets the arrays. An id without a
            row raises ``ValueError``. If None, inserts new row
        additional_columns : dict, optional
            Additional non-array columns to save
        compress : bool, optional
            Whether to compress arrays. If None, uses database default
        compress_level : int, default 6
            Compression level (1-9)
        verbose : bool, default True
            Whether to print status messages
        where : str, optional
            Condition that selects the rows to update (ignored if ids
            provided). ``ValueError`` if no row matches
        """
        self.ensure_connection()
        with self.lock:
            for column, arr in data.items():
                _check_storable(column, arr)
            targets = None
            if ids is not None or where:
                targets = self._rows_to_update(table_name, ids, where)

            if compress is None:
                compress = getattr(self, "compress_by_default", False)

            # Auto-add columns for all arrays
            for column in data.keys():
                for suffix in ["_dtype", "_shape", "_is_compressed", "_hash"]:
                    try:
                        self.execute(
                            f"ALTER TABLE {table_name} ADD COLUMN {column}{suffix} TEXT"
                        )
                    except:
                        pass

            # Prepare all columns and values
            all_columns = []
            all_values = []

            for column, arr in data.items():
                # Calculate hash from original array data
                array_hash = hashlib.sha256(arr.tobytes()).hexdigest()[:16]

                binary = arr.tobytes()
                if compress and len(binary) > 1024:
                    binary = zlib.compress(binary, level=compress_level)
                    is_compressed = True
                else:
                    is_compressed = False

                all_columns.extend(
                    [
                        column,
                        f"{column}_dtype",
                        f"{column}_shape",
                        f"{column}_is_compressed",
                        f"{column}_hash",
                    ]
                )
                all_values.extend(
                    [
                        binary,
                        str(arr.dtype),
                        str(arr.shape),
                        is_compressed,
                        array_hash,
                    ]
                )

            if additional_columns:
                all_columns = list(additional_columns.keys()) + all_columns
                all_values = list(additional_columns.values()) + all_values

            # Single insert/update
            if targets is not None:
                update_cols = [f"{col}=?" for col in all_columns]
                for condition, parameters in targets:
                    self.execute(
                        f"UPDATE {table_name} SET {','.join(update_cols)} "
                        f"WHERE {condition}",
                        (*all_values, *parameters),
                    )
            else:
                placeholders = ",".join(["?" for _ in all_columns])
                columns_str = ",".join(all_columns)
                query = f"INSERT INTO {table_name} ({columns_str}) VALUES ({placeholders})"
                self.execute(query, tuple(all_values))

            if verbose:
                logger.info(
                    f"Saved {len(data)} arrays to `{table_name}` table "
                    f"in `{self.db_path}`"
                )

    def save_array(
        self,
        table_name: str,
        data: np.ndarray,
        column: str = "data",
        ids: Optional[Union[int, List[int]]] = None,
        where: str = None,
        additional_columns: Dict[str, _Any] = None,
        batch_size: int = 1000,
        compress: Optional[bool] = None,
        compress_level: int = 6,
        verbose: bool = True,
    ) -> None:
        """Save numpy array to database column.

        Parameters
        ----------
        table_name : str
            Name of the table
        data : np.ndarray
            Numpy array to save
        column : str, default "data"
            Column name for the array
        ids : int, list of int, optional
            Row ID(s) to update; every row gets the array. An id without a
            row raises ``ValueError``. If None, inserts new row
        where : str, optional
            WHERE clause for update (ignored if ids provided). ``ValueError``
            if no row matches
        additional_columns : dict, optional
            Additional non-array columns to save
        batch_size : int, default 1000
            Batch size for operations (not used)
        compress : bool, optional
            Whether to compress. If None, uses database default
        compress_level : int, default 6
            Compression level (1-9)
        verbose : bool, default True
            Whether to print status messages
        """

        self.save_arrays(
            table_name=table_name,
            data={column: data},
            ids=ids,
            additional_columns=additional_columns,
            compress=compress,
            compress_level=compress_level,
            verbose=verbose,
            where=where,
        )

    def load_arrays(
        self,
        table_name: str,
        columns: Union[List[str], str] = "all",
        ids: Union[int, List[int], str] = "all",
        where: str = None,
        batch_size: int = 128,
        verbose: bool = True,
    ) -> Dict[str, np.ndarray]:
        """Load multiple array columns in one query.

        Parameters
        ----------
        table_name : str
            Name of the table
        columns : list of str or "all", default "all"
            Column names to load, default "all"
        ids : int, list of int, or "all", default "all"
            Row IDs to load. "all" loads all rows. A list also sets the order
        where : str, optional
            WHERE clause to filter rows
        batch_size : int, default 128
            Batch size for loading
        verbose : bool, default True
            Whether to print status messages

        Returns
        -------
        dict
            Dictionary mapping column names to stacked arrays. A NULL row of a
            floating or complex column becomes NaN.

        Raises
        ------
        ValueError
            A column of another dtype has NULL rows beside arrays; no value
            of that dtype can mark them.
        """
        self.ensure_connection()
        self._check_context_manager()

        all_table_columns = self.get_table_schema(table_name)["name"].tolist()
        if columns == "all":
            array_columns = []
            for col in all_table_columns:
                if (
                    (f"{col}_dtype" in all_table_columns)
                    and (f"{col}_shape" in all_table_columns)
                    and (f"{col}_is_compressed" in all_table_columns)
                    # _hash might not exist in older databases, so make it optional
                ):
                    array_columns.append(col)
        else:
            array_columns = columns if isinstance(columns, list) else [columns]

        # Tables without an id column, and older ones without the flag, load too.
        query_columns = ["id"] if "id" in all_table_columns else []
        for col in array_columns:
            query_columns.extend([col, f"{col}_dtype", f"{col}_shape"])
            if f"{col}_is_compressed" in all_table_columns:
                query_columns.append(f"{col}_is_compressed")

        df = self.get_rows(
            table_name=table_name,
            columns=query_columns,
            ids=ids,
            where=where,
            return_as="dataframe",
        )
        if not isinstance(ids, (str, Integral)):
            position = {row_id: i for i, row_id in reversed(list(enumerate(ids)))}
            df = df.iloc[np.argsort(df["id"].map(position).to_numpy(), kind="stable")]

        result = {}
        for array_col in array_columns:
            arrays = []
            valid_arrays = []

            for _, row in df.iterrows():
                blob = row[array_col]
                if blob is not None:
                    # Handle is_compressed as either int or string
                    is_compressed = row.get(f"{array_col}_is_compressed")
                    if is_compressed in [1, "1", True]:
                        blob = zlib.decompress(blob)
                    arr = np.frombuffer(
                        blob, dtype=np.dtype(row[f"{array_col}_dtype"])
                    ).reshape(literal_eval(row[f"{array_col}_shape"]))
                    valid_arrays.append(arr)

            if valid_arrays:
                ref_shape = valid_arrays[0].shape
                ref_dtype = valid_arrays[0].dtype
                null_rows = df[array_col].isna().to_numpy()
                if null_rows.any() and not np.issubdtype(ref_dtype, np.inexact):
                    where_null = (
                        df["id"][null_rows].tolist()
                        if "id" in df
                        else np.flatnonzero(null_rows).tolist()
                    )
                    raise ValueError(
                        f"{table_name}.{array_col} is NULL in rows {where_null} "
                        f"and dtype {ref_dtype} has no missing value; select the "
                        f"other rows, e.g. where='{array_col} IS NOT NULL'"
                    )

                for _, row in df.iterrows():
                    blob = row[array_col]
                    if blob is None:
                        arr = np.full(ref_shape, np.nan, dtype=ref_dtype)
                    else:
                        # Handle is_compressed as either int or string
                        is_compressed = row.get(f"{array_col}_is_compressed")
                        if is_compressed in [1, "1", True]:
                            blob = zlib.decompress(blob)
                        arr = np.frombuffer(
                            blob, dtype=np.dtype(row[f"{array_col}_dtype"])
                        ).reshape(literal_eval(row[f"{array_col}_shape"]))
                    arrays.append(arr)

                result[array_col] = np.stack(arrays) if arrays else None
            else:
                result[array_col] = None

        if verbose:
            logger.info(
                f"Loaded {len(array_columns)} array columns from {table_name}"
            )

        return result

    def load_array(
        self,
        table_name: str,
        column: str,
        ids: Union[int, List[int], str] = "all",
        where: str = None,
        order_by: str = None,
        batch_size: int = 128,
        dtype: np.dtype = None,
        shape: Optional[Tuple] = None,
        verbose: bool = True,
    ) -> Optional[np.ndarray]:
        """Load numpy array from database column.

        Parameters
        ----------
        table_name : str
            Name of the table
        column : str
            Column name containing the array
        ids : int, list of int, or "all", default "all"
            Row IDs to load. "all" loads all rows
        where : str, optional
            WHERE clause to filter rows
        order_by : str, optional
            ORDER BY clause (not used)
        batch_size : int, default 128
            Batch size for loading
        dtype : np.dtype, optional
            Data type hint (not used)
        shape : tuple, optional
            Shape hint (not used)
        verbose : bool, default True
            Whether to print status messages

        Returns
        -------
        np.ndarray or None
            Stacked array or None if no data
        """

        result = self.load_arrays(
            table_name=table_name,
            columns=[column],
            ids=ids,
            where=where,
            batch_size=batch_size,
            verbose=verbose,
        )
        return result.get(column) if result else None

    # def binary_to_array(
    #     self,
    #     binary_data,
    #     dtype_str=None,
    #     shape_str=None,
    #     dtype=None,
    #     shape=None,
    # ):
    #     """Convert binary data to numpy array.

    #     Parameters
    #     ----------
    #     binary_data : bytes
    #         Binary array data
    #     dtype_str : str, optional
    #         String representation of dtype
    #     shape_str : str, optional
    #         String representation of shape
    #     dtype : np.dtype, optional
    #         Numpy dtype (used if dtype_str not provided)
    #     shape : tuple, optional
    #         Array shape (used if shape_str not provided)

    #     Returns
    #     -------
    #     np.ndarray or bytes
    #         Decoded array or original binary if no metadata
    #     """

    #     if binary_data is None:
    #         return None

    #     if dtype_str and shape_str:
    #         return np.frombuffer(
    #             binary_data, dtype=np.dtype(dtype_str)
    #         ).reshape(eval(shape_str))
    #     elif dtype and shape:
    #         return np.frombuffer(binary_data, dtype=dtype).reshape(shape)
    #     return binary_data

    def binary_to_array(
        self,
        binary_data,
        dtype_str=None,
        shape_str=None,
        dtype=None,
        shape=None,
        compressed=False,
    ):
        if binary_data is None:
            return None

        # Decompress if needed
        if compressed:
            binary_data = zlib.decompress(binary_data)

        if dtype_str and shape_str:
            return np.frombuffer(
                binary_data, dtype=np.dtype(dtype_str)
            ).reshape(literal_eval(shape_str))
        elif dtype is not None and shape is not None:
            return np.frombuffer(binary_data, dtype=dtype).reshape(shape)
        return binary_data

    def get_array_dict(self, df, columns=None, dtype=None, shape=None):
        """Extract arrays from dataframe columns into dictionary.

        Parameters
        ----------
        df : pd.DataFrame
            Dataframe with binary array data
        columns : list of str, optional
            Columns to decode. If None, decodes all array columns
        dtype : np.dtype, optional
            Fallback dtype if metadata missing. A supplied column compression
            flag is honored with fallback dtype/shape hints.
        shape : tuple, optional
            Fallback shape if metadata missing. Use () for a scalar payload;
            None means no shape hint.

        Returns
        -------
        dict
            Dictionary mapping column names to stacked arrays. Columns with
            no rows or only NULL payloads map to None, matching load_arrays.
            If the first present array is floating, NULL rows use NaN arrays
            with that array's shape and dtype before stacking.

        Raises
        ------
        ValueError
            A selected column lacks dtype/shape metadata and usable fallback
            dtype and shape hints.
        """

        result = {}
        if columns is None and dtype is None and shape is None:
            columns = [
                col for col in df.columns
                if f"{col}_dtype" in df.columns and f"{col}_shape" in df.columns
            ]
        elif columns is None:
            columns = [
                col
                for col in df.columns
                if not (
                    col.endswith("_dtype")
                    or col.endswith("_shape")
                    or col.endswith("_is_compressed")
                )
            ]

        for col in columns:
            if f"{col}_dtype" in df.columns and f"{col}_shape" in df.columns:
                arrays = [
                    self.binary_to_array(
                        row[col], row[f"{col}_dtype"], row[f"{col}_shape"],
                        compressed=row.get(f"{col}_is_compressed") in [1, "1", True],
                    )
                    for _, row in df.iterrows()
                ]
            elif dtype is not None and shape is not None:
                if f"{col}_is_compressed" in df.columns:
                    arrays = [
                        self.binary_to_array(
                            value, dtype=dtype, shape=shape,
                            compressed=flag in [1, "1", True],
                        )
                        for value, flag in zip(df[col], df[f"{col}_is_compressed"])
                    ]
                else:
                    arrays = [
                        self.binary_to_array(x, dtype=dtype, shape=shape)
                        for x in df[col]
                    ]
            else:
                raise ValueError(
                    f"Array column {col!r} requires dtype/shape metadata "
                    "or both dtype and shape hints"
                )
            if any(arr is None for arr in arrays):
                reference = next((arr for arr in arrays if arr is not None), None)
                if isinstance(reference, np.ndarray) and np.issubdtype(
                    reference.dtype, np.floating
                ):
                    arrays = [
                        np.full(reference.shape, np.nan, dtype=reference.dtype)
                        if arr is None else arr
                        for arr in arrays
                    ]

            result[col] = (
                np.stack(arrays) if any(arr is not None for arr in arrays) else None
            )

        return result

    # def decode_array_columns(self, df, columns=None, dtype=None, shape=None):
    #     """Decode binary array columns in-place in dataframe.

    #     Parameters
    #     ----------
    #     df : pd.DataFrame
    #         Dataframe with binary array data
    #     columns : list of str, optional
    #         Columns to decode. If None, decodes all array columns
    #     dtype : np.dtype, optional
    #         Fallback dtype if metadata missing
    #     shape : tuple, optional
    #         Fallback shape if metadata missing

    #     Returns
    #     -------
    #     pd.DataFrame
    #         Same dataframe with decoded arrays
    #     """

    #     if columns is None:
    #         columns = [
    #             col
    #             for col in df.columns
    #             if not (
    #                 col.endswith("_dtype")
    #                 or col.endswith("_shape")
    #                 or col.endswith("_is_compressed")
    #             )
    #         ]

    #     for col in columns:
    #         if f"{col}_dtype" in df.columns and f"{col}_shape" in df.columns:
    #             df[col] = df.apply(
    #                 lambda row: self.binary_to_array(
    #                     row[col], row[f"{col}_dtype"], row[f"{col}_shape"]
    #                 ),
    #                 axis=1,
    #             )
    #         elif dtype and shape:
    #             df[col] = df[col].apply(
    #                 lambda x: self.binary_to_array(x, dtype=dtype, shape=shape)
    #             )
    #     return df

    def decode_array_columns(self, df, columns=None, dtype=None, shape=None):
        if columns is None and dtype is None and shape is None:
            columns = [
                col for col in df.columns
                if f"{col}_dtype" in df.columns and f"{col}_shape" in df.columns
            ]
        elif columns is None:
            columns = [
                col
                for col in df.columns
                if not (
                    col.endswith("_dtype")
                    or col.endswith("_shape")
                    or col.endswith("_is_compressed")
                )
            ]

        for col in columns:
            if f"{col}_dtype" in df.columns and f"{col}_shape" in df.columns:
                if len(df.index) == 0:
                    continue
                df[col] = df.apply(
                    lambda row: self.binary_to_array(
                        row[col],
                        row[f"{col}_dtype"],
                        row[f"{col}_shape"],
                        compressed=row.get(f"{col}_is_compressed") in [1, "1", True],
                    ),
                    axis=1,
                )
            elif dtype is not None and shape is not None:
                if f"{col}_is_compressed" in df.columns and len(df.index) > 0:
                    df[col] = df.apply(
                        lambda row: self.binary_to_array(
                            row[col], dtype=dtype, shape=shape,
                            compressed=row.get(f"{col}_is_compressed") in [1, "1", True],
                        ),
                        axis=1,
                    )
                elif isinstance(shape, tuple) and not shape and len(df.index) > 0:
                    # Row-wise apply keeps scalar ndarray cells and their dtype.
                    df[col] = df.apply(
                        lambda row: self.binary_to_array(
                            row[col], dtype=dtype, shape=shape
                        ),
                        axis=1,
                    )
                else:
                    df[col] = df[col].apply(
                        lambda x: self.binary_to_array(x, dtype=dtype, shape=shape)
                    )
        return df

# EOF
