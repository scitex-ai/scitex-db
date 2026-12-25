#!/bin/bash
# Restore the whole server as it was at a given minute, from the full copy
# (basebackup-primary.sh) plus the archived WAL (wal-sync-primary.sh), count what is
# in it, and delete everything again.
#
#   restore-to-minute.sh '2030-01-31 09:45:00+00'      a time zone is required
#
# Runs on the machine that restores (from another one: start-restore-to-minute.sh).
# It reads the copies on the offsite host and touches no living database. The
# restored server has no network address, only a socket in its own folder. The
# minute must lie after the end of a full copy and before the last archived change;
# otherwise PostgreSQL refuses, and this script says so and fails.
#
# Everything host-specific arrives from the environment, see restore-check.env.example.
set -uo pipefail

MOMENT="${1:-}"
: "${SCITEX_DB_RESTORE_COPIES_HOST:?is not set: ssh name of the host that keeps the copies}"
: "${SCITEX_DB_RESTORE_BASE_PATH:?is not set: folder of the full copies there}"
: "${SCITEX_DB_RESTORE_WAL_PATH:?is not set: folder of the archived WAL there}"
: "${SCITEX_DB_RESTORE_FOLDER:?is not set: an absolute folder on this host, used for nothing else}"
: "${SCITEX_DB_RESTORE_PG_BIN:?is not set: folder of the PostgreSQL programs (inside the image, if one is set)}"
: "${SCITEX_DB_RESTORE_ROLE:?is not set: a role of the copied server that may sign in}"
IMAGE="${SCITEX_DB_RESTORE_IMAGE:-}"
MIN_FREE_GB="${SCITEX_DB_RESTORE_MINUTE_MIN_FREE_GB:-100}"
LIMIT="${SCITEX_DB_RESTORE_LIMIT_S:-2400}"
read -r -a RSH <<<"${SCITEX_DB_RESTORE_RSH:-ssh -o BatchMode=yes -o ConnectTimeout=15}"
BASE="$SCITEX_DB_RESTORE_BASE_PATH"
WAL="$SCITEX_DB_RESTORE_WAL_PATH"
BIN="$SCITEX_DB_RESTORE_PG_BIN"
PORT=5499

die() {
  echo "ALERT: $*"
  exit 1
}
remote() { "${RSH[@]}" "$SCITEX_DB_RESTORE_COPIES_HOST" "$1" </dev/null; }

# Without a zone the restored server would read the time in ITS zone, hours away.
[[ "$MOMENT" =~ ^[0-9]{4}-[0-9]{2}-[0-9]{2}[\ T][0-9:.]+\ ?([+-][0-9]{2}(:?[0-9]{2})?|Z|UTC)$ ]] || {
  echo "give the moment with its time zone, e.g. '2030-01-31 09:45:00+00'" >&2
  exit 2
}
moment=$(date -u -d "$MOMENT" +%Y%m%dT%H%M%SZ) || exit 2

umask 077
mkdir -p "$SCITEX_DB_RESTORE_FOLDER" && chmod 700 "$SCITEX_DB_RESTORE_FOLDER" || die "cannot make $SCITEX_DB_RESTORE_FOLDER"
free=$(df --output=avail -BG "$SCITEX_DB_RESTORE_FOLDER" | tail -n 1 | tr -dc 0-9)
[ "$free" -ge "$MIN_FREE_GB" ] || die "only $free GB free, $MIN_FREE_GB needed"
# `run-`: when even the cleanup below is cut off, the next restore check removes it.
W=$(mktemp -d "$(cd "$SCITEX_DB_RESTORE_FOLDER" && pwd -P)/run-minute-XXXXXX") || exit 1

pg() {
  local program="$BIN/$1"
  shift
  if [ -n "$IMAGE" ]; then
    apptainer exec --bind "$W" --env PGHOST="$W/run",PGPORT=$PORT "$IMAGE" "$program" "$@" </dev/null
  else
    PGHOST="$W/run" PGPORT=$PORT "$program" "$@" </dev/null
  fi
}
ask() { pg psql -X -U "$1" -d "$2" -Atqc "$3"; }
finish() {
  # A closed connection must not stop the cleanup.
  trap '' PIPE TERM INT HUP
  pg pg_ctl -D "$W/db" -m immediate stop >/dev/null 2>&1
  rm -rf -- "${W:?}"
  [ ! -e "$W" ] || die "NOT DELETED: $W"
  echo "deleted $W"
}
trap finish EXIT
trap 'exit 4' TERM INT HUP
mkdir "$W/db" "$W/wal" "$W/run"

