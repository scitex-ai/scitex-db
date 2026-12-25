#!/usr/bin/env python3
# -*- coding: utf-8 -*-
# Timestamp: "2025-09-10 08:05:21 (ywatanabe)"
# File: /ssh:sp:/home/ywatanabe/proj/scitex_repo/src/scitex/db/_check_health.py
# ----------------------------------------
from __future__ import annotations
import os
__FILE__ = __file__
__DIR__ = os.path.dirname(__FILE__)
# ----------------------------------------

import re
import sqlite3
from contextlib import closing
from typing import Any, Dict, List

import pandas as pd
import scitex_logging as slogging

from ._loadability import array_faults, blob_faults, find_faults, quote, row_faults

log = slogging.getLogger(__name__)

_SQLITE_HEADER_BYTES = 100


# What PRAGMA integrity_check says when an index disagrees with its intact table.
_INDEX_FAULT = re.compile(r"missing from index|wrong # of entries in index")


def _rebuild_indexes(conn, results) -> bool:
    """Rebuild every index from its table; True when the database is sound after it."""
    try:
        conn.execute("REINDEX")
        sound = conn.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
    except sqlite3.Error as error:
        results["issues"].append(f"Rebuilding the indexes failed: {error}")
        return False
    if sound:
        results["recommendations"].append("Damaged indexes were rebuilt")
    return sound


def check_health(
    db_path: str, verbose: bool = True, fix_issues: bool = False
) -> Dict[str, Any]:
    """Comprehensive health check for SQLite database

    Parameters
    ----------
    db_path : str
        Path to database file
    verbose : bool, default True
        Print detailed results
    fix_issues : bool, default False
        Rebuild damaged indexes. Tables are never changed.

    Returns
    -------
    dict
        Health check results
    """
    results = {
        "database_path": db_path,
        "exists": False,
        "accessible": False,
        "integrity": "UNKNOWN",
        "tables": [],
        "issues": [],
        "stats": {},
        "recommendations": [],
        "loadability": {"rows": False, "arrays": False, "blobs": False},
    }

    # Check file existence
    if not os.path.exists(db_path):
        results["issues"].append(f"Database file does not exist: {db_path}")
        return results

    results["exists"] = True
    file_size = os.path.getsize(db_path)
    results["stats"]["file_size_mb"] = file_size / (1024 * 1024)

    # SQLite opens a file without a complete header as a new, empty database
    if file_size == 0:
        results["issues"].append("File is empty (0 bytes): new, or its data is lost")
    elif file_size < _SQLITE_HEADER_BYTES:
        results["issues"].append(f"Not a database: the file has only {file_size} bytes")

    try:
        with closing(sqlite3.connect(db_path, timeout=10.0)) as conn, conn:
            cursor = conn.cursor()
            results["accessible"] = True

            # Integrity check
            integrity_result = cursor.execute(
                "PRAGMA integrity_check"
            ).fetchall()
            results["integrity"] = (
                "OK" if integrity_result[0][0] == "ok" else "CORRUPTED"
            )

            if results["integrity"] == "CORRUPTED":
                faults = [row[0] for row in integrity_result]
                only_indexes = all(_INDEX_FAULT.search(fault) for fault in faults)
                if fix_issues and only_indexes and _rebuild_indexes(conn, results):
                    results["integrity"] = "OK"
                else:
                    results["issues"].append("Database integrity check failed")
                    results["recommendations"].append(
                        "Only indexes are damaged: run with fix_issues=True"
                        if only_indexes and not fix_issues
                        else "Restore from backup"
                    )

            # Get table information
            cursor.execute("SELECT name FROM sqlite_master WHERE type='table'")
            table_names = [row[0] for row in cursor.fetchall()]
            results["stats"]["table_count"] = len(table_names)

            total_rows = 0
            for table_name in table_names:
                cursor.execute(f"SELECT COUNT(*) FROM {quote(table_name)}")
                row_count = cursor.fetchone()[0]
                total_rows += row_count
                results["tables"].append(
                    {"name": table_name, "row_count": row_count}
                )

            results["stats"]["total_rows"] = total_rows

            # Check for empty tables
            empty_tables = [
                t for t in results["tables"] if t["row_count"] == 0
            ]
            if empty_tables:
                results["issues"].append(
                    f"{len(empty_tables)} empty tables found"
                )

            # Check database settings
            cursor.execute("PRAGMA journal_mode")
            journal_mode = cursor.fetchone()[0]
            results["stats"]["journal_mode"] = journal_mode

            cursor.execute("PRAGMA page_size")
            page_size = cursor.fetchone()[0]
            results["stats"]["page_size"] = page_size

            cursor.execute("PRAGMA page_count")
            page_count = cursor.fetchone()[0]
            results["stats"]["page_count"] = page_count

            # Check for foreign key violations
            cursor.execute("PRAGMA foreign_key_check")
            fk_violations = cursor.fetchall()
            if fk_violations:
                results["issues"].append(
                    f"{len(fk_violations)} foreign key violations"
                )
                results["recommendations"].append(
                    "Fix foreign key constraints"
                )

            # Performance recommendations
            if results["stats"]["total_rows"] > 10000:
                cursor.execute(
                    "SELECT COUNT(*) FROM sqlite_master WHERE type='index'"
                )
                index_count = cursor.fetchone()[0]
                if index_count < len(table_names):
                    results["recommendations"].append(
                        "Consider adding indexes for better performance"
                    )

            # Auto-vacuum check
            cursor.execute("PRAGMA auto_vacuum")
            auto_vacuum = cursor.fetchone()[0]
            if auto_vacuum == 0 and results["stats"]["file_size_mb"] > 100:
                results["recommendations"].append(
                    "Consider enabling auto_vacuum for large databases"
                )

    except sqlite3.Error as ee:
        results["issues"].append(f"Database connection failed: {ee}")
    except Exception as ee:
        results["issues"].append(f"Unexpected error: {ee}")

    # Test loadability. A file that could not be scanned at all (not a database,
    # locked) is not read again; its loadability stays False.
    if results["integrity"] != "UNKNOWN":
        for name, check in _LOADABILITY_CHECKS.items():
            faults = find_faults(db_path, check)
            results["loadability"][name] = not faults
            results["issues"].extend(
                f"{name.capitalize()} are not loadable: {fault}" for fault in faults
            )

    # Generate summary
    health_score = 100
    health_score -= len(results["issues"]) * 20
    # Data that cannot be read is never "healthy", however short the list is
    if results["integrity"] != "OK" or not all(results["loadability"].values()):
        health_score = min(health_score, 40)
    if file_size < _SQLITE_HEADER_BYTES:
        health_score = min(health_score, 40 if file_size else 60)
    health_score = max(0, health_score)

    results["health_score"] = health_score
    results["status"] = (
        "HEALTHY"
        if health_score >= 80
        else "ISSUES_FOUND" if health_score >= 50 else "CRITICAL"
    )

    if verbose:
        log.info(f"\nDatabase Health Check: {db_path}")
        log.info(f"Status: {results['status']} (Score: {health_score}/100)")
        log.info(f"File size: {results['stats'].get('file_size_mb', 0):.2f} MB")
        log.info(f"Tables: {results['stats'].get('table_count', 0)}")
        log.info(f"Total rows: {results['stats'].get('total_rows', 0)}")

        # Loadability status
        loadability = results["loadability"]
        log.info(
            f"Loadability - Rows: {'✓' if loadability['rows'] else '✗'}, "
            f"Arrays: {'✓' if loadability['arrays'] else '✗'}, "
            f"Blobs: {'✓' if loadability['blobs'] else '✗'}"
        )

        if results["issues"]:
            log.info(f"\nIssues found ({len(results['issues'])}):")
            for issue in results["issues"]:
                log.info(f"  - {issue}")

        if results["recommendations"]:
            log.info(f"\nRecommendations ({len(results['recommendations'])}):")
            for rec in results["recommendations"]:
                log.info(f"  - {rec}")

    return results


