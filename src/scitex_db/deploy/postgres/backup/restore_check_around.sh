#!/bin/bash
# Around restore_check_inside.sh, which cleans up after itself: a hard end from
# outside, for the day its cleanup hangs. This shell makes the folder, and whatever
# happens inside, it ends what is still running there and removes the folder.
# `timeout` has a process group of its own, so this shell outlives it, and it goes
# on when the connection is gone.
#
# Not started by hand. restore_check.py gives FOLDER, LIMIT and GRACE (seconds); the
# script to run inside comes through standard input.
# shellcheck disable=SC2154,SC2153
umask 077
command -v timeout >/dev/null || {
  echo "no timeout command here" >&2
  exit 13
}
mkdir -p "$FOLDER" && chmod 700 "$FOLDER" && FOLDER=$(cd "$FOLDER" && pwd -P) || exit 3
# What was left when the machine itself went down.
find "$FOLDER" -mindepth 1 -maxdepth 1 -name "run-*" -mmin +240 -exec rm -rf {} +
W=$(mktemp -d "$FOLDER/run-XXXXXX") || exit 3
export W
renice -n 15 $$ >/dev/null
timeout --kill-after="$GRACE" "$LIMIT" bash -s
code=$?
for signal in TERM KILL KILL; do
  again=0
  for p in /proc/[0-9]*; do
    [ -O "$p" ] || continue
    case "$(readlink "$p/cwd") $(tr '\0' ' ' <"$p/cmdline")" in
      *"$W"*)
        kill -$signal "${p#/proc/}"
        again=1
        ;;
    esac
  done 2>/dev/null
  [ $again = 0 ] && break
  sleep 2
done
rm -rf "$W"
if [ $code = 124 ] || [ $code = 137 ]; then echo "stopped from outside after $LIMIT s" >&2; fi
exit $code
