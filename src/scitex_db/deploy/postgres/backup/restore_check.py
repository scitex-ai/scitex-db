#!/usr/bin/env python3
# stx-allow-file: STX-S001, STX-S002, STX-S005  (reason: an operations job, no research output)
"""Restore the newest EXISTING dumps of the databases, count, and delete it all again.

    restore_check.py run [--only SET]   restore, compare, record, raise the alarm when it fails
    restore_check.py watch              alarm when no run succeeded lately, or the full copy is old
    restore_check.py crashed            alarm that the run itself died (systemd OnFailure=)

It makes no dump: the copy on the second host is what would save us, so that one is
tested. Nothing is written on the hosts of the databases or of the copies. The throwaway
server listens on no network address, only on a socket in its own folder, which is
removed on every way out. Only counts leave the hosts, never contents of rows.

The counts of the source come through the very access the dump job uses (its env file on
that host): what a dump may read, this may count.

Everything host-specific arrives from the environment, see restore-check.env.example.
Exit codes: 0 good, 3 a check failed and the alarm was raised, 2 it could not work at all.
"""

from __future__ import annotations

import argparse
import base64
import json
import os
import re
import shlex
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import NamedTuple

import scitex_logging

OUT = scitex_logging.getPlainConsole(__name__)
#: Exit code for "a check failed and the alarm was raised". Not 1: that is also what
#: Python ends with when this file cannot even be loaded, which nobody would be told.
ALARMED = 3

#: What has no default, and what it means.
NEEDED = {
    "SCITEX_DB_RESTORE_COPIES_HOST": "ssh name of the host that keeps the copies",
    "SCITEX_DB_RESTORE_SOURCE_HOST": "ssh name of the host of the living database",
    "SCITEX_DB_RESTORE_HOST": "ssh name of the host that restores",
    "SCITEX_DB_RESTORE_FOLDER": "an absolute folder on that host, used for nothing else",
    "SCITEX_DB_RESTORE_PG_BIN": "folder of the PostgreSQL programs there (inside the image, if one is set)",
    "SCITEX_DB_RESTORE_SETS": "NAME:FOLDER_OF_COPIES:DB[,DB]:DUMP_ENV_FILE, several separated by spaces",
    "SCITEX_DB_RESTORE_FULL_COPY_CHECK": "command on the source host that ends with 0 while the full copy is recent, or: none",
    "SCITEX_DB_ALARM_COMMAND": "shell command that reports an alarm; it gets the text on standard input",
}
NEEDED_BY = {
    "run": [n for n in NEEDED if n != "SCITEX_DB_RESTORE_FULL_COPY_CHECK"],
    "watch": [
        "SCITEX_DB_RESTORE_SOURCE_HOST",
        "SCITEX_DB_RESTORE_FULL_COPY_CHECK",
        "SCITEX_DB_ALARM_COMMAND",
    ],
    "crashed": ["SCITEX_DB_ALARM_COMMAND"],
}
OPTIONAL = {
    # An Apptainer image on the restoring host; empty: the host's own programs.
    "SCITEX_DB_RESTORE_IMAGE": "",
    "SCITEX_DB_RESTORE_RSH": "ssh -o BatchMode=yes -o ConnectTimeout=15",
    "SCITEX_DB_RESTORE_STATE": "~/.scitex/pg/restore-check.json",
}
NUMBERS = {
    # Between a dump and this run, for a database that is dumped once a day.
    "SCITEX_DB_RESTORE_MAX_AGE_H": 30,
    "SCITEX_DB_RESTORE_MAX_SILENCE_DAYS": 8,
    # The source goes on living: it may have more rows, and a cleaned table fewer.
    "SCITEX_DB_RESTORE_MIN_ROWS_PERCENT": 80,
    "SCITEX_DB_RESTORE_MIN_FREE_GB": 8,
    "SCITEX_DB_RESTORE_STOP_FREE_GB": 5,
    # Seconds for one database, from the first byte to the last; then it is ended from outside.
    "SCITEX_DB_RESTORE_LIMIT_S": 2400,
    # Larger tables are not counted on the living database: its own estimate is
    # taken (pg_class.reltuples). 0 counts every table.
    "SCITEX_DB_RESTORE_COUNT_MAX_MB": 0,
}

