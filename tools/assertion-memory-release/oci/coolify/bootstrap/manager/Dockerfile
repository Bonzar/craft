FROM docker:28.5.2-dind@sha256:9a06753d2401cd049b34cd27dbbc3e0db717d4c1db7bc7f2efad1c187e00bf5a
RUN apk add --no-cache curl jq python3 py3-pip iproute2
RUN set -eu; \
    cd /tmp; \
    curl -fsSL --retry 2 --max-time 90 https://github.com/XTLS/Xray-core/releases/download/v26.11.9/Xray-linux-64.zip -o xray.zip; \
    printf '%s  %s\n' b651f7e1d9966ee2c1b1ee1bf8b52c72771824d3065dce96bbc8bcc19ed95f82 xray.zip | sha256sum -c -; \
    unzip -p xray.zip xray > /usr/local/bin/craft-manager-xray; \
    printf '%s  %s\n' e87bce586acdb9136aa5b1f1d9c8db9f1ea1d145b6d86368c7f6f662f9f6a66d /usr/local/bin/craft-manager-xray | sha256sum -c -; \
    chmod 0755 /usr/local/bin/craft-manager-xray; rm xray.zip
COPY portainer-gitops/advance.py portainer-gitops/bootstrap.py /usr/local/lib/craft-manager/gitops/
COPY coolify/bootstrap/manager/gitops/ /usr/local/lib/craft-manager/gitops/
COPY coolify/bootstrap/manager/manager.sh /usr/local/bin/craft-manager
RUN chmod 0755 /usr/local/bin/craft-manager
COPY coolify/bootstrap/compose.base-test-one-call.yaml /usr/local/share/craft-manager/bootstrap/
COPY coolify/bootstrap/manager/start.sh coolify/bootstrap/manager/render-test-lane.py coolify/bootstrap/manager/portainer-manifest.json /usr/local/share/craft-manager/bootstrap/manager/
COPY coolify/bootstrap/manager/host-buildkit-gc.json /usr/local/share/craft-manager/bootstrap/manager/
COPY coolify/bootstrap/manager/native-gate-layout.py coolify/bootstrap/manager/vpc-return-policy.py coolify/bootstrap/manager/verify-vpc-rollout.py /usr/local/share/craft-manager/bootstrap/manager/
COPY coolify/bootstrap/manager/native-gate-layout.py /usr/local/lib/craft-manager/native-gate/layout.py
COPY coolify/bootstrap/manager/native-gate/gateway.py coolify/bootstrap/manager/native-gate/supervisor.py coolify/bootstrap/manager/native-gate/requirements.txt /usr/local/lib/craft-manager/native-gate/
RUN python3 -m venv /opt/craft-manager-gate \
 && /opt/craft-manager-gate/bin/pip download --require-hashes --only-binary=:all: --platform any --dest /tmp/craft-gate-wheels -r /usr/local/lib/craft-manager/native-gate/requirements.txt \
 && /opt/craft-manager-gate/bin/pip install --require-hashes --no-index --find-links /tmp/craft-gate-wheels -r /usr/local/lib/craft-manager/native-gate/requirements.txt \
 && rm -rf /tmp/craft-gate-wheels

LABEL io.github.bonzar.craft.test-lane-contract="1" \
      io.github.bonzar.craft.prod-lane-contract="1"
ENTRYPOINT ["/usr/local/bin/craft-manager"]
