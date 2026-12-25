#!/bin/bash
# Run restore-to-minute.sh on the restoring host, from another one.
#
#   start-restore-to-minute.sh '2030-01-31 09:45:00+00'
#
# The script arrives there as a FILE and runs with closed input: read from standard
# input, its own ssh calls would eat the rest of it. The settings travel along, so
# nothing has to be installed on that host. After SCITEX_DB_RESTORE_LIMIT_S seconds
# it is ended from outside.
set -uo pipefail

: "${SCITEX_DB_RESTORE_HOST:?is not set: ssh name of the host that restores}"
[ "$#" -eq 1 ] || {
  echo "usage: $0 'YYYY-MM-DD HH:MM:SS+ZZ'" >&2
  exit 2
}
read -r -a RSH <<<"${SCITEX_DB_RESTORE_RSH:-ssh -o BatchMode=yes -o ConnectTimeout=15}"
LIMIT="${SCITEX_DB_RESTORE_LIMIT_S:-2400}"

settings=""
for name in COPIES_HOST BASE_PATH WAL_PATH FOLDER PG_BIN ROLE IMAGE RSH MINUTE_MIN_FREE_GB LIMIT_S; do
  name="SCITEX_DB_RESTORE_$name"
  [ -n "${!name:-}" ] && settings+=" $name=$(printf %q "${!name}")"
done
"${RSH[@]}" "$SCITEX_DB_RESTORE_HOST" "umask 077; T=\$(mktemp) && cat > \"\$T\" || exit 1
env$settings nice -n 10 timeout --kill-after=60 $((LIMIT + 60)) bash \"\$T\" $(printf %q "$1") < /dev/null
code=\$?; rm -f \"\$T\"; exit \$code" <"$(dirname "$0")/restore-to-minute.sh"
