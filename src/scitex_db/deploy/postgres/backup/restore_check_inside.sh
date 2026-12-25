#!/bin/bash
# One database: fetch the copy, restore it into a throwaway server, count, remove it.
#
# Not started by hand. restore_check.py puts the values in front of this text and
# sends it to the restoring host, where restore_check_around.sh runs it in the
# folder $W. The lines with an @ are read by restore_check.py.
# shellcheck disable=SC2154,SC2153
set -u
umask 077
[ -d "$W" ] || exit 3 # made, and in the end removed, by the shell around this one
WATCH=
# $! is only the shell around the container: PostgreSQL's own number stands in its file.
stop() {
  p=$(head -1 "$W/data/postmaster.pid" 2>/dev/null) || return 0
  for s in "$1" QUIT KILL; do
    case "$(tr '\0' ' ' <"/proc/$p/cmdline" 2>/dev/null)" in
      *"$W/data"*) kill -"$s" "$p" ;;
      *) return 0 ;;
    esac
    for _ in $(seq 60); do
      [ -d "/proc/$p" ] || return 0
      sleep 0.5
    done
  done
}
end() {
  [ -n "$WATCH" ] && kill "$WATCH" 2>/dev/null
  stop INT
  rm -rf "$W"
}
trap end EXIT
trap 'exit 4' TERM INT HUP
stopped() {
  echo "$2" >&2
  exit "$1"
}
free_gb() { df -BG --output=avail "$W" | tail -1 | tr -dc 0-9; }

free=$(free_gb)
[ "$free" -ge "$MIN_FREE_GB" ] || stopped 5 "only $free GB free on $(hostname), $MIN_FREE_GB needed"
for f in "$DB-$STAMP.dump" "$DB-$STAMP.dump.sha256" "globals-$STAMP.sql"; do
  # The splitting of RSH is wanted: it is a command prefix.
  # shellcheck disable=SC2086
  $RSH "$COPIES_HOST" "cat '$COPIES/$f'" </dev/null >"$W/$f" 2>/dev/null || rm -f "$W/$f"
done
[ -s "$W/$DB-$STAMP.dump" ] || stopped 6 "the copy of $DB could not be read on $COPIES_HOST"
[ -s "$W/$DB-$STAMP.dump.sha256" ] || stopped 6 "the checksum file of $DB could not be read on $COPIES_HOST"
(cd "$W" && sha256sum -c --quiet "$DB-$STAMP.dump.sha256") >/dev/null 2>&1 || stopped 7 "checksum of $DB differs"
mkdir "$W/data" "$W/s"

# This text itself comes through stdin: no command may read from there.
X() {
  if [ -n "$IMAGE" ]; then
    apptainer exec --bind "$W" "$IMAGE" "$@" </dev/null
  else
    "$@" </dev/null
  fi
}
X "$BIN/initdb" -D "$W/data" -U "$SUPERUSER" -A trust -E UTF8 --locale=C >/dev/null 2>"$W/err" ||
  stopped 8 "initdb: $(tail -3 "$W/err")"
X "$BIN/postgres" -D "$W/data" -c listen_addresses= -c unix_socket_directories="$W/s" -c port=5499 -c fsync=off \
  -c shared_buffers=256MB -c max_connections=30 >"$W/server.log" 2>&1 &
for _ in $(seq 60); do
  X "$BIN/pg_isready" -q -h "$W/s" -p 5499 && break
  sleep 1
done
X "$BIN/pg_isready" -q -h "$W/s" -p 5499 ||
  stopped 11 "the throwaway server did not start: $(tail -2 "$W/server.log")"
# The file with the roles may forbid the first role to sign in: work with one of our own.
X "$BIN/createuser" -h "$W/s" -p 5499 -U "$SUPERUSER" --superuser restore_check || exit 12
Q() { X "$BIN/psql" -X -q -At -h "$W/s" -p 5499 -U restore_check "$@"; }
if [ -s "$W/globals-$STAMP.sql" ]; then
  Q -d postgres -f "$W/globals-$STAMP.sql" 2>"$W/roles.err" >/dev/null
  echo "@rolefile $(grep -c '^CREATE ROLE' "$W/globals-$STAMP.sql") $(grep 'ERROR' "$W/roles.err" | grep -vc 'already exists')"
else
  echo "@rolefile none"
fi
X "$BIN/createdb" -h "$W/s" -p 5499 -U restore_check -T template0 "$DB" || exit 9
echo "@listed $(X "$BIN/pg_restore" -l "$W/$DB-$STAMP.dump" | grep -E '^[0-9]+; [0-9]+ [0-9]+ TABLE ' | grep -vcE ' TABLE (DATA|ATTACH) ')"

# The disk belongs to others too: below the limit the server stops, and the run fails.
(while sleep 2; do
  [ "$(free_gb)" -ge "$STOP_FREE_GB" ] || {
    touch "$W/no-room"
    stop QUIT
    break
  }
done) </dev/null >/dev/null 2>&1 &
WATCH=$!
start=$(date +%s)
X "$BIN/pg_restore" -h "$W/s" -p 5499 -U restore_check -j 4 -d "$DB" "$W/$DB-$STAMP.dump" 2>"$W/restore.err"
echo "@seconds $(($(date +%s) - start))"
[ ! -e "$W/no-room" ] || stopped 10 "stopped: less than $STOP_FREE_GB GB free on $(hostname)"
# Only the first words of an error: its DETAIL and CONTEXT lines can hold data.
echo "@errors $(grep -c 'error: ' "$W/restore.err")"
grep 'error: ' "$W/restore.err" | grep -vE 'DETAIL|CONTEXT' | cut -c1-110 | sort -u | head -3 | sed 's/^/@error /'
echo "@bytes $(stat -c %s "$W/$DB-$STAMP.dump") $(Q -d "$DB" -c "select pg_database_size(current_database())")"
echo "@tables"
Q -d "$DB" -c "$(echo "$COUNT64" | base64 -d)"
echo "@roles"
Q -d "$DB" -c "$(echo "$ROLES64" | base64 -d)"
