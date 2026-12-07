#!/bin/sh
set -eu
umask 077
cd "$1"
source_dir=$PWD
test "$(df -B1 --output=avail . | tail -1)" -ge 2306867200
trial=$(mktemp -d "$source_dir/portainer-trial.XXXXXXXX")
store="$trial/store"
disk="$trial/store.ext4"
worker=
cleanup() {
  result=$?
  trap - EXIT
  trap '' HUP INT TERM
  if [ -n "$worker" ]; then
    kill -TERM "$worker" 2>/dev/null || :
    wait "$worker" 2>/dev/null || :
  fi
  # The inner runner must have verified actual Docker inventory if it starts.
  if [ -e "$trial/engine-starting" ] && [ ! -f "$trial/resources-clean" ]; then
    printf 'TRIAL CLEANUP FAILED: Docker inventory/daemon not verified; preserved %s\n' "$trial" >&2
    exit 1
  fi
  if mountpoint -q "$store"; then
    if ! umount "$store" || mountpoint -q "$store"; then
      printf 'TRIAL CLEANUP FAILED: mount remains at %s\n' "$store" >&2
      exit 1
    fi
  fi
  # A nonempty or still-mounted directory cannot be removed by rmdir.
  if ! rmdir -- "$store" || ! rm -f -- "$disk" "$trial/engine-starting" "$trial/resources-clean" ||
     ! rmdir -- "$trial" || [ -e "$trial" ]; then
    printf 'TRIAL CLEANUP FAILED: scratch remains at %s\n' "$trial" >&2
    exit 1
  fi
  printf 'TRIAL CLEANUP OK: no temporary containers, volumes or scratch for this invocation\n'
  exit "$result"
}
stop() {
  status=$1
  if [ -n "$worker" ]; then
    kill -TERM "$worker" 2>/dev/null || :
    wait "$worker" 2>/dev/null || :
    worker=
  fi
  exit "$status"
}
trap cleanup EXIT
trap 'stop 129' HUP
trap 'stop 130' INT
trap 'stop 143' TERM
mkdir "$store"
truncate -s 1280M "$disk"
mkfs.ext4 -q -F -m 0 "$disk"
mount -o loop,nosuid,nodev "$disk" "$store"
unshare --net timeout --signal=TERM --kill-after=45s 210s sh "$source_dir/run.sh" "$source_dir" "$trial" &
worker=$!
status=0
wait "$worker" || status=$?
worker=
exit "$status"