COUNT = """set row_security = off;
select table_schema || '.' || table_name || '|' || case
  when MAX_MB > 0 and pg_relation_size(c.oid) > MAX_MB * 1048576::bigint and c.reltuples >= 0
  then '~' || c.reltuples::bigint
  else (xpath('/row/c/text()', query_to_xml(format('select count(*) as c from %I.%I',
    table_schema, table_name), false, true, '')))[1]::text end
from information_schema.tables
join pg_namespace n on n.nspname = table_schema
join pg_class c on c.relnamespace = n.oid and c.relname = table_name
where table_type = 'BASE TABLE' and table_schema not in ('pg_catalog', 'information_schema') order by 1"""
ROLES = "select count(*) from pg_roles where rolname !~ '^pg_' and rolname <> 'restore_check'"
#: The role a server was made with. Memberships of the others are granted in its name,
#: so a server made with another first role refuses them.
FIRST_ROLE = "select rolname from pg_roles where oid = 10"


class Failed(Exception):
    """The check did not pass; the text goes into the alarm."""


class BadSetting(Exception):
    """A setting is missing or cannot be read; nothing was started."""


class DumpSet(NamedTuple):
    """The dumps of one server: where they lie, and how the dump job signs in."""

    folder: str
    dbs: list[str]
    env: str


def setting(name: str) -> str:
    value = os.environ.get(name, "").strip() or OPTIONAL.get(name, "")
    if not value and name in NEEDED:
        raise BadSetting(f"{name} is not set: {NEEDED[name]}")
    return value


def number(name: str) -> float:
    text = os.environ.get(name, "").strip()
    try:
        return float(text) if text else NUMBERS[name]
    except ValueError:
        raise BadSetting(f"{name} is not a number: {text}") from None


def dump_sets() -> dict[str, DumpSet]:
    sets = {}
    for word in setting("SCITEX_DB_RESTORE_SETS").split():
        parts = word.split(":")
        if len(parts) != 4 or not all(parts):
            raise BadSetting(
                f"SCITEX_DB_RESTORE_SETS: cannot read '{word}', "
                f"wanted {NEEDED['SCITEX_DB_RESTORE_SETS']}"
            )
        name, folder, dbs, env = parts
        sets[name] = DumpSet(folder, dbs.split(","), env)
    return sets


def check_settings(what: str) -> None:
    """Stop before anything is started, not in the middle of it."""
    for name in NEEDED_BY[what]:
        setting(name)
    for name in NUMBERS:
        number(name)
    if what == "run":
        dump_sets()
        if not setting("SCITEX_DB_RESTORE_FOLDER").startswith("/"):
            raise BadSetting("SCITEX_DB_RESTORE_FOLDER must be an absolute path")


def shell_text(name: str) -> str:
    return (Path(__file__).resolve().parent / name).read_text()


def ssh(host: str, script: str, *, timeout: float = 900, far: str = "bash -s") -> str:
    done = subprocess.run(
        [*shlex.split(setting("SCITEX_DB_RESTORE_RSH")), host, far],
        input=script,
        capture_output=True,
        text=True,
        timeout=timeout,
        check=False,
    )
    if done.returncode:
        raise Failed(
            f"{host}: exit {done.returncode}: {done.stderr.strip()[-300:] or done.stdout.strip()[-300:]}"
        )
    return done.stdout


def newest(folder: str, db: str) -> tuple[str, float, list[str]]:
    """The newest whole copy on the second host, its age in hours by its name, and the
    names of newer ones that have no checksum beside them: the sum is written last, so
    those are half-written.
    """
    host = setting("SCITEX_DB_RESTORE_COPIES_HOST")
    names = ssh(host, f"ls {shlex.quote(folder)}").split()
    stamps = sorted(
        m[1]
        for m in (
            re.fullmatch(rf"{re.escape(db)}-(\d{{8}}T\d{{6}}Z)\.dump", n) for n in names
        )
        if m
    )
    whole = [s for s in stamps if f"{db}-{s}.dump.sha256" in names]
    skipped = [f"{db}-{s}.dump" for s in stamps if not whole or s > whole[-1]]
    if not whole:
        without = f"; without one: {', '.join(skipped[-3:])}" if skipped else ""
        raise Failed(f"no copy with a checksum file on {host}{without}")
    made = datetime.strptime(whole[-1], "%Y%m%dT%H%M%SZ").replace(tzinfo=timezone.utc)
    age = (datetime.now(timezone.utc) - made).total_seconds() / 3600
    return whole[-1], age, skipped


