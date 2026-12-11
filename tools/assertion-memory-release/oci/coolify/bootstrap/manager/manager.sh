#!/bin/sh
set -eu
umask 077
export DOCKER_HOST=unix:///run/craft-engine/docker.sock
config=/run/craft-manager.json
state=/var/lib/craft-manager
engine=/var/lib/docker
native_gate() { /opt/craft-manager-gate/bin/python -I -B /usr/local/lib/craft-manager/native-gate/supervisor.py "$@"; }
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

ingress_identity() (
    ingress_stage=${1:-test}
    nginx_image=$(jq -er --arg lane "${ingress_stage}_lane" '.[$lane].nginx_image | select(test("^nginx@sha256:[0-9a-f]{64}$"))' "$config")
    publish=$(jq -r --arg lane "${ingress_stage}_lane" '.[$lane].host_bind_ip // ""' "$config")
    inputs=/run/craft-runtime/$ingress_stage
    (
        {
            printf '%s\n' "$nginx_image" "$publish"
            sha256sum "$inputs/ingress-tls/nginx.conf" "$inputs/ingress-tls/chain.pem" "$inputs/ingress-tls/key.pem"
            if [ -f "$inputs/ingress-tls/base-ca.pem" ]; then
                sha256sum "$inputs/ingress-tls/base-ca.pem"
            fi
        } | sha256sum | cut -d' ' -f1
    )
)

ingress_health() {
    for ingress_stage in test prod; do
        if jq -e "has(\"${ingress_stage}_lane\")" "$config" >/dev/null; then
            test "$(docker inspect -f "{{.State.Running}} {{index .Config.Labels \"craft.manager.$ingress_stage-browser-input\"}}" "craft-owner-ingress-$ingress_stage")" = "true $(ingress_identity "$ingress_stage")"
        fi
    done
}

case "${1:-}" in
    health)
        health
        ingress_health
        native_gate ready
        exit
        ;;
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
        ingress_health
        exec python3 -B /usr/local/lib/craft-manager/gitops/manager_gitops.py </dev/null
        ;;
    "") ;;
    *) exit 2 ;;
esac

test "$(stat -c '%a' "$config")" = 600
jq -e '. as $config | type == "object" and
       ((keys - ["test","prod","inner_dns","egress","native_gate","test_lane","prod_lane","docker_hub_mirror","ingress_schema"]) == ["admin_password","server_ca","server_chain","server_key"])
       and ([.admin_password,.server_ca,.server_chain,.server_key] | all(.[]; type == "string" and length > 0))
       and (.admin_password | length >= 20)
       and (if has("ingress_schema") then .ingress_schema == 2 else true end)
       and (has("prod") == has("prod_lane"))
       and (has("prod") == (env.CRAFT_MANAGER_PROD_OPT_IN == "1"))
       and (all(["test","prod"][]; . as $stage |
             if $config | has($stage + "_lane") then ($config | has($stage) and
                (.[$stage + "_lane"] | type == "object"
                 and ((keys - (if $stage == "test" then ["host_bind_ip","hosted_sites_ingress","sites_binding"] else ["host_bind_ip","sites_binding"] end))
                      == ["base_browser_upstream","https_hostname","nginx_image","visual_upstream"])
                 and (has("sites_binding") == ($config | has("ingress_schema")))
                 and (if has("sites_binding") then
                      (.base_browser_upstream as $base | (has("hosted_sites_ingress") | not)
                       and (.sites_binding | . == null or
                           (type == "object" and keys == ["auth_ref","upstream"] and
                            .auth_ref == "base/settings.json#hosted_sites" and .upstream == $base)))
                      else true end)
                 and all(to_entries[] | select(.key != "sites_binding");
                         if .key == "hosted_sites_ingress" then (.value | type == "boolean") else (.value | type == "string") end))) else true end))
       and (all(["test","prod"][]; . as $stage | if $config | has($stage) then
           ($config[$stage] | type == "object" and keys == ["base","visual"]
           and all(.[]; type == "object" and all(to_entries[];
               (.key | test("^[A-Z][A-Z0-9_]{0,80}$")) and (.value | type == "string" and (contains("\u0000")|not)))))
           else true end))' "$config" >/dev/null

for ingress_stage in test prod; do
    if jq -e "has(\"${ingress_stage}_lane\")" "$config" >/dev/null; then
        stage_inputs=/run/craft-runtime/$ingress_stage
        test -f "$stage_inputs/base/settings.json"
        test -d "$stage_inputs/base/codex"
        test -f "$stage_inputs/ingress-tls/nginx.conf"
        test -f "$stage_inputs/ingress-tls/chain.pem"
        test -f "$stage_inputs/ingress-tls/key.pem"
    fi
done

