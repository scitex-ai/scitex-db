"""Identify SQLite keys that alias the native rowid."""


def rowid_alias(connection, table, table_info):
    """Return the rowid column name, or None if the key is separate."""
    keys = [col for col in table_info if col[5]]
    if len(keys) != 1 or keys[0][2].strip().upper() != "INTEGER":
        return None
    # INTEGER PRIMARY KEY DESC and WITHOUT ROWID have their own PK index.
    indexed = connection.execute(
        "SELECT 1 FROM pragma_index_list(?) WHERE origin = 'pk'", (table,)
    ).fetchone()
    return None if indexed else keys[0][1]
