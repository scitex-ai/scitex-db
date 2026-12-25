#!/usr/bin/env python3
"""The preflight names every guarantee of a table that would not arrive."""

from __future__ import annotations

import sqlite3

import pytest

from scitex_db._migrate._plan import Disposition, TablePlan
from scitex_db._migrate._preflight import preflight
from scitex_db._migrate._triggers import translate_schema_object

PLAN = {"users": TablePlan("users", Disposition.MIGRATE)}


@pytest.fixture
def report(tmp_path):
    """Preflight of a ``users`` table with the given columns."""

    def run(columns, **options):
        path = str(tmp_path / "store.db")
        connection = sqlite3.connect(path)
        connection.execute(f"CREATE TABLE users ({columns})")
        connection.commit()
        connection.close()
        return preflight(path, PLAN, **options)

    return run


@pytest.mark.parametrize(
    ("column", "kind", "name"),
    [
        ("age INT CHECK (age >= 0)", "check", "users_age_check"),
        ("age INT, CHECK (age >= 0)", "check", "users_check"),
        ("boss INT REFERENCES users (id)", "foreign key", "users_boss_foreign_key"),
        (
            "boss INT, FOREIGN KEY (boss) REFERENCES users (id)",
            "foreign key",
            "users_foreign_key",
        ),
        ("mail TEXT COLLATE NOCASE", "collation", "users_mail_collation"),
        (
            "age INT, adult INT GENERATED ALWAYS AS (age >= 18) STORED",
            "generated column",
            "users_adult_generated_column",
        ),
        ("age INT, adult INT AS (age >= 18)", "generated column", "users_adult_generated_column"),
    ],
)
def test_what_cannot_be_carried_is_named_and_blocks(report, column, kind, name):
    # Arrange
    columns = f"id INTEGER PRIMARY KEY, {column}"
    # Act
    found = report(columns)
    # Assert
    assert (found.ok, [(o.kind, o.name) for o in found.uncarried]) == (
        False,
        [(kind, name)],
    )


@pytest.mark.parametrize(
    ("column", "ddl"),
    [
        (
            "mail TEXT UNIQUE",
            'CREATE UNIQUE INDEX "users_mail_key" ON "users" ("mail")',
        ),
        (
            "a INT, b INT, UNIQUE (b, a)",
            'CREATE UNIQUE INDEX "users_b_a_key" ON "users" ("b", "a")',
        ),
    ],
)
def test_unique_is_carried_as_an_index(report, column, ddl):
    # Arrange
    columns = f"id INTEGER PRIMARY KEY, {column}"
    # Act
    found = report(columns)
    # Assert
    assert (found.ok, [translate_schema_object(o).rstrip(";") for o in found.carried]) == (
        True,
        [ddl],
    )


def test_unique_that_ignores_case_is_not_carried(report):
    # Arrange
    columns = "id INTEGER PRIMARY KEY, mail TEXT COLLATE NOCASE UNIQUE"
    # Act
    found = report(columns)
    # Assert
    assert [o.kind for o in found.uncarried] == ["unique constraint", "collation"]


def test_declined_constraint_does_not_block(report):
    # Arrange
    columns = "id INTEGER PRIMARY KEY, age INT CHECK (age >= 0)"
    # Act
    found = report(columns, excluded_objects={"users_age_check": "added by hand"})
    # Assert
    assert found.ok


def test_two_checks_get_two_names(report):
    # Arrange
    columns = "id INTEGER PRIMARY KEY, a INT, CHECK (a > 0), CHECK (a < 9)"
    # Act
    found = report(columns)
    # Assert
    assert [o.name for o in found.uncarried] == ["users_check", "users_check_2"]


def test_names_and_defaults_are_not_taken_for_constraints(report):
    # Arrange
    columns = """id INTEGER PRIMARY KEY, "check" TEXT DEFAULT 'references as',
        checked INT NOT NULL DEFAULT 0 -- CHECK (nothing)
    """
    # Act
    found = report(columns)
    # Assert
    assert (found.ok, found.uncarried) == (True, ())


# EOF