# --- 1. the newest full copy from before the moment -------------------------
names=$(remote "ls -1 '$BASE'") || die "cannot read $BASE on the offsite host"
copy=""
while read -r name; do
  stamp=${name#base-}
  [[ "${stamp%.tar.gz}" < "$moment" ]] || continue
  # The checksum file is written last: without one the copy may be half-written.
  if grep -qxF "$name.sha256" <<<"$names"; then
    copy=$name
    break
  fi
  echo "skipped, no checksum file: $name"
done < <(grep -E '^base-[0-9]{8}T[0-9]{6}Z\.tar\.gz$' <<<"$names" | sort -r)
[ -n "$copy" ] || die "no full copy with a checksum file from before $MOMENT"
want=$(remote "cut -d' ' -f1 '$BASE/$copy.sha256'") || die "cannot read the checksum of $copy"
remote "cat '$BASE/$copy'" >"$W/copy.tar.gz" || die "cannot fetch $copy"
[ "$(sha256sum "$W/copy.tar.gz" | cut -d' ' -f1)" = "$want" ] || die "$copy differs from its checksum"
echo "copy $copy: checksum ok"
tar -xzf "$W/copy.tar.gz" -C "$W/db" || die "cannot unpack $copy"
rm -f "$W/copy.tar.gz"
chmod 700 "$W/db"
said=$(pg pg_verifybackup -n "$W/db" 2>&1) || die "pg_verifybackup: $(tail -n 3 <<<"$said")"

# --- 2. every archived segment from the start of the copy on ----------------
first=$(sed -nE 's/^START WAL LOCATION: .*file ([0-9A-F]{24}).*/\1/p' "$W/db/backup_label")
[ -n "$first" ] || die "the copy does not say where its WAL starts"
# With the timeline histories: they lead over a change of the primary.
remote "ls -1 '$WAL'" | awk -v first="$first" \
  '/^[0-9A-F]+$/ && length($0) == 24 && $0 >= first { print } /^[0-9A-F]+\.history$/ { print }' >"$W/list" ||
  die "cannot read $WAL on the offsite host"
rsync -q -e "${RSH[*]}" --files-from="$W/list" "$SCITEX_DB_RESTORE_COPIES_HOST:$WAL/" "$W/wal/" </dev/null ||
  die "cannot fetch the WAL"
echo "WAL from $first: $(wc -l <"$W/list") files, $(du -sh "$W/wal" | cut -f1)"

# --- 3. a server with settings of its own -----------------------------------
# The copied ones name the archive and the addresses of the living server. Five
# must not be smaller than there, so they are read from the copy.
control=$(LC_ALL=C pg pg_controldata "$W/db") || die "cannot read the control file of the copy"
at_least() { sed -n "s/^$1 setting: *//p" <<<"$control"; }
cat >"$W/db/postgresql.auto.conf" <<EOF
port=$PORT
listen_addresses=''
unix_socket_directories='$W/run'
hba_file='$W/db/pg_hba.conf'
ssl=off
archive_mode=off
archive_command=''
primary_conninfo=''
max_connections=$(at_least max_connections)
max_worker_processes=$(at_least max_worker_processes)
max_wal_senders=$(at_least max_wal_senders)
max_prepared_transactions=$(at_least max_prepared_xacts)
max_locks_per_transaction=$(at_least max_locks_per_xact)
logging_collector=off
log_destination=stderr
shared_buffers=512MB
restore_command='cp "$W/wal/%f" "%p"'
recovery_target_time='$MOMENT'
recovery_target_action='pause'
hot_standby=on
EOF
echo "local all all trust" >"$W/db/pg_hba.conf"
rm -f "$W/db/postmaster.pid" "$W/db/standby.signal"
touch "$W/db/recovery.signal"
# Not with pg_ctl start: with an image the container would go away with pg_ctl.
pg postgres -D "$W/db" >"$W/log" 2>&1 &
SERVER=$!
state=""
until [ "$state" = paused ]; do
  # Without DETAIL lines, which can hold data.
  kill -0 "$SERVER" 2>/dev/null || die "the server ended: $(grep -E 'FATAL|PANIC' "$W/log" | tail -n 3 | cut -c1-200)"
  [ "$SECONDS" -lt "$LIMIT" ] || die "the moment was not reached within $LIMIT s"
  sleep 1
  state=$(ask "$SCITEX_DB_RESTORE_ROLE" postgres 'select pg_get_wal_replay_pause_state()' 2>/dev/null)
done

# --- 4. what is in it -------------------------------------------------------
admin=$(ask "$SCITEX_DB_RESTORE_ROLE" postgres "select rolname from pg_roles where rolsuper and rolcanlogin order by oid limit 1")
[ -n "$admin" ] || die "no superuser of the copy may sign in"
echo "stopped as asked; last change replayed: $(ask "$admin" postgres 'select pg_last_xact_replay_timestamp()')"
# Unlogged tables cannot be read here: they are not in the WAL.
COUNT="select count(*) || ' tables, ' || coalesce(sum((xpath('/row/c/text()', query_to_xml(
  format('select count(*) as c from %I.%I', nspname, relname), false, true, '')))[1]::text::bigint), 0)
  || ' rows, ' || pg_size_pretty(pg_database_size(current_database()))
  from pg_class c join pg_namespace n on n.oid = relnamespace
  where relkind = 'r' and relpersistence = 'p' and nspname not in ('pg_catalog', 'information_schema')"
databases=$(ask "$admin" postgres "select datname from pg_database where datallowconn and not datistemplate order by 1") ||
  die "cannot list the databases"
while read -r db; do
  counted=$(ask "$admin" "$db" "$COUNT") || die "cannot count $db"
  echo "$db: $counted"
done <<<"$databases"
echo "took $SECONDS s"