def ask_source(env: str, db: str, questions: dict[str, str]) -> str:
    """Answers of the living database, each after its mark, with the seconds it took."""
    lines = []
    for mark, sql in questions.items():
        lines.append(
            f"echo {mark}; start=$(date +%s)\n"
            '$SCITEX_PG_EXEC psql -X -q -At -v ON_ERROR_STOP=1 -h "${SCITEX_PG_DUMP_HOST:-127.0.0.1}" '
            '-p "${SCITEX_PG_PORT:-55432}" -U "$SCITEX_PG_DUMP_USER" '
            f'-d {shlex.quote(db)} -c "$(echo {base64.b64encode(sql.encode()).decode()} | base64 -d)" </dev/null\n'
            f"echo @took {mark} $(($(date +%s) - start))\n"
        )
    # A path without a leading slash starts at the home folder, where ssh begins.
    file = shlex.quote(env if env.startswith("/") else f"./{env}")
    return ssh(
        setting("SCITEX_DB_RESTORE_SOURCE_HOST"),
        "set -eu; PATH=$PATH:/usr/local/bin; renice -n 15 $$ >/dev/null\n"
        f". {file}\n"
        ': "${SCITEX_PG_EXEC?is not set in the env file of the dump job}"\n'
        ': "${SCITEX_PG_DUMP_USER:?is not set in the env file of the dump job}"\n'
        + "".join(lines),
    )


def source_counts(env: str, db: str) -> tuple[dict[str, int], int, set[str], int]:
    """Counts of the living database, read as the dump job reads it, at low priority.

    Also which of them are only estimates, and the seconds the counting took there.
    """
    largest = str(int(number("SCITEX_DB_RESTORE_COUNT_MAX_MB")))
    out = ask_source(
        env, db, {"@tables": COUNT.replace("MAX_MB", largest), "@roles": ROLES}
    )
    tables, roles = parse(out)
    guessed = {
        line.rpartition("|")[0]
        for line in out.splitlines()
        if re.search(r"\|~\d+$", line)
    }
    took = int(re.search(r"^@took @tables (\d+)$", out, re.M)[1])
    return tables, roles, guessed, took


def parse(out: str) -> tuple[dict[str, int], int]:
    tables, roles, part = {}, 0, ""
    for line in out.splitlines():
        if line.startswith("@"):
            part = line
        elif part == "@tables" and "|" in line:
            name, _, count = line.rpartition("|")
            tables[name] = int(count.lstrip("~"))
        elif part == "@roles" and line.strip().isdigit():
            roles = int(line)
    return tables, roles


def around(folder: str, limit: int, grace: int = 30) -> str:
    """The command for the restoring host; it reads the script to run inside from stdin."""
    head = f"FOLDER={shlex.quote(folder)} LIMIT={limit} GRACE={grace}\n"
    return f"bash -c {shlex.quote(head + shell_text('restore_check_around.sh'))}"


def restore(folder: str, db: str, stamp: str, superuser: str) -> str:
    values = {
        "SUPERUSER": superuser,
        "DB": db,
        "STAMP": stamp,
        "COPIES_HOST": setting("SCITEX_DB_RESTORE_COPIES_HOST"),
        "COPIES": folder,
        "RSH": setting("SCITEX_DB_RESTORE_RSH"),
        "IMAGE": setting("SCITEX_DB_RESTORE_IMAGE"),
        "BIN": setting("SCITEX_DB_RESTORE_PG_BIN"),
        "MIN_FREE_GB": str(int(number("SCITEX_DB_RESTORE_MIN_FREE_GB"))),
        "STOP_FREE_GB": str(int(number("SCITEX_DB_RESTORE_STOP_FREE_GB"))),
        "COUNT64": base64.b64encode(COUNT.replace("MAX_MB", "0").encode()).decode(),
        "ROLES64": base64.b64encode(ROLES.encode()).decode(),
    }
    head = "".join(f"{k}={shlex.quote(v)}\n" for k, v in values.items())
    limit = int(number("SCITEX_DB_RESTORE_LIMIT_S"))
    return ssh(
        setting("SCITEX_DB_RESTORE_HOST"),
        head + shell_text("restore_check_inside.sh"),
        timeout=limit + 120,
        far=around(setting("SCITEX_DB_RESTORE_FOLDER"), limit),
    )


