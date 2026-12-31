#!/bin/bash
# Report the CURRENT PRIMARY's archiver state as simple key=value lines.
#
# Query archiver status from the PostgreSQL container.
# NULLs come back as EMPTY STRINGS on purpose. The caller distinguishes empty from
# a number; nothing here fabricates a sentinel that could be mistaken for a value.
set -uo pipefail
CTR=${ARCHIVER_CTR:-scitex-pg18}
Q(){ docker exec "$CTR" psql -U svc_replica -h 127.0.0.1 -p 55432 -d postgres -Atc "$1" 2>/dev/null | tail -1; }

echo "in_recovery=$(Q 'select pg_is_in_recovery()')"
echo "archive_mode=$(Q 'show archive_mode')"
echo "archived_count=$(Q 'select archived_count from pg_stat_archiver')"
echo "failed_count=$(Q 'select failed_count from pg_stat_archiver')"
echo "last_archived_wal=$(Q 'select last_archived_wal from pg_stat_archiver')"
echo "last_failed_wal=$(Q 'select last_failed_wal from pg_stat_archiver')"
echo "age_min=$(Q 'select round(extract(epoch from now()-last_archived_time)/60) from pg_stat_archiver')"
echo "timeline_now=$(Q 'select timeline_id from pg_control_checkpoint()')"
echo "timeline_archived=$(Q 'select substr(last_archived_wal,1,8) from pg_stat_archiver')"
# COUNT INSIDE THE CONTAINER. The archive dir is 700 owned by uid 999, so an `ls`
# as an unprivileged user returns permission-denied and `wc -l` counts ZERO -- indistinguishable
# from an empty archive. That false zero fooled me once today already.
echo "archive_files=$(docker exec "$CTR" sh -c 'ls -1 /var/lib/postgresql/wal-archive 2>/dev/null | wc -l' 2>/dev/null | tail -1)"