# Validate before creating state, starting Docker or printing input values.
inner_dns=$(python3 -B /usr/local/lib/craft-manager/gitops/network_config.py)
docker_hub_mirror=$(python3 -B /usr/local/lib/craft-manager/gitops/network_config.py docker-hub-mirror)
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
gateway=''
cleanup() {
    for pid in "$watchdog" "$daemon" "$egress" "$gateway"; do
        [ -z "$pid" ] || kill -TERM "$pid" 2>/dev/null || :
    done
    for pid in "$watchdog" "$daemon" "$egress" "$gateway"; do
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
if jq -e 'has("native_gate")' "$config" >/dev/null; then
    native_gate run &
    gateway=$!
    tries=0
    until native_gate ready >/dev/null 2>&1; do
        kill -0 "$gateway"
        tries=$((tries + 1))
        test "$tries" -lt 20
        sleep 1
    done
fi
start_nested_engine() {
    if [ -n "$docker_hub_mirror" ]; then
        set -- "$@" "--registry-mirror=$docker_hub_mirror"
    fi
    exec dockerd --host="$DOCKER_HOST" --pidfile=/run/craft-engine/docker.pid --storage-driver=overlay2 "$@"
}
start_nested_engine "$@" &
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
# Engine-owned TEST browser network. Independent release stacks join it by
# external name; no shared state or privileged access is passed to nginx.
for ingress_stage in test prod; do
    ingress_name=craft-owner-ingress-$ingress_stage
    ingress_port=8443
    if [ "$ingress_stage" = prod ]; then ingress_port=8444; fi
    if jq -e "has(\"${ingress_stage}_lane\")" "$config" >/dev/null; then
        browser_network=craft-$ingress_stage-browser
        if ! docker network inspect "$browser_network" >/dev/null 2>&1; then
            docker network create --driver bridge --label "craft.manager.$ingress_stage-browser=1" "$browser_network" >/dev/null
        fi
        test "$(docker network inspect -f "{{.Driver}} {{index .Labels \"craft.manager.$ingress_stage-browser\"}}" "$browser_network")" = 'bridge 1'
        nginx_image=$(jq -er --arg lane "${ingress_stage}_lane" '.[$lane].nginx_image | select(test("^nginx@sha256:[0-9a-f]{64}$"))' "$config")
        publish=$(jq -r --arg lane "${ingress_stage}_lane" '.[$lane].host_bind_ip // ""' "$config")
        inputs=/run/craft-runtime/$ingress_stage
        identity=$(ingress_identity "$ingress_stage")
        if docker container inspect "$ingress_name" >/dev/null 2>&1; then
            test "$(docker inspect -f "{{index .Config.Labels \"craft.manager.$ingress_stage-browser\"}}" "$ingress_name")" = 1
            test "$(docker inspect -f "{{index .Config.Labels \"craft.manager.$ingress_stage-browser-input\"}}" "$ingress_name")" = "$identity" || {
                if [ "$ingress_stage" = test ]; then docker stop "$ingress_name" >/dev/null; fi
                echo "$ingress_stage ingress inputs changed; refusing to reuse mismatched ingress" >&2; exit 1
            }
            if [ "$(docker inspect -f '{{.State.Running}}' "$ingress_name")" != true ]; then
                docker start "$ingress_name" >/dev/null
            fi
        else
            # With no host_bind_ip, both Docker layers publish zero browser ports.
            # Only the stock HTTPS port enters the dedicated outer namespace if opted in.
            set --
            if [ -n "$publish" ]; then
                set -- --publish "$ingress_port:$ingress_port"
            fi
            if [ -f "$inputs/ingress-tls/base-ca.pem" ]; then
                set -- "$@" --mount "type=bind,source=$inputs/ingress-tls/base-ca.pem,target=/run/craft-tls/base-ca.pem,readonly"
            fi
            docker run -d --pull missing --name "$ingress_name" --network "$browser_network" \
                --label "craft.manager.$ingress_stage-browser=1" --label "craft.manager.$ingress_stage-browser-input=$identity" \
                --user 101:101 --read-only --tmpfs /tmp:rw,noexec,nosuid,nodev,size=16m \
                --cap-drop ALL --security-opt no-new-privileges:true "$@" \
                --mount "type=bind,source=$inputs/ingress-tls/nginx.conf,target=/etc/nginx/nginx.conf,readonly" \
                --mount "type=bind,source=$inputs/ingress-tls/chain.pem,target=/run/craft-tls/chain.pem,readonly" \
                --mount "type=bind,source=$inputs/ingress-tls/key.pem,target=/run/craft-tls/key.pem,readonly" \
                --entrypoint nginx "$nginx_image" -g 'daemon off;' >/dev/null
        fi
        docker exec "$ingress_name" nginx -t -q
    elif docker container inspect "$ingress_name" >/dev/null 2>&1; then
        test "$(docker inspect -f "{{index .Config.Labels \"craft.manager.$ingress_stage-browser\"}}" "$ingress_name")" = 1
        if [ "$ingress_stage" = prod ]; then
            # Omitting an opt-in must never remove an existing PROD workload.
            echo 'Existing PROD ingress requires the explicit configured PROD lane' >&2; exit 1
        fi
        docker rm -f "$ingress_name" >/dev/null
    fi
done
wait "$daemon"
