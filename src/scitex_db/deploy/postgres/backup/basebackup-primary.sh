#!/bin/bash
# Full physical copy (base backup) of the primary, pushed offsite and confirmed
# THERE by size and SHA-256.
#
# The archived WAL (wal-sync-primary.sh) can only be replayed FROM such a copy.
# The older the copy, the longer the chain that must be whole, so a fresh one is
# made every week. A logical dump (dump-primary.sh) is no substitute: WAL cannot
# be replayed on top of it.
#
#   basebackup-primary.sh              make a copy, push it, confirm it, prune
#   basebackup-primary.sh --check-age  fail when the newest offsite copy is too old
#
# Rules shared with the two sibling scripts:
#   - a failure of any step fails the unit, and then nothing is pruned
#   - offsite is confirmed by CONTENT, never by name or count
#   - an existing offsite file is never overwritten
# Everything host-specific arrives from the environment.
set -uo pipefail

: "${SCITEX_PG_OFFSITE_HOST:?ssh target, e.g. user@host}"
: "${SCITEX_PG_OFFSITE_BASE_PATH:?remote dir for base backups}"
KEEP="${SCITEX_PG_BASE_KEEP:-3}"
MAX_AGE_DAYS="${SCITEX_PG_BASE_MAX_AGE_DAYS:-8}"
SSH_KEY="${SCITEX_PG_SSH_KEY:-}"

SSH_OPTS=(-o BatchMode=yes -o ConnectTimeout=15 -o StrictHostKeyChecking=accept-new)
[ -n "$SSH_KEY" ] && SSH_OPTS+=(-i "$SSH_KEY")
# SCITEX_PG_RSH replaces ssh entirely (same calling convention: HOST CMD...).
if [ -n "${SCITEX_PG_RSH:-}" ]; then
  read -r -a RSH <<< "$SCITEX_PG_RSH"
else
  RSH=(ssh "${SSH_OPTS[@]}")
fi
remote() { "${RSH[@]}" "$SCITEX_PG_OFFSITE_HOST" "$1"; }
die() {
  echo "ALERT: $*"
  exit 1
}

DIR="$SCITEX_PG_OFFSITE_BASE_PATH"
# Only names this script gives. Anything else in the folder is never touched.
PATTERN='base-[0-9]*T[0-9]*Z.tar.gz'

if [ "${1:-}" = "--check-age" ]; then
  newest=$(remote "cd '$DIR' && ls -1 $PATTERN 2>/dev/null | sort | tail -n 1" < /dev/null) ||
    die "cannot read $DIR on the offsite host"
  [ -n "$newest" ] || die "no base backup at all in $DIR"
  stamp=${newest#base-}
  stamp=${stamp%.tar.gz}
  made=$(date -u -d "${stamp:0:8} ${stamp:9:2}:${stamp:11:2}:${stamp:13:2}" +%s) ||
    die "cannot read the time in the name $newest"
  days=$((($(date -u +%s) - made) / 86400))
  [ "$days" -lt "$MAX_AGE_DAYS" ] || die "newest base backup $newest is $days days old (limit $MAX_AGE_DAYS)"
  echo "newest base backup $newest is $days days old"
  exit 0
fi
[ "$#" -eq 0 ] || {
  echo "unknown argument: $1" >&2
  exit 2
}

: "${SCITEX_PG_EXEC:?command prefix that runs a client in the server context}"
: "${SCITEX_PG_BASE_DIR:?host directory for the newest local copy}"
PGHOST="${SCITEX_PG_BASE_HOST:-127.0.0.1}"
PGPORT="${SCITEX_PG_PORT:-55432}"
PGUSER="${SCITEX_PG_BASE_USER:-svc_replica}"
RATE="${SCITEX_PG_BASE_RATE:-40M}"
# The server ignores this name, a pooler in front of it does not: PgBouncer
# refuses the name pg_basebackup sends by itself, "replication".
DB=()
[ -n "${SCITEX_PG_BASE_DBNAME:-}" ] && DB=(-d "dbname=$SCITEX_PG_BASE_DBNAME")

umask 077
mkdir -p "$SCITEX_PG_BASE_DIR" || die "cannot create $SCITEX_PG_BASE_DIR"
NAME="base-$(date -u +%Y%m%dT%H%M%SZ).tar.gz"
FILE="$SCITEX_PG_BASE_DIR/$NAME"
PART="$FILE.part"
trap 'rm -f -- "$PART"' EXIT

# --- 1. copy ----------------------------------------------------------------
# -X fetch puts the WAL needed to make the copy consistent into the copy itself,
# so it can be started even when the archive is lost. The word splitting of
# SCITEX_PG_EXEC is wanted: it is a command prefix.
# shellcheck disable=SC2086
$SCITEX_PG_EXEC pg_basebackup -w -h "$PGHOST" -p "$PGPORT" -U "$PGUSER" "${DB[@]}" \
  -D - -F tar -X fetch --max-rate="$RATE" --label="$NAME" < /dev/null |
  gzip -1 > "$PART" || die "copy failed"

# --- 2. can it be read to the end, and is it whole? -------------------------
members=$(tar -tzf "$PART") || die "the copy cannot be read to its end"
for want in PG_VERSION backup_label global/pg_control backup_manifest; do
  # Not through a pipe: grep -q stops at the first match, and with a long list
  # the writer then dies, which pipefail takes for "not found".
  grep -qxE "(\./)?$want" <<< "$members" || die "the copy has no $want"
done
mv -- "$PART" "$FILE" || die "cannot name the finished copy"
size=$(stat -c %s "$FILE")
sum=$(sha256sum "$FILE" | cut -d' ' -f1)
echo "copied $NAME ($size B, sha256 ${sum:0:12})"

# --- 3. push under a temporary name, confirm there, then give it its name ----
remote "umask 077 && mkdir -p '$DIR' && chmod 700 '$DIR' && cat > '$DIR/$NAME.part'" < "$FILE" || die "push failed"
there=$(remote "sha256sum '$DIR/$NAME.part' | cut -d' ' -f1" < /dev/null) || die "cannot read the pushed copy"
[ "$there" = "$sum" ] || die "the pushed copy differs (sha256 ${there:0:12}, wanted ${sum:0:12}); left as $NAME.part"
remote "[ ! -e '$DIR/$NAME' ] && mv '$DIR/$NAME.part' '$DIR/$NAME' && echo '$sum  $NAME' > '$DIR/$NAME.sha256'" < /dev/null ||
  die "cannot name the pushed copy"
echo "confirmed offsite: $NAME"

# --- 4. prune, only now that a new copy is confirmed --------------------------
remote "cd '$DIR' && ls -1 $PATTERN | sort | head -n -$KEEP | while read -r old; do rm -f -- \"\$old\" \"\$old.sha256\" && echo \"pruned offsite \$old\"; done" < /dev/null ||
  die "pruning offsite failed"
for old in "$SCITEX_PG_BASE_DIR"/base-*.tar.gz; do
  [ "$old" = "$FILE" ] || { rm -f -- "$old" && echo "pruned local $(basename "$old")"; }
done
