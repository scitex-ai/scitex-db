#!/bin/bash
# Nightly LOGICAL dumps of the primary, pushed offsite, each artifact verified
# THERE by name and size.
#
# A logical dump is not the PITR chain (see wal-sync-primary.sh) and the PITR
# chain is not a dump: pg_dump restores anywhere without WAL; PITR replays to
# a moment. Keeping both is deliberate, not redundancy.
#
# Ported failure discipline (compute-04's scitex-pg-backup.sh + pitr_anchor.sh,
# whose headers record what each rule cost):
#   - any dump failure fails the unit; a push failure fails the unit AFTER the
#     local dumps exist (local-first: a broken offsite host never costs a dump)
#   - offsite verification asks about THIS run's files BY NAME AND SIZE —
#     counting *.dump would pass forever once any older artifact existed
#   - globals fallback is deliberate loud ABSENCE, never silent
set -uo pipefail

: "${SCITEX_PG_EXEC:?command prefix that runs a client in the server context}"
: "${SCITEX_PG_DUMP_DIR:?host directory for local dumps}"
: "${SCITEX_PG_OFFSITE_HOST:?ssh target, e.g. user@host}"
: "${SCITEX_PG_OFFSITE_DUMP_PATH:?remote dir for dumps}"
DBS="${SCITEX_PG_DUMP_DBS:?space-separated databases to dump}"
PGUSER="${SCITEX_PG_DUMP_USER:-svc_backup}"
PGHOST="${SCITEX_PG_DUMP_HOST:-127.0.0.1}"
PGPORT="${SCITEX_PG_PORT:-55432}"
KEEP_DAYS="${SCITEX_PG_DUMP_KEEP_DAYS:-7}"
SSH_KEY="${SCITEX_PG_SSH_KEY:-}"
# Readability gate. A dump that exists and is non-empty can still be cut short
# (container killed mid-stream, disk full) and only fail on the day it is
# needed. With SCITEX_PG_DUMP_VERIFY=1 each dump must be listable by
# `pg_restore --list` (read on stdin through SCITEX_PG_EXEC, so a docker exec
# prefix needs -i) and at least SCITEX_PG_DUMP_MIN_BYTES long. Off by default
# so an instance whose exec prefix has no stdin keeps its current behaviour.
VERIFY="${SCITEX_PG_DUMP_VERIFY:-0}"
MIN_BYTES="${SCITEX_PG_DUMP_MIN_BYTES:-1}"
SSH_OPTS=(-o BatchMode=yes -o ConnectTimeout=15 -o StrictHostKeyChecking=accept-new)
[ -n "$SSH_KEY" ] && SSH_OPTS+=(-i "$SSH_KEY")
# SCITEX_PG_RSH replaces ssh entirely (same calling convention: HOST CMD...),
# as in wal-sync-primary.sh.
if [ -n "${SCITEX_PG_RSH:-}" ]; then
  read -r -a RSH <<< "$SCITEX_PG_RSH"
else
  RSH=(ssh "${SSH_OPTS[@]}")
fi
remote(){ "${RSH[@]}" "$SCITEX_PG_OFFSITE_HOST" "$1" < /dev/null; }

# PER-RUN, not per-day. --ignore-existing never rewrites a shipped artifact
# (a corrupted re-dump must not overwrite a good one), but with a DATE-only
# name a second run the same day collides: the new dump never ships and the
# offsite copy silently goes stale against the local one. Measured 2026-08-27 —
# the size check caught it (local=42940363 remote=42938606); a file-count check
# would have passed forever. A unique name per run makes immutability and
# freshness stop fighting.
DATE=$(date -u +%Y%m%dT%H%M%SZ)
RC=0
fail(){ echo "ALERT: $*"; RC=1; }
mkdir -p "$SCITEX_PG_DUMP_DIR"; chmod 700 "$SCITEX_PG_DUMP_DIR"

# --- 1. dump each database, streaming out of the server context ------------
for db in $DBS; do
  f="$SCITEX_PG_DUMP_DIR/${db}-${DATE}.dump"
  if ! { $SCITEX_PG_EXEC pg_dump -h "$PGHOST" -p "$PGPORT" -U "$PGUSER" -d "$db" -Fc > "$f" 2>/dev/null \
         && [ -s "$f" ]; }; then
    rm -f "$f"   # a zero-byte artifact is worse than an absent one
    fail "DUMP FAILED: $db"
    continue
  fi
  size=$(stat -c %s "$f")
  if [ "$VERIFY" = 1 ]; then
    entries=$($SCITEX_PG_EXEC pg_restore --list < "$f" 2>/dev/null | grep -c '^[0-9]')
    if [ "$size" -lt "$MIN_BYTES" ] || [ "${entries:-0}" -eq 0 ]; then
      # Removed, not kept: an unreadable artifact shipped offsite would be
      # counted as a good backup by every later check.
      rm -f "$f"
      fail "DUMP UNREADABLE: $db ($size B, min $MIN_BYTES B, $entries TOC entries)"
      continue
    fi
    echo "verified $db: pg_restore --list reads $entries TOC entries"
  fi
  # Checksum beside the dump (sha256sum format, relative name) so a restore
  # anywhere can check the copy it was handed: `sha256sum -c NAME.sha256`.
  (cd "$SCITEX_PG_DUMP_DIR" && sha256sum "$(basename "$f")" > "$(basename "$f").sha256")
  echo "dumped $db -> $(basename "$f") ($size B, sha256 $(cut -c1-12 "$f.sha256"))"
done

# --- 2. globals: fallback is loud absence, not silence ---------------------
g="$SCITEX_PG_DUMP_DIR/globals-${DATE}.sql"
if $SCITEX_PG_EXEC pg_dumpall -h "$PGHOST" -p "$PGPORT" -U "$PGUSER" --globals-only > "$g" 2>/dev/null && [ -s "$g" ]; then
  echo "globals -> $(basename "$g")"
else
  rm -f "$g"
  echo "globals dump not permitted to $PGUSER (expected: pg_authid is superuser-only); ABSENT, recorded"
fi

# --- 3. local retention ----------------------------------------------------
find "$SCITEX_PG_DUMP_DIR" -maxdepth 1 -type f -mtime "+$KEEP_DAYS" -print -delete | sed 's/^/pruned /'

# --- 4. push (idempotent; never rewrite a shipped artifact) ----------------
remote "mkdir -p $SCITEX_PG_OFFSITE_DUMP_PATH" >/dev/null 2>&1 \
  || { fail "offsite mkdir failed"; exit "$RC"; }
if rsync -a --ignore-existing -e "${RSH[*]}" "$SCITEX_PG_DUMP_DIR/" \
     "$SCITEX_PG_OFFSITE_HOST:$SCITEX_PG_OFFSITE_DUMP_PATH/" >/dev/null 2>&1; then
  echo "pushed"
else
  fail "offsite push FAILED — dumps exist locally only"
  exit "$RC"
fi

# --- 5. verify THIS run's artifacts offsite, by name and size --------------
for db in $DBS; do
  b="${db}-${DATE}.dump"
  lb=$(stat -c %s "$SCITEX_PG_DUMP_DIR/$b" 2>/dev/null || echo missing-local)
  rb=$(remote "stat -c %s $SCITEX_PG_OFFSITE_DUMP_PATH/$b 2>/dev/null" 2>/dev/null | tail -1)
  if [ "$lb" = "${rb:-absent}" ]; then
    echo "CONFIRMED offsite: $b ($lb B)"
  else
    fail "$b NOT offsite intact (local=$lb remote=${rb:-absent})"
  fi
done

exit "$RC"
