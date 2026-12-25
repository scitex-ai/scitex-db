#!/usr/bin/env python3
# -*- coding: utf-8 -*-
# Time-stamp: "2024-11-24 22:08:33 (ywatanabe)"
# File: ./scitex_repo/src/scitex/db/_Basemodules/_BaseTransactionMixin.py

THIS_FILE = __file__


#!/usr/bin/env python3
# -*- coding: utf-8 -*-

import contextlib


class _BaseTransactionMixin:
    @contextlib.contextmanager
    def transaction(self):
        # If begin() itself fails (e.g. nested transaction), let the error
        # propagate without invoking rollback() — there's nothing to roll
        # back from this frame, and rollback() may itself raise because no
        # transaction was started here.
        self.begin()
        try:
            yield
            self.commit()
        except Exception as e:
            self.rollback()
            raise e

    def begin(self):
        raise NotImplementedError

    def commit(self):
        raise NotImplementedError

    def rollback(self):
        raise NotImplementedError

    def enable_foreign_keys(self):
        raise NotImplementedError

    def disable_foreign_keys(self):
        raise NotImplementedError

    @property
    def writable(self):
        raise NotImplementedError

    @writable.setter
    def writable(self, state: bool):
        raise NotImplementedError


# EOF
