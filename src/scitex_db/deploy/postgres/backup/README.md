# Primary WAL offsite lane

## The hole this closes

Measured 2026-08-27 on db-primary (the fleet primary): archiver healthy,
208 segments archived — every one of them on the same disk as the database
they exist to protect. `archive_command` copies to a local directory and
nothing shipped it anywhere. One disk failure loses the database AND its
recovery chain together. (Standing card:
`pg-live-primary-wal-has-no-offsite-copy-20260826`.)

## What it is

- `wal-sync-primary.sh` ports db-replica-4's production `wal_sync.sh` verdict
  rules. Its header records the audits that paid for them. Archiver health is
  checked first, and a failure fails the unit. Zero segments with archiving on
  is an emergency. Staleness and timeline are gated, because `failed=0`
  forever is also what a disabled archiver looks like.
  Hardened after the 2026-11-24/25 outage:
  - **Offsite is confirmed by content, not by name.** A file counts as
    offsite only when the far side has the same size AND the same SHA-256.
    Each file is hashed once per side (at most `SCITEX_PG_VERIFY_MAX` per
    run), and the match is recorded in `$SCITEX_PG_STATE_DIR/verified.tsv`.
    Files about to be pruned are hashed again on both sides just before
    deletion.
  - **No pruning on a bad run.** Any alert in a run means nothing is deleted
    that run: archiver unhealthy, database unreachable, push failed, a
    truncated segment, or a conflict.
  - **The push never overwrites.** It uses `rsync --ignore-existing`. A far
    side file that differs from the local one is a CONFLICT. The run alerts,
    keeps both (the local copy is uploaded beside it as
    `NAME.conflict-<sha12>`), and prunes neither.
  - **A segment whose size is not 16 MiB is a truncated copy.** The run
    alerts, does not push it, and does not prune it.
  - **Every alert exits non-zero.** `--dry-run` measures and verifies but
    changes nothing.
- `archiver_status.sh` is the `SCITEX_PG_ARCHIVER_STATUS` command on db-primary.
  It prints the primary's archiver state as `key=value` lines through
  `docker exec … psql`. When psql cannot connect, every value is empty, and
  wal-sync reports that as the database being down. It ran untracked on
  db-primary from 2026-08-28 and is tracked here verbatim since 2026-11-25.
- `scitex-pg-wal-sync.{service,timer}` — user units, every 15 minutes.
- `wal-sync.env.example` — per-host values. Nothing is baked in; the
  script refuses to run without its declarations (`:?`).

## Installing (db-primary)

    mkdir -p ~/.scitex/pg/bin ~/.scitex/pg/logs
    cp -f wal-sync-primary.sh ~/.scitex/pg/bin/
    cp -f wal-sync.env.example ~/.scitex/pg/wal-sync.env   # edit
    cp -f scitex-pg-wal-sync.{service,timer} ~/.config/systemd/user/
    systemctl --user daemon-reload
    systemctl --user enable --now scitex-pg-wal-sync.timer

## Verifying — checks that can fail

    # load the env file the way systemd's EnvironmentFile= does (values are unquoted)
    while IFS= read -r l; do case "$l" in ''|'#'*) ;; *) export "$l" ;; esac; done < ~/.scitex/pg/wal-sync.env
    ~/.scitex/pg/bin/wal-sync-primary.sh --dry-run; echo rc=$?   # changes nothing
    systemctl --user start scitex-pg-wal-sync.service; echo rc=$?
    tail ~/.scitex/pg/logs/wal-sync.log
    ssh -i ~/.ssh/id_backup offsite-host 'ls pg-backups/primary/wal-archive | wc -l'

The far-side count must match the local archive. The unit exits non-zero on
a broken archiver, a failed push, or an unreadable archive dir — an
unreadable dir and an empty dir both read as 0, so the script distinguishes
them explicitly (that exact confusion produced a false "files: 0" reading
during the survey that led to this file).

## Dumping more clusters: `scitex-pg-dump@NAME`

