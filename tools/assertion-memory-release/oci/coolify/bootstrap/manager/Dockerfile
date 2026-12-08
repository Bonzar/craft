FROM docker:28.5.2-dind@sha256:9a06753d2401cd049b34cd27dbbc3e0db717d4c1db7bc7f2efad1c187e00bf5a
RUN apk add --no-cache curl jq python3
COPY portainer-gitops/advance.py portainer-gitops/bootstrap.py /usr/local/lib/craft-manager/gitops/
COPY coolify/bootstrap/manager/gitops/ /usr/local/lib/craft-manager/gitops/
COPY coolify/bootstrap/manager/manager.sh /usr/local/bin/craft-manager
RUN chmod 0755 /usr/local/bin/craft-manager
ENTRYPOINT ["/usr/local/bin/craft-manager"]
