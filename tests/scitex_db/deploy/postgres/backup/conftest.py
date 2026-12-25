"""A real PostgreSQL server with real copies of it, for the restore tests.

One throwaway server on a socket, no network address. Its dumps are made by
dump-primary.sh and its full copy by basebackup-primary.sh, so what is restored is what
those jobs really leave behind. All "hosts" are this machine: SCITEX_PG_RSH and
SCITEX_DB_RESTORE_RSH point to a stand-in with ssh's calling convention (HOST CMD...).
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

BACKUP = Path(__file__).resolve().parents[5] / "src/scitex_db/deploy/postgres/backup"
RSH = """#!/bin/sh
shift
cd "{home}" || exit 255
exec sh -c "$*"
"""
#: The first role makes everything and may then no longer sign in, as on a server that
#: was made with a personal name. Its grants still carry that name.
SETUP = """
create role app_owner nologin;
create role reader login;
grant app_owner to reader;
create role second_admin superuser login;
create database app;
create database slow;
"""
APP = """
create table notes (n int);
insert into notes select generate_series(1, 1000);
create schema "Odd name";
create table "Odd name"."Tags" (n int);
insert into "Odd name"."Tags" select generate_series(1, 5);
create unlogged table scratch (n int);
"""


def _bin_dir() -> Path | None:
    found = sorted(Path("/usr/lib/postgresql").glob("*/bin/initdb"))
    if not found and shutil.which("initdb"):
        return Path(shutil.which("initdb")).resolve().parent
    return found[-1].parent if found else None


@pytest.fixture(scope="session")
def copied_server():
    """The server, its copies, and the settings that lead the scripts to them."""
    bin_dir = _bin_dir()
    if bin_dir is None or not shutil.which("rsync") or os.geteuid() == 0:
        pytest.skip("needs the PostgreSQL server programs, rsync and a normal user")
    # Not pytest's own folder: the path of a socket has at most 107 characters.
    top = Path(tempfile.mkdtemp(prefix="sdb-", dir="/tmp"))
    home, data = top / "home", top / "data"
    (home / "wal").mkdir(parents=True)
    rsh = top / "rsh"
    rsh.write_text(RSH.format(home=home))
    rsh.chmod(0o755)

    def sql(text: str, db: str = "postgres", user: str = "second_admin") -> str:
        client = [bin_dir / "psql", "-X", "-qAt", "-v", "ON_ERROR_STOP=1", "-h", top]
        done = subprocess.run(
            [*client, "-U", user, "-d", db],
            input=text,
            check=True,
            capture_output=True,
            text=True,
        )
        return done.stdout.strip()

    subprocess.run(
        [bin_dir / "initdb", "-D", data, "-U", "first_owner", "-A", "trust"],
        check=True,
        capture_output=True,
    )
    with open(data / "postgresql.conf", "a") as conf:
        conf.write(
            f"listen_addresses=''\nunix_socket_directories='{top}'\nfsync=off\n"
            f"archive_mode=on\narchive_command='cp %p {home}/wal/%f'\n"
            # Else the checkpoint before the full copy is spread over minutes.
            "max_connections=40\ncheckpoint_completion_target=0\n"
        )
    server = [bin_dir / "pg_ctl", "-D", data, "-w", "-l", top / "log"]
    subprocess.run([*server, "start"], check=True, capture_output=True)
    try:
        sql(SETUP, user="first_owner")
        sql("alter role first_owner nologin")
        sql(APP, db="app")
        # Restoring this one takes four seconds: the view is filled anew.
        sql("create materialized view v as select pg_sleep(4)::text as n", db="slow")
        jobs = {
            "SCITEX_PG_EXEC": f"env PATH={bin_dir}:/usr/bin:/bin",
            "SCITEX_PG_PORT": "5432",
            "SCITEX_PG_RSH": str(rsh),
            "SCITEX_PG_OFFSITE_HOST": "far",
            "SCITEX_PG_DUMP_HOST": str(top),
            "SCITEX_PG_DUMP_USER": "second_admin",
            "SCITEX_PG_DUMP_DBS": "app slow",
            "SCITEX_PG_DUMP_DIR": str(top / "near-dumps"),
            "SCITEX_PG_OFFSITE_DUMP_PATH": "dumps",
            "SCITEX_PG_BASE_HOST": str(top),
            "SCITEX_PG_BASE_USER": "second_admin",
            "SCITEX_PG_BASE_DIR": str(top / "near-base"),
            "SCITEX_PG_OFFSITE_BASE_PATH": "basebackups",
        }
        (home / "jobs.env").write_text(
            "".join(f'{name}="{value}"\n' for name, value in jobs.items())
        )
        for script in ("dump-primary.sh", "basebackup-primary.sh"):
            subprocess.run(
                ["bash", BACKUP / script],
                env={**os.environ, **jobs},
                check=True,
                capture_output=True,
            )
        # A change before the moment, and two after it that must not come back.
        time.sleep(1.1)
        sql("insert into notes values (-1)", db="app")
        time.sleep(0.2)
        moment = sql("select now()")
        time.sleep(0.2)
        sql("delete from notes", db="app")
        segment = sql("select pg_walfile_name(pg_current_wal_lsn())")
        sql("select pg_switch_wal()")
        for _ in range(100):
            if (home / "wal" / segment).exists():
                break
            time.sleep(0.2)
        # The living database is whole again; this is not in the archive.
        sql("insert into notes select generate_series(1, 1000)", db="app")
        yield SimpleNamespace(
            home=home,
            moment=moment,
            settings={
                "SCITEX_DB_RESTORE_COPIES_HOST": "copies-host",
                "SCITEX_DB_RESTORE_SOURCE_HOST": "source-host",
                "SCITEX_DB_RESTORE_HOST": "spare-host",
                "SCITEX_DB_RESTORE_RSH": str(rsh),
                "SCITEX_DB_RESTORE_PG_BIN": str(bin_dir),
                "SCITEX_DB_RESTORE_SETS": "main:dumps:app:jobs.env",
                "SCITEX_DB_RESTORE_MIN_FREE_GB": "0",
                "SCITEX_DB_RESTORE_STOP_FREE_GB": "0",
                "SCITEX_DB_RESTORE_MINUTE_MIN_FREE_GB": "0",
                "SCITEX_DB_RESTORE_LIMIT_S": "300",
                "SCITEX_DB_RESTORE_BASE_PATH": "basebackups",
                "SCITEX_DB_RESTORE_WAL_PATH": "wal",
                "SCITEX_DB_RESTORE_ROLE": "reader",
                "SCITEX_DB_RESTORE_FULL_COPY_CHECK": (
                    "set -a; . ./jobs.env; set +a; "
                    f"bash '{BACKUP}/basebackup-primary.sh' --check-age"
                ),
            },
        )
    finally:
        subprocess.run([*server, "-m", "immediate", "stop"], capture_output=True)
        shutil.rmtree(top, ignore_errors=True)


@pytest.fixture(scope="session")
def restore_job(copied_server):
    """Run one of the scripts in a folder of its own; returns what it said and left."""
    tops = []

    def run(script: str, *args: str, without: str = "", **settings: str):
        top = Path(tempfile.mkdtemp(prefix="sdb-run-", dir="/tmp"))
        tops.append(top)
        env = {
            **os.environ,
            **copied_server.settings,
            "SCITEX_DB_RESTORE_FOLDER": str(top / "work"),
            "SCITEX_DB_RESTORE_STATE": str(top / "state.json"),
            "SCITEX_DB_ALARM_COMMAND": (
                f'(echo "$SCITEX_DB_ALARM_SUBJECT"; cat) >> {top}/alarm'
            ),
            **settings,
        }
        env.pop(without, None)
        program = sys.executable if script.endswith(".py") else "bash"
        done = subprocess.run(
            [program, str(BACKUP / script), *args],
            env=env,
            capture_output=True,
            text=True,
        )
        alarm, work = top / "alarm", top / "work"
        return SimpleNamespace(
            code=done.returncode,
            said=done.stdout + done.stderr,
            alarm=alarm.read_text() if alarm.exists() else "",
            left=[p.name for p in work.iterdir()] if work.exists() else [],
        )

    yield run
    for top in tops:
        shutil.rmtree(top, ignore_errors=True)
