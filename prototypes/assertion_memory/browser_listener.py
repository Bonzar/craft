"""Prototype: run a separate browser-only ASGI service in the Base process."""
import asyncio
from contextlib import asynccontextmanager, contextmanager
from ipaddress import IPv4Address, IPv4Network
import re
import socket

import uvicorn

_POLL = 0.025
_START = 8.0
_STOP = 3.0

class _SideServer(uvicorn.Server):
    # Only the main Base server owns operating-system signal registration.
    @contextmanager
    def capture_signals(self):
        yield

    def install_signal_handlers(self):
        # Older available uvicorn entrypoint uses this method instead.
        pass

_PRIVATE_NETWORKS = tuple(map(IPv4Network, ('10.0.0.0/8', '172.16.0.0/12', '192.168.0.0/16')))
_SERVICE_ALIAS = re.compile(r'[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?')


def _is_private_address(address):
    return any(network.network_address < address < network.broadcast_address for network in _PRIVATE_NETWORKS)


def validate_browser_service_host(host):
    if type(host) is str:
        try:
            address = IPv4Address(host)
        except ValueError:
            if (_SERVICE_ALIAS.fullmatch(host) and any('a' <= c <= 'z' for c in host)
                    and host != 'localhost' and not re.fullmatch(r'0x[0-9a-f]+', host)):
                return host
        else:
            if _is_private_address(address):
                return host
    raise ValueError('expected a private Base browser IPv4 address or single-label service alias')


def _browser_bind_address(host):
    validate_browser_service_host(host)
    # Resolve exactly once; never hand a mutable name back to bind().
    addresses = {
        info[4][0] for info in socket.getaddrinfo(host, None, socket.AF_INET, socket.SOCK_STREAM)
    }
    if len(addresses) != 1 or not _is_private_address(IPv4Address(next(iter(addresses)))):
        raise ValueError('expected Base browser service host to resolve to one private IPv4 address')
    return next(iter(addresses))


def _prepare_socket(port, *, service_host=None):
    address = '127.0.0.1' if service_host is None else _browser_bind_address(service_host)
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        sock.bind((address, port))
        sock.setblocking(False)
        return sock
    except BaseException:
        sock.close()
        raise

def _prepare_server(app):
    return _SideServer(uvicorn.Config(
        app, host='127.0.0.1', lifespan='on', proxy_headers=False,
        access_log=False, log_level='warning', workers=1, timeout_graceful_shutdown=2,
    ))

@asynccontextmanager
async def browser_listener(app, port, *, on_failure=None, service_host=None,
                           _bind=_prepare_socket, _server=_prepare_server):
    """Own socket and child lifecycle; trusted config must pin the actual port."""
    if not callable(app) or type(port) is not int or not 1024 <= port <= 65535:
        raise ValueError('invalid Base browser listener binding')
    binding = _bind(port) if service_host is None else _bind(port, service_host=service_host)
    with binding as listener:
        server = _server(app)
        stopping = False

        async def run():
            try:
                await server.serve(sockets=[listener])
                if not stopping:
                    raise RuntimeError('Base browser listener stopped before normal shutdown')
            except BaseException:
                if not stopping and on_failure is not None:
                    on_failure()
                raise

        async with asyncio.TaskGroup() as group:
            task = group.create_task(run(), name='base-browser-listener')
            try:
                async with asyncio.timeout(_START):
                    while not server.started:
                        await asyncio.sleep(_POLL)
                yield
            finally:
                stopping = True
                server.should_exit = True
                try:
                    async with asyncio.timeout(_STOP):
                        await asyncio.shield(task)
                except (TimeoutError, asyncio.CancelledError):
                    task.cancel()
                    raise