def left() -> tuple[bool, str]:
    """What is still there of all runs, asked anew over ssh."""
    host = setting("SCITEX_DB_RESTORE_HOST")
    folder = shlex.quote(setting("SCITEX_DB_RESTORE_FOLDER"))
    out = ssh(host, f"FOLDER={folder}\n" + shell_text("restore_check_left.sh"))
    folders, processes, mounts, free = (int(n) for n in out.split())
    clean = not (folders or processes or mounts)
    return clean, (
        f"left on {host}: {'nothing' if clean else 'SOMETHING'} (folders {folders}, "
        f"processes {processes}, processes that see a mount of it {mounts}); {free} GB free"
    )


def check(dumps: DumpSet, db: str) -> tuple[bool, str]:
    stamp, age, skipped = newest(dumps.folder, db)
    first = ask_source(dumps.env, db, {"@first": FIRST_ROLE}).splitlines()[1]
    out = restore(dumps.folder, db, stamp, first)
    back, back_roles = parse(out)
    said = {}
    for line in out.splitlines():
        if line.startswith("@") and " " in line:
            key, _, value = line[1:].partition(" ")
            said.setdefault(key, []).append(value)
    now, now_roles, guessed, took = source_counts(dumps.env, db)
    # An estimate is good enough for the sum, not for "equal".
    both = (now.keys() & back.keys()) - guessed
    less = sum(back[t] > now[t] for t in both)
    more = sum(back[t] < now[t] for t in both)
    empty = sum(back[t] == 0 and now[t] >= 100 for t in now.keys() & back.keys())
    share = 100 * sum(back.values()) / max(1, sum(now.values()))
    errors = int(said["errors"][0])
    wrong = []
    if age > number("SCITEX_DB_RESTORE_MAX_AGE_H"):
        wrong.append(f"the newest copy is {age:.0f} hours old")
    if errors:
        wrong.append(
            f"{errors} errors while restoring: " + "; ".join(said.get("error", []))
        )
    if len(back) < int(said["listed"][0]):
        wrong.append(
            f"{len(back)} of the {said['listed'][0]} tables of the copy came back"
        )
    if empty:
        wrong.append(f"{empty} tables came back empty that have 100 rows or more")
    if share < number("SCITEX_DB_RESTORE_MIN_ROWS_PERCENT"):
        wrong.append(f"only {share:.0f}% of today's rows")
    if said["rolefile"][0] == "none":
        wrong.append("no file with the roles beside the copy")
    elif said["rolefile"][0].split()[1] != "0":
        wrong.append(f"{said['rolefile'][0].split()[1]} errors with the roles")
    size = int(said["bytes"][0].split()[0]) / 1e6
    text = (
        f"{db}: copy {stamp} ({age:.1f} h old, {size:.0f} MB, checksum ok), restored in "
        f"{said['seconds'][0]} s; tables {len(back)} (source now {len(now)}, not in the copy {len(now.keys() - back.keys())}, "
        f"gone since {len(back.keys() - now.keys())}); rows {sum(back.values())} of {sum(now.values())} now ({share:.1f}%), "
        f"tables equal {len(both) - less - more}, more now {more}, fewer now {less}, only estimated {len(guessed)}; counting the source took {took} s; roles {back_roles} (source {now_roles})"
    )
    if skipped:
        text += f"; skipped, newer but without a checksum file: {', '.join(skipped)}"
    return not wrong, text + ("" if not wrong else "\n   FAILED: " + "; ".join(wrong))


def alarm(subject: str, body: str, key: str) -> None:
    """Hand the text to the command of the setting. The key is the same for the same
    fact, so the command can hold back repetitions."""
    done = subprocess.run(
        setting("SCITEX_DB_ALARM_COMMAND"),
        shell=True,
        input=body + "\n",
        env={
            **os.environ,
            "SCITEX_DB_ALARM_SUBJECT": subject,
            "SCITEX_DB_ALARM_KEY": f"pg-restore-check:{key}",
        },
        text=True,
        timeout=100,
        check=False,
    )
    if done.returncode:
        raise RuntimeError(f"the alarm command ended with {done.returncode}")


