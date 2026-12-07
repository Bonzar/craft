#!/bin/sh
set -eu
umask 077
cd "$1"
sha256sum -c SHA256SUMS
test "$(awk '/^MemAvailable:/ {print $2}' /proc/meminfo)" -ge 1572864
test "$(df -B1 --output=avail . | tail -1)" -ge 2306867200
trial=$2
case "$trial" in "$PWD"/portainer-trial.*) ;; *) exit 2 ;; esac
test "$(realpath "$trial")" = "$trial"
test "$(stat -c '%u:%a' "$trial")" = "$(id -u):700"
store=$trial/store
mountpoint -q "$store"
command -v setsid >/dev/null
ip link set lo up
socket="$store/docker.sock"
unset DOCKER_CONTEXT DOCKER_HOST
export DOCKER_HOST="unix://$socket"
export DOCKER_CONFIG="$store/docker-client"
mkdir "$DOCKER_CONFIG"
# This function cannot select a real context, even with ambient configuration.
docker() { command docker --host "$DOCKER_HOST" "$@"; }
cleanup_docker() { timeout --kill-after=1s 2s docker --host "$DOCKER_HOST" "$@"; }
daemon=
cleanup() {
  result=$?
  trap - EXIT
  trap '' HUP INT TERM
  failed=0
  if [ -n "$daemon" ]; then
    if [ ! -L "$socket" ] && [ "$(cleanup_docker info --format '{{.DockerRootDir}}')" = "$store/data" ]; then
      containers=$(cleanup_docker ps -aq) || failed=1
      if [ -n "$containers" ]; then cleanup_docker rm -f $containers >/dev/null || failed=1; fi
      volumes=$(cleanup_docker volume ls -q) || failed=1
      if [ -n "$volumes" ]; then cleanup_docker volume rm $volumes >/dev/null || failed=1; fi
      networks=$(cleanup_docker network ls --filter type=custom -q) || failed=1
      if [ -n "$networks" ]; then cleanup_docker network rm $networks >/dev/null || failed=1; fi
      remaining_containers=$(cleanup_docker ps -aq) || failed=1
      remaining_volumes=$(cleanup_docker volume ls -q) || failed=1
      remaining_networks=$(cleanup_docker network ls --filter type=custom -q) || failed=1
      test -z "$remaining_containers$remaining_volumes$remaining_networks" || failed=1
    else
      failed=1
    fi
    kill -TERM "$daemon" 2>/dev/null || :
    count=0
    while kill -0 "$daemon" 2>/dev/null && [ "$count" -lt 5 ]; do
      count=$((count+1)); sleep 1
    done
    if kill -0 "$daemon" 2>/dev/null; then
      failed=1
    else
      wait "$daemon" 2>/dev/null || :
    fi
  fi
  if [ "$failed" -ne 0 ]; then
    printf 'TRIAL CLEANUP FAILED: private Docker inventory or shutdown not confirmed
' >&2
    exit 1
  fi
  : > "$trial/resources-clean"
  exit "$result"
}
trap cleanup EXIT
trap 'exit 129' HUP
trap 'exit 130' INT
trap 'exit 143' TERM
: > "$trial/engine-starting"
# Keep daemon outside timeout's signal group until the trap verifies cleanup.
setsid dockerd --config-file="$PWD/empty.json" --host="$DOCKER_HOST" --data-root="$store/data" --exec-root="$store/exec" --pidfile="$store/docker.pid" --storage-driver=overlay2 --feature=containerd-snapshotter=false --bridge=none --iptables=false --ip6tables=false --ip-forward=false --ip-masq=false >"$store/daemon.log" 2>&1 &
daemon=$!
i=0
until docker info >/dev/null 2>&1; do
  i=$((i+1))
  if [ "$i" -gt 25 ]; then tail -8 "$store/daemon.log"; exit 1; fi
  sleep 1
done
test "$(docker info --format '{{.DockerRootDir}}')" = "$store/data"
containers=$(docker ps -aq); test -z "$containers"
volumes=$(docker volume ls -q); test -z "$volumes"
networks=$(docker network ls --filter type=custom -q); test -z "$networks"
docker load -i portainer.tar
docker load -i python.tar
for pair in portainer:portainer/portainer-ce:2.39.0 python:python:3.13-alpine; do
  file=${pair%%:*}; ref=${pair#*:}
  expected=$(tar -xOf "$file.tar" upstream-manifest.json | python3 -c 'import json,sys;print(json.load(sys.stdin)["config"]["digest"])')
  observed=$(docker image inspect "$ref" --format '{{.Id}}')
  test "$expected" = "$observed"
done
mkdir "$store/credentials"
openssl rand -hex 24 > "$store/credentials/admin"
openssl req -x509 -newkey rsa:2048 -nodes -days 1 -subj /CN=portainer.fixture.invalid -addext subjectAltName=DNS:portainer.fixture.invalid -keyout "$store/credentials/tls.key" -out "$store/credentials/tls.crt" >/dev/null 2>&1
docker network create --internal --subnet 172.30.251.0/24 fixture-control >/dev/null
docker run -d --pull never --network fixture-control --ip 172.30.251.10 --name fixture-portainer   --security-opt no-new-privileges --mount "type=bind,source=$socket,target=/var/run/docker.sock,readonly"   --mount "type=bind,source=$store/credentials,target=/run/fixture/credentials,readonly"   portainer/portainer-ce:2.39.0 -H unix:///var/run/docker.sock   --admin-password-file=/run/fixture/credentials/admin   --sslcert=/run/fixture/credentials/tls.crt --sslkey=/run/fixture/credentials/tls.key >/dev/null
test "$(docker inspect fixture-portainer --format '{{json .HostConfig.PortBindings}}')" = '{}'
printf 'isolated_admin_ports=none\n'
TRIAL_STORE="$store" python3 api.py
