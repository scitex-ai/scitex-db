#!/usr/bin/env python3
"""Rebuild one SQLite table with its columns in another order, or without some.

SQLite has no statement for this, so the table is created again and the rows
are copied. The new table is written from the text of the old CREATE TABLE
statement, not from PRAGMA table_info: the PRAGMA does not report UNIQUE,
CHECK, COLLATE, REFERENCES, AUTOINCREMENT, STRICT or generated columns.
"""

from __future__ import annotations

import re
import sqlite3
from typing import List, Optional, Set, Tuple

_TOKEN = re.compile(
    r"""(?P<comment>--[^\n]*|/\*.*?(?:\*/|\Z))
      | (?P<quoted>'(?:[^']|'')*'|"(?:[^"]|"")*"|`(?:[^`]|``)*`|\[[^\]]*\])
      | (?P<other>.)""",
    re.VERBOSE | re.DOTALL,
)
_CONSTRAINT = re.compile(r"(CONSTRAINT|PRIMARY|UNIQUE|CHECK|FOREIGN)\b", re.IGNORECASE)


def quote(name: str) -> str:
    """Quote an SQL identifier."""
    return '"' + str(name).replace('"', '""') + '"'


def _unquote(definition: str) -> str:
    """Return the column name a column definition starts with."""
    first = _TOKEN.match(definition)
    if first.group("quoted"):
        text = first.group("quoted")
        end = text[-1]
        return text[1:-1].replace(end * 2, end) if end != "]" else text[1:-1]
    return re.match(r"[^\s(,]+", definition).group()


def clauses(definition: str) -> Set[str]:
    """Return the keywords of a definition, in upper case.

    Quoted text and anything in brackets is left out, so a column called
    "check" or a default like 'references' is not taken for a keyword.
    """
    words, depth = "", 0
    for token in _TOKEN.finditer(definition):
        other = token.group("other")
        depth += (other == "(") - (other == ")")
        words += other if other and depth == 0 and other != ")" else " "
    return set(words.upper().split())


def split_create_table(sql: str) -> Tuple[List[Tuple[str, str]], List[str], str]:
    """Split a CREATE TABLE statement.

    Returns the columns as (name, definition), the table constraints, and the
    text after the closing bracket (WITHOUT ROWID, STRICT). Comments are left out.
    """
    parts, current, depth, tail = [], "", 0, None
    for token in _TOKEN.finditer(sql):
        text = " " if token.group("comment") else token.group()
        if tail is not None:
            tail += text
            continue
        if token.group("other") == "(":
            depth += 1
            if depth == 1:
                current = ""
                continue
        elif token.group("other") == ")":
            depth -= 1
            if depth == 0:
                parts.append(current.strip())
                tail = ""
                continue
        elif token.group("other") == "," and depth == 1:
            parts.append(current.strip())
            current = ""
            continue
        current += text
    if tail is None:
        raise ValueError(f"No column list in: {sql}")
    columns = [(_unquote(p), p) for p in parts if not _CONSTRAINT.match(p)]
    return columns, [p for p in parts if _CONSTRAINT.match(p)], tail.strip()


def rebuild_table(
    connection: sqlite3.Connection, table: str, names: Optional[List[str]]
) -> None:
    """Create ``table`` again with the columns ``names``, in that order.

    Constraints, indexes, triggers and the AUTOINCREMENT counter are kept.
    Everything happens in one transaction: on any error the table is as before.
    Call it outside a transaction. Generated columns missing from ``names`` are
    put at the end.
    """
    found = connection.execute(
        "SELECT name, sql FROM main.sqlite_master"
        " WHERE type = 'table' AND name = ? COLLATE NOCASE",
        (table,),
    ).fetchone()
    if found is None or not re.match(r"\s*CREATE\s+TABLE\b", found[1], re.IGNORECASE):
        raise ValueError(f"{table} is not an ordinary table of this database")
    table = found[0]
    columns, constraints, tail = split_create_table(found[1])
    definitions = dict(columns)
    info = connection.execute(f"PRAGMA table_xinfo({quote(table)})").fetchall()
    generated = [row[1] for row in info if row[6] in (2, 3)]
    if set(definitions) != {row[1] for row in info}:
        raise ValueError(f"Could not read the column definitions of {table}")
    names = list(names) + [n for n in generated if n not in names]
    if len(set(names)) != len(names):
        raise ValueError(f"A column is named twice: {names}")
    dropped = [n for n in definitions if n not in names]
    stored = ", ".join(quote(n) for n in names if n not in generated)
    if not stored:
        raise ValueError("Cannot drop all columns from table")

    dependents = connection.execute(
        "SELECT type, name, sql FROM main.sqlite_master WHERE type IN"
        " ('index', 'trigger') AND tbl_name = ? COLLATE NOCASE AND sql IS NOT NULL",
        (table,),
    ).fetchall()
    for kind, name, sql in dependents:
        used = [n for n in dropped if re.search(rf"\b{re.escape(n)}\b", sql, re.I)]
        if used:
            raise ValueError(f"The {kind} {name} uses the column {used[0]}")

    temporary = f"{table}_scitex_db_rebuild"
    body = ", ".join([definitions[n] for n in names] + constraints)
    settings = {
        name: connection.execute(f"PRAGMA {name}").fetchone()[0]
        for name in ("foreign_keys", "legacy_alter_table")
    }
    # DROP TABLE would delete the rows of tables that refer to this one, and
    # RENAME would check views while the table is missing.
    connection.execute("PRAGMA foreign_keys = OFF")
    connection.execute("PRAGMA legacy_alter_table = ON")
    try:
        connection.execute("BEGIN EXCLUSIVE")
        connection.execute(f"CREATE TABLE {quote(temporary)} ({body}) {tail}")
        connection.execute(
            f"INSERT INTO {quote(temporary)} ({stored})"
            f" SELECT {stored} FROM {quote(table)}"
        )
        counter = None
        if re.search(r"\bAUTOINCREMENT\b", body, re.IGNORECASE):
            counter = connection.execute(
                "SELECT seq FROM sqlite_sequence WHERE name = ?", (table,)
            ).fetchone()
        connection.execute(f"DROP TABLE {quote(table)}")
        connection.execute(
            f"ALTER TABLE {quote(temporary)} RENAME TO {quote(table)}"
        )
        if counter is not None:
            connection.execute("DELETE FROM sqlite_sequence WHERE name = ?", (table,))
            connection.execute(
                "INSERT INTO sqlite_sequence (name, seq) VALUES (?, ?)",
                (table, counter[0]),
            )
        for _, _, sql in dependents:
            connection.execute(sql)
        connection.commit()
    except BaseException:
        connection.rollback()
        raise
    finally:
        for name, value in settings.items():
            connection.execute(f"PRAGMA {name} = {value}")


# EOF
