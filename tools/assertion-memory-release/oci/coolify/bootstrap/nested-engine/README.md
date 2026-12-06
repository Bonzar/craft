# Synthetic Coolify with nested Docker

This fixture uses the stock Coolify image and a separate Docker engine. Apply
the three overlays together with one mode-0600 platform.env in this directory.

```sh
docker compose --env-file platform.env -f compose.yaml -f compose.commissioning.yaml -f compose.nested.yaml up -d --build
```

See platform.env.example for the inputs. The synthetic commissioning code
requires an administrator email ending in @example.invalid. The hosted test
creates the single file automatically and removes the fixture after testing.

Only the nested engine runs privileged. Coolify reaches OpenSSH on its private
Docker network and checks the generated host key. The SSH identity has root
access within the engine container and can manage the inner Docker daemon.
The privileged engine shares the kernel with its host. This is not VM isolation.
The Compose configuration does not publish ports, join the host network,
bind-mount host files, or mount the host Docker socket.

The two pinned nginx images are fixture data. They are not product versions
or replacements for the release workflow. The test targets use synthetic
storage, and the test does not exercise Base VLESS.
