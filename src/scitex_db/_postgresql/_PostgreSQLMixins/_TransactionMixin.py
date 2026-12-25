#!/usr/bin/env python3
# -*- coding: utf-8 -*-
# Timestamp: "2025-02-27 22:15:42 (ywatanabe)"
# File: /home/ywatanabe/proj/scitex_dev/src/scitex/db/_PostgreSQLMixins/_TransactionMixin.py

THIS_FILE = (
    "/home/ywatanabe/proj/scitex_repo/src/scitex/db/_PostgreSQLMixins/_TransactionMixin.py"
)

import psycopg2
import psycopg2.extensions
from ..._BaseMixins._BaseTransactionMixin import _BaseTransactionMixin


class _TransactionMixin(_BaseTransactionMixin):
    _in_transaction = False

    def begin(self) -> None:
        """Open a transaction: execute() no longer commits until commit()."""
        if self._in_transaction:
            raise psycopg2.ProgrammingError("A transaction is already open")
        # psycopg2 sends BEGIN itself before the next statement.
        self.conn.commit()
        self._in_transaction = True

    def commit(self) -> None:
        """Keep the statements; raise when one of them failed, for then none is kept."""
        status = self.conn.info.transaction_status
        self._in_transaction = False
        if status == psycopg2.extensions.TRANSACTION_STATUS_INERROR:
            self.conn.rollback()
            raise psycopg2.InternalError(
                "A statement of the transaction failed; everything was rolled back"
            )
        self.conn.commit()

    def rollback(self) -> None:
        """Undo every statement since begin()."""
        self._in_transaction = False
        self.conn.rollback()

    def enable_foreign_keys(self) -> None:
        # In PostgreSQL, foreign key constraints are always enabled
        pass

    def disable_foreign_keys(self) -> None:
        # Warning: This is session-level and should be used carefully
        self.execute("SET session_replication_role = 'replica'")

    @property
    def writable(self) -> bool:
        try:
            self.cursor.execute(
                "SELECT current_setting('transaction_read_only') = 'off'"
            )
            return self.cursor.fetchone()[0]
        except psycopg2.Error:
            return True

    @writable.setter
    def writable(self, state: bool) -> None:
        try:
            if state:
                self.execute("SET TRANSACTION READ WRITE")
            else:
                self.execute("SET TRANSACTION READ ONLY")
        except psycopg2.Error as err:
            raise ValueError(f"Failed to set writable state: {err}")

    def _check_writable(self) -> None:
        if not self.writable:
            raise ValueError("Database is in read-only mode")


# EOF