_LOADABILITY_CHECKS = {
    "rows": row_faults,
    "arrays": array_faults,
    "blobs": blob_faults,
}


def _is_loadable(name: str, db_path: str, table_name: str, verbose: bool) -> bool:
    faults = find_faults(db_path, _LOADABILITY_CHECKS[name], table_name)
    if verbose:
        for fault in faults:
            log.warning(f"{name.capitalize()} of {db_path} are not loadable: {fault}")
    return not faults


def is_rows_loadable(
    db_path: str, table_name: str = None, verbose: bool = False
) -> bool:
    """Check that every row can be read (without its BLOB columns)

    Parameters
    ----------
    db_path : str
        Path to database file, opened read-only
    table_name : str, optional
        Specific table to test. If None, tests all tables
    verbose : bool, default False
        Log what cannot be read

    Returns
    -------
    bool
        True if all of them can be read, False otherwise
    """
    return _is_loadable("rows", db_path, table_name, verbose)


def is_arrays_loadable(
    db_path: str, table_name: str = None, verbose: bool = False
) -> bool:
    """Check that every array of ``save_array`` can be decoded and matches its hash

    Parameters
    ----------
    db_path : str
        Path to database file, opened read-only
    table_name : str, optional
        Specific table to test. If None, tests all tables
    verbose : bool, default False
        Log what cannot be read

    Returns
    -------
    bool
        True if all of them can be read, False otherwise
    """
    return _is_loadable("arrays", db_path, table_name, verbose)


def is_blobs_loadable(
    db_path: str, table_name: str = None, verbose: bool = False
) -> bool:
    """Check that every object of ``save_blob`` can be decoded (pickles are not unpickled)

    Parameters
    ----------
    db_path : str
        Path to database file, opened read-only
    table_name : str, optional
        Specific table to test. If None, tests all tables
    verbose : bool, default False
        Log what cannot be read

    Returns
    -------
    bool
        True if all of them can be read, False otherwise
    """
    return _is_loadable("blobs", db_path, table_name, verbose)


def batch_health_check(
    db_paths: List[str], verbose: bool = False, fix_issues: bool = False
) -> Dict[str, Dict[str, Any]]:
    """
    Run health check on multiple databases

    Parameters
    ----------
    db_paths : list of str
        List of database paths
    verbose : bool, default False
        Print results for each database
    fix_issues : bool, default False
        Attempt to fix issues

    Returns
    -------
    dict
        Results for each database
    """
    results = {}

    log.info(f"Running health check on {len(db_paths)} databases...")

    for db_path in db_paths:
        if verbose:
            log.info(f"\nChecking: {db_path}")

        results[db_path] = check_health(
            db_path=db_path, verbose=verbose, fix_issues=fix_issues
        )

    # Summary
    healthy = sum(1 for r in results.values() if r.get("status") == "HEALTHY")
    issues = sum(1 for r in results.values() if r.get("status") == "ISSUES_FOUND")
    critical = sum(1 for r in results.values() if r.get("status") == "CRITICAL")

    incomplete = sum(1 for r in results.values() if "status" not in r)

    log.info(f"\nBatch Health Check Summary:")
    log.info(f"  Healthy: {healthy}")
    log.info(f"  Issues: {issues}")
    log.info(f"  Critical: {critical}")
    log.info(f"  Incomplete: {incomplete}")

    return results

# EOF
