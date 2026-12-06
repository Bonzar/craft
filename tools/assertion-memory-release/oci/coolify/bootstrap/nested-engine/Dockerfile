FROM docker.io/library/docker@sha256:788c403e819858c41171119a6fa32ac79431d3ea5b50596a9712a5a7db5a1679
RUN apk add --no-cache openssh-server && passwd -d root
COPY start.sh /start.sh
ENTRYPOINT ["/bin/sh", "/start.sh"]
