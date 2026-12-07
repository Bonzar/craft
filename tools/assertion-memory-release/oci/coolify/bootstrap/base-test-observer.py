"""Private Base TEST observer core. No HTTP listener or Docker socket export."""
from dataclasses import dataclass
import hashlib
import json
import re
import subprocess


BASE_IMAGE = r'ghcr\.io/bonzar/assertion-memory@sha256:[a-f0-9]{64}'
IMAGE_ID = r'sha256:[a-f0-9]{64}'
CONTAINER_ID = r'[a-f0-9]{64}'
TAG = r'assertion-memory-v[0-9]+\.[0-9]+\.[0-9]+'


class Unavailable(RuntimeError):
    pass


def require(ok, reason):
    if not ok:
        raise Unavailable(reason)


def matches(pattern, value):
    return isinstance(value, str) and re.fullmatch(pattern, value) is not None


@dataclass(frozen=True)
class Binding:
    # Produced only by trusted provisioning, never by the ingress request.
    service_uuid: str
    env_uuid: str
    container_name: str


@dataclass(frozen=True)
class ControlProof:
    # Read from the protected controller/ingress; not from container env.
    service_uuid: str
    env_uuid: str
    configured_image: str
    isolated_base_test: bool
    key_bound_mutations: bool


@dataclass(frozen=True)
class HealthProof:
    # The protected lane health client returns only these synthetic statuses.
    base_health: int
    base_unauthenticated: int
    base_authenticated: int
    mcp_publication: bool


@dataclass(frozen=True)
class Container:
    id: str
    image_id: str
    running: bool
    started_at: str


class LocalDockerInspect:
    """Fixed local inspect-only commands; run as a separately admitted helper."""

    def __init__(self, *, binary='/usr/bin/docker', socket='unix:///var/run/docker.sock',
                 run=subprocess.run):
        # Both runtime paths belong to local trusted provider configuration.
        self._command = [binary, '--host', socket]
        self._run = run

    def _inspect(self, object_type, template, identity):
        out = self._run(
            [*self._command, object_type, 'inspect', '--format', template, '--', identity],
            capture_output=True, check=True, timeout=3, text=True,
            env={'PATH': '/usr/bin:/bin', 'LC_ALL': 'C'})
        require(len(out.stdout) <= 16_384, 'Docker projection too large')
        return [json.loads(line) for line in out.stdout.splitlines()]

    def container(self, name):
        require(matches(r'[a-zA-Z0-9][a-zA-Z0-9_.-]{0,127}', name), 'invalid provisioned container name')
        rows = self._inspect('container',
            '{{json .Id}}\n{{json .Image}}\n{{json .State.Running}}\n{{json .State.StartedAt}}', name)
        require(len(rows) == 4, 'incomplete container provenance')
        result = Container(*rows)
        require(matches(CONTAINER_ID, result.id) and matches(IMAGE_ID, result.image_id)
                and type(result.running) is bool and type(result.started_at) is str,
                'invalid container provenance')
        return result

    def image(self, image_id):
        require(matches(IMAGE_ID, image_id), 'invalid running image ID')
        rows = self._inspect('image', '{{json .Id}}\n{{json .RepoDigests}}\n'
             '{{json (index .Config.Labels "org.opencontainers.image.revision")}}\n'
             '{{json (index .Config.Labels "org.opencontainers.image.version")}}', image_id)
        require(len(rows) == 4 and rows[0] == image_id and isinstance(rows[1], list),
                'image config ID did not resolve exactly')
        immutable = {ref for ref in rows[1] if matches(BASE_IMAGE, ref)}
        require(len(immutable) == 1 and matches(r'[a-f0-9]{40}', rows[2]) and matches(TAG, rows[3]),
                'missing or ambiguous release provenance')
        return {'image': next(iter(immutable)), 'source_sha': rows[2], 'release_tag': rows[3]}


def observe(binding, *, requested_uuid, challenge, docker, control, health):
    """Call only behind an existing mTLS-authenticated fixed GET dispatcher.

    The dispatcher must reject every request parameter other than service_uuid
    and challenge. Neither is used as a Docker argument or trusted as evidence.
    """
    require(requested_uuid == binding.service_uuid and matches(r'[a-f0-9]{48}', challenge),
            'observation request outside provisioned TEST binding')
    first = control()
    require(first.service_uuid == binding.service_uuid and first.env_uuid == binding.env_uuid
            and first.isolated_base_test is True and first.key_bound_mutations is True
            and matches(BASE_IMAGE, first.configured_image), 'control state not independently admitted')
    live = docker.container(binding.container_name)
    require(live.running and live.started_at, 'Base TEST container is not running')
    image = docker.image(live.image_id)
    checks = health()
    require(type(checks.base_health) is int and checks.base_health == 200
            and type(checks.base_unauthenticated) is int and checks.base_unauthenticated == 401
            and type(checks.base_authenticated) is int and checks.base_authenticated == 200
            and checks.mcp_publication is False, 'Base TEST health is not confirmed')
    require(docker.container(binding.container_name) == live and control() == first,
            'Base TEST changed during observation')
    return {
        'service_uuid': binding.service_uuid, 'env_uuid': binding.env_uuid, 'lane': 'test', 'product': 'base',
        'challenge': challenge,
        'generation': hashlib.sha256((live.id + ':' + live.started_at).encode()).hexdigest(),
        'capabilities': {'base_only_service': True, 'key_bound_mutations': True,
                         'control_env_readback': True, 'docker_observation': True},
        'configured': {'base': first.configured_image}, 'runtime': {'base': image},
        'checks': {'base_health': checks.base_health, 'base_unauthenticated': checks.base_unauthenticated,
                   'base_authenticated': checks.base_authenticated, 'mcp_publication': checks.mcp_publication},
    }
