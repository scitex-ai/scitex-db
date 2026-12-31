#!/usr/bin/env python3
# -*- coding: utf-8 -*-



#!/usr/bin/env python3
# -*- coding: utf-8 -*-

from typing import List, Optional

import pandas as pd


def _rows_frame(rows, names):
    """Keep pandas inference except where a float column rounds SQL integers."""
    frame = pd.DataFrame(rows, columns=names)
    for i, dtype in enumerate(frame.dtypes):
        if dtype.kind == "f" and any(
            isinstance(row[i], int) and float(row[i]) != row[i] for row in rows
        ):
            values = pd.Series([row[i] for row in rows], dtype=object)
            frame.isetitem(i, values)
    return frame


class _BaseRowMixin:
    def get_rows(
        self,
        table_name: str,
        columns: List[str] = None,
        where: str = None,
        order_by: str = None,
        limit: Optional[int] = None,
        offset: Optional[int] = None,
        return_as: str = "dataframe",
    ):
        raise NotImplementedError

    def get_row_count(self, table_name: str = None, where: str = None) -> int:
        raise NotImplementedError


# EOF