`dump-primary.sh` is not tied to the fleet primary: everything it touches is
declared in its env file. `SCITEX_PG_EXEC` is the prefix that puts the client
next to the server, so a cluster in a container is dumped with the same script
by setting it to `docker exec -u <postgres uid> <container>`, plus
`SCITEX_PG_DUMP_USER`, `SCITEX_PG_DUMP_HOST` and `SCITEX_PG_PORT` as the
cluster sees them from inside. The client then has the server's own major
version, and no password crosses the command line when the container's
`pg_hba.conf` trusts its loopback (the official image's default).

The template pair runs one more cluster without touching the primary's units:

| File | Per instance |
|---|---|
| `scitex-pg-dump@.service` | env `~/.scitex/pg/dump-NAME.env`, log `~/.scitex/pg/logs/dump-NAME.log`, same script, same 900 s bound, same `OnFailure=` alert |
| `scitex-pg-dump@.timer` | **no default schedule**: a drop-in `scitex-pg-dump@NAME.timer.d/schedule.conf` states `OnCalendar=` (in UTC). Without it systemd refuses the timer. |

Each instance needs its own `SCITEX_PG_DUMP_DIR` and
`SCITEX_PG_OFFSITE_DUMP_PATH`: the script prunes and pushes its whole dump
directory.

    cp -f scitex-pg-dump@.service scitex-pg-dump@.timer ~/.config/systemd/user/
    install -m 600 /dev/stdin ~/.scitex/pg/dump-NAME.env <<'EOF'   # values quoted, as in dump.env
    ...
    EOF
    mkdir -p ~/.config/systemd/user/scitex-pg-dump@NAME.timer.d
    printf '[Timer]\nOnCalendar=*-*-* HH:MM:00 UTC\n' \
      > ~/.config/systemd/user/scitex-pg-dump@NAME.timer.d/schedule.conf
    systemctl --user daemon-reload
    systemctl --user start scitex-pg-dump@NAME.service      # first run by hand
    tail ~/.scitex/pg/logs/dump-NAME.log                     # CONFIRMED offsite: ... per database
    systemctl --user enable --now scitex-pg-dump@NAME.timer

### Readability gate and checksums (`SCITEX_PG_DUMP_VERIFY=1`)

A dump that exists and is non-empty can still be cut short. With
`SCITEX_PG_DUMP_VERIFY=1` each dump must be listable by `pg_restore --list`
(read on stdin through `SCITEX_PG_EXEC`, so a `docker exec` prefix needs `-i`)
and at least `SCITEX_PG_DUMP_MIN_BYTES` long; otherwise it is removed and the
run fails, so an unreadable file is never shipped and counted as a backup.
Every dump gets a `NAME.dump.sha256` beside it (relative name), shipped with
it, so a restore anywhere can run `sha256sum -c NAME.dump.sha256`.

### Instance `tenant-store` (a second cluster with one namespace per tenant)

The tenant store is its own cluster (container `my-tenant-store`): tenant
namespaces, RLS policies and tenant logins are not in the hub dump. Use
`dump.env.tenant-store.example` (own dump dir and offsite path, verify on)
with a schedule drop-in, e.g. `OnCalendar=*-*-* 04:50,16:50:00 UTC`, five
minutes after the hub instance. Its globals file is what rebuilds the roles.

The alert wiring is checked without side effects by starting an instance that
has no env file: systemd fails it before the script runs, and the `OnFailure=`
record lands in `~/.scitex/pg/logs/alerts.log`.

    systemctl --user start scitex-pg-dump@NAME-failtest.service   # fails on purpose
    tail -3 ~/.scitex/pg/logs/alerts.log
    systemctl --user reset-failed scitex-pg-dump@NAME-failtest.service

## Weekly full copy (`basebackup-primary.sh`)

Archived WAL can only be replayed from a full physical copy (base backup), and
the logical dumps are no substitute for one. The older the copy, the longer the
chain of WAL that must be whole. `scitex-pg-basebackup.timer` makes one a week.

- The copy carries the WAL that makes it consistent, so it also starts without
  the archive.
- It counts only when it can be read to its end, contains `backup_manifest` and
  `global/pg_control`, and has the same SHA-256 offsite.
- Older copies go only after a new one is confirmed. `SCITEX_PG_BASE_KEEP` stay
  offsite, one stays locally. Files with other names are never touched.
- `basebackup-primary.sh --check-age` exits 1 when the newest offsite copy is
  missing or `SCITEX_PG_BASE_MAX_AGE_DAYS` old. Run it daily: a timer that never
  fires cannot report itself.

Install:

    cp -f basebackup-primary.sh ~/.scitex/pg/bin/
    cp -f basebackup.env.example ~/.scitex/pg/basebackup.env   # edit
    cp -f scitex-pg-basebackup.{service,timer} ~/.config/systemd/user/
    systemctl --user daemon-reload
    systemctl --user start scitex-pg-basebackup.service    # one run by hand first
    systemctl --user enable --now scitex-pg-basebackup.timer

## Restore tests: the dumps every week, a minute on demand

A copy that was never restored is a hope. Both tests run on a spare host, so
three hosts take part: the one of the database, the one with the copies, and the
one that restores. Every name, path and role comes from
`~/.scitex/pg/restore-check.env` (`restore-check.env.example`); a missing one
stops the script with a sentence that names it.

| File | What |
|---|---|
| `restore_check.py run` | takes the newest dump of each database, checks its SHA-256, restores it into a throwaway server, counts tables and rows against the living database, deletes everything |
| `restore_check.py watch` | alarm when no run succeeded for 8 days, or when `basebackup-primary.sh --check-age` says the weekly full copy is missing or old |
| `restore-to-minute.sh MOMENT` | full copy plus archived WAL up to a minute, counts each database, deletes everything; `start-restore-to-minute.sh` starts it from another host |
| `restore_check_{around,inside,left}.sh` | the parts `restore_check.py` sends to the restoring host; not started by hand |
| `scitex-pg-restore-check.{service,timer}` | `run`, Sundays 05:30 JST, after the full copy at 04:45 |
| `scitex-pg-restore-watch.{service,timer}` | `watch`, daily 08:40 JST |
| `scitex-pg-restore-check-failed.service` | alarm when the run itself dies |

**Name the time zone in every timer** (`OnCalendar=Sat *-*-* 20:30:00 UTC`). A
bare time means the zone of the host, and the test then runs before the copy it
is meant to follow.

- `run` fails when a copy is missing or older than 30 hours, its checksum
  differs, the restore reports an error, a table does not come back, a table with
  100 rows or more comes back empty, fewer than 80 % of today's rows come back,
  the file with the roles is missing or has errors, there is too little room, or
  something of a run is left on the restoring host.
- **A copy without its checksum file is skipped and named**, dumps and full
  copies alike: the sum is written last, so such a copy may be half-written.
- The alarm goes to `SCITEX_DB_ALARM_COMMAND`, a shell command. It gets the text
  on standard input and the subject in `SCITEX_DB_ALARM_SUBJECT`.
  `SCITEX_DB_ALARM_KEY` is the same for the same fact, for a command that holds
  back repetitions. Good runs send nothing.
- Exit codes of `restore_check.py`: 0 good, 3 a check failed and the alarm was
  raised, anything else means it could not work.

### The copies hold user data

They lie on the restoring host only while a test works, in a folder of mode 0700,
in a server without a network address. Each script removes them on every way out.
A shell around the weekly test ends it after `SCITEX_DB_RESTORE_LIMIT_S` seconds
per database and removes the folder even when the cleanup hangs, and a connection
of its own looks afterwards for folders, processes and mounts. What a power cut
leaves is removed by the next run once it is 4 hours old. Do not run both tests at
the same time: the weekly one would report the folder of the other as left over.

### Install the weekly test

On a host that is up at that hour and reaches the other two with ssh. The
restoring host must reach the one with the copies by the same name.

    mkdir -p ~/.scitex/pg/bin ~/.scitex/pg/logs
    python3 -m venv ~/.scitex/pg/venv && ~/.scitex/pg/venv/bin/pip install 'scitex-logging>=0.2.3'
    cp -f restore_check.py restore_check_{around,inside,left}.sh ~/.scitex/pg/bin/
    cp -f restore-to-minute.sh start-restore-to-minute.sh ~/.scitex/pg/bin/
    install -m 600 restore-check.env.example ~/.scitex/pg/restore-check.env   # edit
    cp -f scitex-pg-restore-check{.service,.timer,-failed.service} ~/.config/systemd/user/
    cp -f scitex-pg-restore-watch.{service,timer} scitex-pg-backup-alert@.service ~/.config/systemd/user/
    systemctl --user daemon-reload
    systemctl --user start scitex-pg-restore-check-failed.service   # does the alarm arrive?
    systemctl --user start scitex-pg-restore-check.service          # one run by hand
    tail ~/.scitex/pg/logs/restore-check.log
    systemctl --user start scitex-pg-restore-watch.service
    systemctl --user enable --now scitex-pg-restore-check.timer scitex-pg-restore-watch.timer

The env file of the dump job must name its role (`SCITEX_PG_DUMP_USER`): the test
counts the living database with the access of that job and assumes no name.

### Restore to a minute

    set -a; . ~/.scitex/pg/restore-check.env; set +a
    ~/.scitex/pg/bin/start-restore-to-minute.sh '2030-01-31 09:45:00+00'

The moment needs its time zone. It must lie after the end of a full copy and
before the last archived change; the newest full copy from before it is taken.
PostgreSQL must have the major version of the source.

### When it is a real emergency

The tests delete what they restore. For a server that is to stay, do the same
steps by hand and mind these differences.

From the **dumps**:

1. Create the new server with the source's FIRST role as superuser:
   `initdb -U FIRST_ROLE`. It is often not `postgres`. On a living source,
   `select rolname from pg_roles where oid = 10` shows it; write it down now, with
   your other emergency notes. Without the source, the `GRANTED BY` clauses in
   `globals-*.sql` show it. Role memberships are granted in its name, and a server
   created with another first role refuses every one of them.
2. **Before** loading `globals-*.sql`, create another superuser that may sign in.
   The file carries the attributes and passwords of the source. If the first role
   may not sign in there, it can no longer sign in here either, and you are locked
   out of the new server. The weekly test does the same with a role of its own.
3. Load `globals-*.sql` as that second superuser. One error "already exists" for
   the first role is expected. Then `createdb -T template0` and `pg_restore` for
   each database. Remove the second superuser only when an administrator of the
   source has signed in.

From the **full copy and the WAL**, the roles come back with the files, and
nobody is created:

1. Unpack the copy into an empty folder (mode 0700) and run `pg_verifybackup -n`.
2. Set `restore_command`, `recovery_target_time` and `recovery_target_action`,
   create `recovery.signal`, start the server. Keep `archive_mode=off` and the
   address closed until you have looked: the copied settings name the archive and
   the addresses of the old server, and two servers must not write one archive.
3. With `recovery_target_action=pause` the server waits, read-only. Look whether
   the moment is the right one, then `select pg_wal_replay_resume()` ends the
   recovery. From there it is a new timeline: archive it to a new folder, and
   make a full copy at once.

## Trust prerequisites, stated rather than assumed

- db-primary → offsite-host ssh as `id_backup` (authorized 2026-08-27; the alias without
  `-i` selects a different identity and is DENIED — hence the explicit key).
- sudo on db-primary (the archive dir is uid-70-owned, mode 700).

### How long copies stay on the second machine (`SCITEX_PG_OFFSITE_KEEP_DAYS`)

Unset, they stay for ever. With `SCITEX_PG_OFFSITE_KEEP_DAYS=89` a run removes there what this
instance wrote more than 89 days ago, by the time in the file's name, and only after this run's own
dumps are confirmed over there. Look first; this changes nothing:

    SCITEX_PG_OFFSITE_KEEP_DAYS=89 dump-primary.sh --offsite-dry-run

`scitex-pg-dump@.service` sets `UMask=0077`: a dump holds user data and the globals file password
hashes, and `rsync -a` carries the mode to the second machine.
