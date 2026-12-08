#!/bin/sh
set -eu
umask 077
export DOCKER_HOST=unix:///run/craft-engine/docker.sock
config=/run/craft-manager.json
state=/var/lib/craft-manager
engine=/var/lib/docker
portainer_id=sha256:61c85c01de8f04200a01a42dadf9a23ff9961ee37bb12fdb6d6634034e4cb902
verified_image() {
    test "$(docker image inspect -f '{{.Id}} {{.Os}}/{{.Architecture}}' "$portainer_id" 2>/dev/null)" = "$portainer_id linux/amd64"
}


health() {
    test "$(docker inspect -f '{{.State.Running}}' craft-portainer)" = true
    curl --noproxy '*' --fail --silent --max-time 3 \
        --resolve portainer.craft.internal:9443:127.0.0.1 \
        --cacert "$state/tls/ca" https://portainer.craft.internal:9443/api/status >/dev/null
}
portainer_api() {
    curl --noproxy '*' --fail --silent --max-time 5 \
        --resolve portainer.craft.internal:9443:127.0.0.1 \
        --cacert "$state/tls/ca" "$@"
}

accept() {
    health
    test "$(docker inspect -f '{{.Image}}' craft-portainer)" = "$portainer_id"
    test "$(docker ps -a --format '{{.Names}}')" = craft-portainer
    id=$(docker info --format '{{.ID}}')
    test -n "$id"
    jwt=$(jq -c '{Username:"admin",Password:.admin_password}' "$config" |
        portainer_api -H 'Content-Type: application/json' --data-binary @- \
            https://portainer.craft.internal:9443/api/auth | jq -er '.jwt')
    case "$jwt" in ''|*[!A-Za-z0-9._-]*) exit 1;; esac
    scoped_get() {
        printf 'header = "Authorization: Bearer %s"\n' "$jwt" |
            portainer_api --config - "https://portainer.craft.internal:9443/api/$1"
    }
    endpoint=$(scoped_get endpoints | jq -er '
        select(length == 1 and .[0].URL == "unix:///var/run/docker.sock") |
        .[0].Id | select(type == "number" and . > 0 and floor == .)')
    test "$(scoped_get "endpoints/$endpoint/docker/info" | jq -er '.ID')" = "$id"
    scoped_get stacks | jq -e 'type == "array" and length == 0' >/dev/null
    printf '%s %s\n' "$id" "$(docker inspect -f '{{.Id}}' craft-portainer)"
}

case "${1:-}" in
    health) health; exit ;;
    engine-ready) docker info >/dev/null; exit ;;
    image-ready) verified_image; exit ;;
    load-portainer)
        docker load --quiet >/dev/null
        verified_image
        exit
        ;;
    accept) accept; exit ;;
    configure-gitops)
        health
        exec python3 -B /usr/local/lib/craft-manager/gitops/manager_gitops.py </dev/null
        ;;
    "") ;;
    *) exit 2 ;;
esac

test "$(stat -c '%a' "$config")" = 600
jq -e 'type == "object" and
       ((keys - ["test","inner_dns","egress"]) == ["admin_password","server_ca","server_chain","server_key"])
       and ([.admin_password,.server_ca,.server_chain,.server_key] | all(.[]; type == "string" and length > 0))
       and (.admin_password | length >= 20)
       and (if has("test") then (.test | type == "object" and keys == ["base","visual"]
           and all(.[]; type == "object" and all(to_entries[];
               (.key | test("^[A-Z][A-Z0-9_]{0,80}$")) and (.value | type == "string" and (contains("\u0000")|not))))) else true end)' "$config" >/dev/null

# Validate before creating state, starting Docker or printing input values.
inner_dns=$(python3 -B /usr/local/lib/craft-manager/gitops/network_config.py)
set --
dns_csv=''
for resolver in $inner_dns; do
    set -- "$@" --dns "$resolver"
    dns_csv="${dns_csv:+$dns_csv,}$resolver"
done

marker="$engine/.craft-single-manager-v1"
if [ ! -e "$marker" ]; then
    test -z "$(ls -A "$engine")" && test -z "$(ls -A "$state")" || {
        echo 'Existing state requires an explicit migration' >&2; exit 1;
    }
    printf 'craft-single-manager-v1\n' > "$marker"
