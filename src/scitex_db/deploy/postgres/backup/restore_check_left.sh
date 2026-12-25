#!/bin/bash
# What is still there of all runs: folders, processes, processes that see a mount of
# the folder, and the free GB. Sent by restore_check.py over a connection of its own,
# after the runs, with FOLDER in front.
# shellcheck disable=SC2154,SC2153
set -u
FOLDER=$(cd "$FOLDER" && pwd -P) || exit 3
look() {
  folders=$(find "$FOLDER" -mindepth 1 -maxdepth 1 2>/dev/null | wc -l) processes=0 mounts=0
  # The server's children do not carry the folder in their name, but they stand in it.
  for p in /proc/[0-9]*; do
    [ -O "$p" ] || continue
    case "$(readlink "$p/cwd") $(tr '\0' ' ' <"$p/cmdline")" in
      *"$FOLDER/"*) processes=$((processes + 1)) ;;
    esac
    case "$(<"$p/mountinfo")" in
      *"$FOLDER/"*) mounts=$((mounts + 1)) ;;
    esac
  done 2>/dev/null
}
for _ in 1 2 3 4 5 6; do
  look
  [ "$folders$processes$mounts" = 000 ] && break
  sleep 5
done
echo "$folders $processes $mounts $(df -BG --output=avail "$FOLDER" | tail -1 | tr -dc 0-9)"
