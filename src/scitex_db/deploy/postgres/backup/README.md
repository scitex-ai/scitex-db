# Primary WAL offsite lane

## The hole this closes

Measured 2026-08-27 on scitex-nas-03 (the fleet primary): archiver healthy,
208 segments archived — every one of them on the same disk as the database
they exist to protect. `archive_command` copies to a local directory and
nothing shipped it anywhere. One disk failure loses the database AND its
recovery chain together. (Standing card:
`pg-live-primary-wal-has-no-offsite-copy-20260826`.)

## What it is

- `wal-sync-primary.sh` ports compute-04's production `wal_sync.sh` verdict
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
- `archiver_status.sh` is the `SCITEX_PG_ARCHIVER_STATUS` command on nas-03.
  It prints the primary's archiver state as `key=value` lines through
  `docker exec … psql`. When psql cannot connect, every value is empty, and
  wal-sync reports that as the database being down. It ran untracked on
  nas-03 from 2026-08-28 and is tracked here verbatim since 2026-11-25.
- `scitex-pg-wal-sync.{service,timer}` — user units, every 15 minutes.
- `wal-sync.env.<host>.example` — per-host values. Nothing is baked in; the
  script refuses to run without its declarations (`:?`).

## Installing (nas-03)

    mkdir -p ~/.scitex/pg/bin ~/.scitex/pg/logs
    cp -f wal-sync-primary.sh ~/.scitex/pg/bin/
    cp -f wal-sync.env.nas-03.example ~/.scitex/pg/wal-sync.env   # edit
    cp -f scitex-pg-wal-sync.{service,timer} ~/.config/systemd/user/
    systemctl --user daemon-reload
    systemctl --user enable --now scitex-pg-wal-sync.timer

## Verifying — checks that can fail

    # load the env file the way systemd's EnvironmentFile= does (values are unquoted)
    while IFS= read -r l; do case "$l" in ''|'#'*) ;; *) export "$l" ;; esac; done < ~/.scitex/pg/wal-sync.env
    ~/.scitex/pg/bin/wal-sync-primary.sh --dry-run; echo rc=$?   # changes nothing
    systemctl --user start scitex-pg-wal-sync.service; echo rc=$?
    tail ~/.scitex/pg/logs/wal-sync.log
    ssh -i ~/.ssh/id_mesh scitex-nas-02 'ls pg-backups/nas-03/wal-archive | wc -l'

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

### Instance `clew-store` (the Hub's per-project Clew store)

The Clew store is its own cluster (`scitex-hub-prod-clew_store-1`): tenant
namespaces, RLS policies and tenant logins are not in the hub dump. Use
`dump.env.clew-store.nas-03.example` (own dump dir and offsite path, verify on)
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
    cp -f basebackup.env.nas-03.example ~/.scitex/pg/basebackup.env   # edit
    cp -f scitex-pg-basebackup.{service,timer} ~/.config/systemd/user/
    systemctl --user daemon-reload
    systemctl --user start scitex-pg-basebackup.service    # one run by hand first
    systemctl --user enable --now scitex-pg-basebackup.timer

Restore to a moment: unpack the copy into an empty folder (mode 0700), run
`pg_verifybackup -n` on it, set `restore_command`, `recovery_target_time` and
`recovery_target_action`, create `recovery.signal`, start the server.

## Trust prerequisites, stated rather than assumed

- nas-03 → nas-02 ssh as `id_mesh` (authorized 2026-08-27; the alias without
  `-i` selects a different identity and is DENIED — hence the explicit key).
- sudo on nas-03 (the archive dir is uid-70-owned, mode 700).

### How long copies stay on the second machine (`SCITEX_PG_OFFSITE_KEEP_DAYS`)

Unset, they stay for ever. With `SCITEX_PG_OFFSITE_KEEP_DAYS=89` a run removes there what this
instance wrote more than 89 days ago, by the time in the file's name, and only after this run's own
dumps are confirmed over there. Look first; this changes nothing:

    SCITEX_PG_OFFSITE_KEEP_DAYS=89 dump-primary.sh --offsite-dry-run

`scitex-pg-dump@.service` sets `UMask=0077`: a dump holds user data and the globals file password
hashes, and `rsync -a` carries the mode to the second machine.