fi
test "$(cat "$marker")" = craft-single-manager-v1
mkdir -p "$state/tls" "$state/portainer"
stage() {
    field=$1
    destination=$2
    pending=$(mktemp "$state/.input.XXXXXX")
    jq -j --arg field "$field" '.[$field]' "$config" > "$pending"
    if [ -e "$destination" ]; then
        if ! cmp -s "$pending" "$destination"; then
            rm -f "$pending"
            echo 'Manager input changed; explicit rotation required' >&2
            exit 1
        fi
        rm -f "$pending"
    else
        mv "$pending" "$destination"
    fi
}
stage admin_password "$state/tls/admin"
stage server_ca "$state/tls/ca"
stage server_chain "$state/tls/cert"
stage server_key "$state/tls/key"

daemon=''
egress=''
watchdog=''
cleanup() {
    for pid in "$watchdog" "$daemon" "$egress"; do
        [ -z "$pid" ] || kill -TERM "$pid" 2>/dev/null || :
    done
    for pid in "$watchdog" "$daemon" "$egress"; do
        [ -z "$pid" ] || wait "$pid" || :
    done
}
trap cleanup EXIT
trap 'exit 143' TERM
trap 'exit 130' INT
if jq -e 'has("egress")' "$config" >/dev/null; then
    rm -f /run/craft-engine/egress.ready
    # inner_dns consists only of private IP literals validated above.
    # Deliberate splitting: one optional resolver per argv item.
    python3 -B /usr/local/lib/craft-manager/gitops/manager_egress.py $inner_dns &
    egress=$!
    until test -f /run/craft-engine/egress.ready; do
        kill -0 "$egress"
        sleep 1
    done
fi
dockerd --host="$DOCKER_HOST" --pidfile=/run/craft-engine/docker.pid --storage-driver=overlay2 "$@" &
daemon=$!
if [ -n "$egress" ]; then
    (
        while kill -0 "$egress" 2>/dev/null && kill -0 "$daemon" 2>/dev/null; do sleep 1; done
        # TUN removal drops the public defaults; stop serving a broken setup.
        kill -TERM "$daemon" 2>/dev/null || :
    ) &
    watchdog=$!
fi
tries=0
until docker info >/dev/null 2>&1; do
    kill -0 "$daemon"
    tries=$((tries + 1))
    test "$tries" -lt 45
    sleep 1
done
if docker container inspect craft-portainer >/dev/null 2>&1; then
    test "$(docker inspect -f '{{.Image}}' craft-portainer)" = "$portainer_id"
    test "$(docker inspect -f '{{index .Config.Labels "craft.manager"}}' craft-portainer)" = v1
    if [ -n "$dns_csv" ] &&
       [ "$(docker inspect -f '{{range $i, $dns := .HostConfig.Dns}}{{if $i}},{{end}}{{$dns}}{{end}}' craft-portainer)" != "$dns_csv" ]; then
        echo 'Existing Portainer resolver binding differs; explicit verified replacement required' >&2
        exit 1
    fi
    if [ "$(docker inspect -f '{{.State.Running}}' craft-portainer)" != true ]; then
        docker start craft-portainer >/dev/null
    fi
else
    tries=0
    until verified_image; do
        kill -0 "$daemon"
        tries=$((tries + 1))
        test "$tries" -lt 180 || { echo 'Verified Portainer archive was not loaded' >&2; exit 1; }
        sleep 1
    done
    docker run -d --pull never --name craft-portainer --label craft.manager=v1 \
        --restart unless-stopped --security-opt no-new-privileges:true "$@" \
        --publish 127.0.0.1:9443:9443 \
        --mount type=bind,source=/run/craft-engine/docker.sock,target=/var/run/docker.sock \
        --mount "type=bind,source=$state/portainer,target=/data" \
        --mount "type=bind,source=$state/tls,target=/run/craft-tls,readonly" \
        "$portainer_id" -H unix:///var/run/docker.sock --http-disabled \
        --admin-password-file=/run/craft-tls/admin \
        --sslcert=/run/craft-tls/cert --sslkey=/run/craft-tls/key >/dev/null
fi
wait "$daemon"
