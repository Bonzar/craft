"""Read only the optional private resolvers for the inner Docker network."""
from ipaddress import ip_address, ip_network
import json
import sys

from advance import no_duplicates

PRIVATE_NETWORKS = tuple(map(ip_network, (
    '10.0.0.0/8', '172.16.0.0/12', '192.168.0.0/16', 'fc00::/7',
)))


def inner_dns(config):
    if 'inner_dns' not in config:
        return ()
    values = config['inner_dns']
    if type(values) is not list or not 1 <= len(values) <= 3:
        raise ValueError('expected one to three private resolvers')
    out = []
    for value in values:
        if type(value) is not str or '%' in value:
            raise ValueError('expected literal IP address')
        ip = ip_address(value)
        if not any(ip in net for net in PRIVATE_NETWORKS):
            raise ValueError('expected private resolver address')
        out.append(str(ip))
    if len(set(out)) != len(out):
        raise ValueError('duplicate resolver')
    return tuple(out)


if __name__ == '__main__':
    try:
        with open('/run/craft-manager.json') as f:
            config = json.load(f, object_pairs_hook=no_duplicates)
        for dns in inner_dns(config):
            print(dns)
    except (OSError, ValueError, TypeError):
        sys.exit('Invalid or unreadable optional inner_dns configuration')
