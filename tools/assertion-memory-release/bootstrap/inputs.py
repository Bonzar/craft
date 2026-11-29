"""Validate deployment inputs, without opening references or installing anything."""
import ipaddress
import re
from pathlib import PurePosixPath
from urllib.parse import urlsplit

FIELDS = {'base_config_ref','visual_config_ref','base_state_dir','visual_state_dir',
          'base_bind','visual_bind','public_origin','base_upstream'}


def literal(value):
    return type(value) is str and bool(value) and not re.search(r'[\x00-\x20\x7f]', value)


def path(value):
    p = PurePosixPath(value)
    return (p.is_absolute() and len(p.parts)>1 and p.root=='/' and '..' not in p.parts
            and str(p)==value and re.fullmatch(r'/[a-zA-Z0-9._/-]+', value))


def endpoint(value):
    if not re.fullmatch(r'(?:127\.0\.0\.1|\[::1\]):[0-9]{1,5}', value):
        raise ValueError('expected a loopback host and numeric port')
    host, port = value.rsplit(':', 1)
    if not 1 <= int(port) <= 65535 or str(int(port))!=port:
        raise ValueError('invalid canonical port')
    return ipaddress.ip_address(host.strip('[]')), int(port)


def validate(inputs):
    if type(inputs) is not dict or inputs.keys()!=FIELDS or not all(map(literal, inputs.values())):
        raise ValueError('unexpected bootstrap inputs')
    dirs = tuple(inputs[x] for x in ('base_state_dir','visual_state_dir'))
    refs = tuple(inputs[x] for x in ('base_config_ref','visual_config_ref'))
    if not all(map(path, dirs+refs)) or len(set(dirs+refs))!=4:
        raise ValueError('state and config references must be distinct absolute paths')
    base,visual=(endpoint(inputs[x]) for x in ('base_bind','visual_bind'))
    if base==visual or inputs['base_upstream']!='http://'+inputs['base_bind']:
        raise ValueError('Visual must route to its matching Base connection')
    origin=urlsplit(inputs['public_origin'])
    if (origin.scheme!='https' or not origin.hostname or origin.username is not None
            or origin.password is not None or origin.path or origin.query or origin.fragment
            or origin.geturl()!=inputs['public_origin']):
        raise ValueError('public origin must be a canonical HTTPS origin')
    return dict(inputs)
