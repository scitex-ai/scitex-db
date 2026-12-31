#!/usr/bin/env python3
# -*- coding: utf-8 -*-


from typing import Optional


class _BaseBackupMixin:
    def backup_table(self, table: str, file_path: str):
        raise NotImplementedError

    def restore_table(self, table: str, file_path: str):
        raise NotImplementedError

    def backup_database(self, file_path: str):
        raise NotImplementedError

    def restore_database(self, file_path: str):
        raise NotImplementedError

    def copy_table(
        self, source_table: str, target_table: str, where: Optional[str] = None
    ):
        raise NotImplementedError


# EOF