def state_file() -> Path:
    return Path(setting("SCITEX_DB_RESTORE_STATE")).expanduser()


def last_success() -> float:
    state = state_file()
    return json.loads(state.read_text()).get("last_success", 0) if state.exists() else 0


def run(only: str | None, tell: bool) -> int:
    lines, good = [], True
    for name, dumps in dump_sets().items():
        if only and name != only:
            continue
        for db in dumps.dbs:
            try:
                ok, text = check(dumps, db)
            except (
                Failed,
                subprocess.TimeoutExpired,
                KeyError,
                IndexError,
                ValueError,
            ) as exc:
                ok, text = (
                    False,
                    f"{db}: NOT CHECKED: {type(exc).__name__}: {str(exc)[:300]}",
                )
            good &= ok
            lines.append(("ok   " if ok else "FAIL ") + text)
            OUT.emit(lines[-1])
    try:
        clean, text = left()
    except (Failed, subprocess.TimeoutExpired, ValueError) as exc:
        clean, text = False, f"what is left: NOT CHECKED: {str(exc)[:300]}"
    good &= clean
    lines.append(("ok   " if clean else "FAIL ") + text)
    OUT.emit(lines[-1])
    if not only:
        new = {"last_run": time.time(), "ok": good, "lines": lines}
        new["last_success"] = time.time() if good else last_success()
        state_file().parent.mkdir(parents=True, exist_ok=True)
        state_file().write_text(json.dumps(new, indent=2))
    if not good and tell:
        alarm(
            "[backup] A database copy did not pass its restore test",
            "\n\n".join(lines),
            "failed",
        )
    return 0 if good else ALARMED


def full_copy_is_recent() -> bool:
    """The age of the weekly full copy, by the check that belongs to that job."""
    command = setting("SCITEX_DB_RESTORE_FULL_COPY_CHECK")
    if command == "none":
        OUT.emit("the full copy is not watched")
        return True
    try:
        host = setting("SCITEX_DB_RESTORE_SOURCE_HOST")
        OUT.emit(f"ok: {ssh(host, command, timeout=60).strip()}")
        return True
    except (Failed, subprocess.TimeoutExpired) as exc:
        OUT.emit(f"FAIL full copy: {str(exc)[:500]}")
        alarm(
            "[backup] The weekly full copy of the database is missing or old",
            str(exc)[:500],
            "full-copy",
        )
        return False


def watch() -> int:
    recent = full_copy_is_recent()
    last = last_success()
    days = (time.time() - last) / 86400
    if days <= number("SCITEX_DB_RESTORE_MAX_SILENCE_DAYS"):
        OUT.emit(f"ok: last good restore {days:.1f} days ago")
        return 0 if recent else ALARMED
    since = f"{days:.0f} days ago" if last else "never"
    OUT.emit(f"FAIL last good restore: {since}")
    alarm(
        "[backup] No restore test has succeeded lately",
        f"Last good restore: {since}. See restore_check.py run.",
        "silent",
    )
    return ALARMED


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("what", choices=["run", "watch", "crashed"])
    parser.add_argument("--only", metavar="SET", help="one name of the sets")
    parser.add_argument("--no-alarm", action="store_true", help="for a run by hand")
    given = parser.parse_args()
    check_settings(given.what)
    if given.what == "watch":
        return watch()
    if given.what == "crashed":
        alarm(
            "[backup] The restore test itself stopped",
            "See: journalctl --user -u scitex-pg-restore-check, and its log file",
            "crashed",
        )
        return 0
    if given.only and given.only not in dump_sets():
        raise BadSetting(f"SCITEX_DB_RESTORE_SETS has no set named {given.only}")
    return run(given.only, tell=not given.no_alarm)


if __name__ == "__main__":
    try:
        sys.exit(main())
    except BadSetting as exc:
        OUT.emit(f"stopped: {exc}", stream=sys.stderr)
        sys.exit(2)
    except Exception as exc:  # noqa: BLE001 - told by the exit code, see ALARMED
        OUT.emit(f"stopped: {type(exc).__name__}: {str(exc)[:300]}", stream=sys.stderr)
        sys.exit(2)
