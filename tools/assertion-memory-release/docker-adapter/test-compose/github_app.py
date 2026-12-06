import base64
import ctypes
import ctypes.util
import hashlib
import json
import os
from pathlib import Path
import re
import stat
import time
from urllib.error import HTTPError, URLError
from urllib.request import HTTPRedirectHandler, Request, build_opener

REPO = "Bonzar/craft"
API = "https://api.github.com"
TEST = ("configured-release-base-test", "configured-release-visual-test")


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def private_file(path):
    fd = os.open(path, os.O_NOFOLLOW | os.O_NONBLOCK | os.O_RDONLY)
    with os.fdopen(fd, "rb") as source:
        info = os.fstat(source.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_uid != os.geteuid() or stat.S_IMODE(info.st_mode) != 0o600:
            raise ValueError("secret input must be a regular owner-only 0600 file")
        raw = source.read(128 * 1024 + 1)
        if len(raw) > 128 * 1024:
            raise ValueError("secret input exceeds size limit")
        return raw

def b64(data):
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def app_jwt(app):
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import padding, rsa

    try:
        key = serialization.load_pem_private_key(app["private_key_pem"].encode("ascii"), None)
    except (ValueError, TypeError):
        raise ValueError("invalid GitHub App private key") from None
    if not isinstance(key, rsa.RSAPrivateKey) or key.key_size < 2048:
        raise ValueError("expected GitHub App RSA private key")
    now = int(time.time())
    head = b64(b'{"alg":"RS256","typ":"JWT"}')
    body = b64(json.dumps({"iat": now - 60, "exp": now + 480, "iss": app["client_id"]}).encode())
    unsigned = f"{head}.{body}".encode("ascii")
    sig = key.sign(unsigned, padding.PKCS1v15(), hashes.SHA256())
    return f"{head}.{body}.{b64(sig)}"


def github(method, endpoint, token, payload=None, missing=False):
    request = Request(API + endpoint, method=method,
                      data=None if payload is None else json.dumps(payload).encode(),
                      headers={"Authorization": "Bearer " + token, "Accept": "application/vnd.github+json",
                               "Content-Type": "application/json", "User-Agent": "configured-release-bootstrap"})
    try:
        with build_opener(NoRedirect).open(request, timeout=15) as response:
            raw = response.read(128 * 1024 + 1)
            if len(raw) > 128 * 1024:
                raise ValueError("GitHub response exceeds bound")
            return json.loads(raw) if raw else {}
    except HTTPError as error:
        if missing and error.code == 404:
            return None
        raise ValueError(f"GitHub {method} {endpoint}: HTTP {error.code}") from None
    except (URLError, TimeoutError, json.JSONDecodeError):
        raise ValueError(f"GitHub {method} {endpoint}: transport or protocol error") from None


def seal(message, key):
    public = base64.b64decode(key, validate=True)
    if len(public) != 32:
        raise ValueError("invalid Environment encryption key")
    library = "/bootstrap/lib/libsodium.so.23" if Path("/bootstrap/lib/libsodium.so.23").is_file() else ctypes.util.find_library("sodium")
    if library is None:
        raise ValueError("libsodium runtime unavailable")
    sodium = ctypes.CDLL(library)
    sodium.crypto_box_seal.argtypes = [
        ctypes.c_void_p, ctypes.c_char_p, ctypes.c_ulonglong, ctypes.c_char_p
    ]
    sodium.crypto_box_seal.restype = ctypes.c_int
    if sodium.sodium_init() < 0:
        raise ValueError("libsodium initialization failed")
    encrypted = ctypes.create_string_buffer(len(message) + 48)
    if sodium.crypto_box_seal(encrypted, message, len(message), public) != 0:
        raise ValueError("Environment encryption failed")
    return base64.b64encode(encrypted.raw).decode("ascii")
