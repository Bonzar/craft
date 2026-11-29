"""Render versioned JSON-as-YAML cloud-config for one new, dedicated YC VM."""
import json
from pathlib import PurePosixPath
import re

from deployment_templates import render, safe_path
from provision_consumer import DIRECTORY
from receiver_pair_port import FreshHost

CONFIG_ROOT = "/etc/assertion-memory-pair"
BUNDLE = CONFIG_ROOT + "/" + DIRECTORY
UNIT = "/etc/systemd/system/assertion-memory-pair.service"
SITE = "/etc/nginx/conf.d/assertion-memory-pair.conf"
PIN = CONFIG_ROOT + "/controller.sha256"
STAGED_SITE = CONFIG_ROOT + "/nginx-site.conf"


def fresh_context(spec):
    """Use only the trusted deployment spec, never request-controlled settings."""
    render(spec)
    return FreshHost(spec.copy(), BUNDLE, 0)


def cloud_config(spec, *, hostname, cert_file, key_file, controller_pins):
    files = render(spec)
    if type(hostname) is not str or not re.fullmatch(
        r"[a-z0-9](?:[a-z0-9.-]{0,251}[a-z0-9])?", hostname
    ) or "." not in hostname or any(not label or len(label) > 63 or
                                   label.startswith("-") or label.endswith("-")
                                   for label in hostname.split(".")):
        raise ValueError("expected canonical TLS hostname")
    cert, key = map(safe_path, (cert_file, key_file))
    if cert == key or any(not p.startswith("/etc/") for p in (cert, key)):
        raise ValueError("expected distinct provisioned TLS file references")
    control = spec["controller_root"]
    prefix = control + "/tools/assertion-memory-release/"
    required = {prefix+"bootstrap/"+name+".py" for name in (
        "supervisor_pair", "receiver_pair_port", "provision_consumer", "new_host"
    )}
    if type(controller_pins) is not dict or not required <= controller_pins.keys():
        raise ValueError("trusted offline controller inventory required")
    for path, digest in controller_pins.items():
        if (not safe_path(path).startswith(control+"/") or
                PurePosixPath(path).suffix not in (".py", ".json", ".txt") or
                type(digest) is not str or not re.fullmatch("[0-9a-f]{64}", digest)):
            raise ValueError("invalid offline controller inventory entry")
    def entry(path, content, mode="0644"):
        return dict(path=path, content=content, owner="root:root", permissions=mode)
    entries = [entry(BUNDLE+"/"+name, contents) for name, contents in sorted(files.items())]
    entries += [
                entry(PIN, "".join(f"{controller_pins[p]}  {p}\n" for p in sorted(controller_pins))),
                entry(STAGED_SITE, f"""server {{
    listen 443 ssl;
    server_name {hostname};
    ssl_certificate {cert};
    ssl_certificate_key {key};
    include {BUNDLE}/assertion-memory-pair-locations.conf;
    location / {{ return 404; }}
}}
""")]
    # Single fixed operator-supplied boot action, never produced by CI artifacts.
    # Do not start the app: the admitted first pair transaction starts it.
    boot = ("set -eu\n"
            f"/usr/bin/sha256sum --check --strict --status {PIN}\n"
            f"/usr/bin/test ! -e {spec['pair_root']}\n"
            f"/usr/bin/test ! -L {spec['pair_root']}\n"
            f"/usr/bin/test ! -e {UNIT}\n/usr/bin/test ! -L {UNIT}\n"
            f"/usr/bin/test ! -e {SITE}\n/usr/bin/test ! -L {SITE}\n"
            f"/usr/bin/install -o root -g root -m 0644 {BUNDLE}/assertion-memory-pair.service {UNIT}\n"
            f"/usr/bin/install -o root -g root -m 0644 {STAGED_SITE} {SITE}\n"
            f"if ! /usr/sbin/nginx -t; then /usr/bin/rm -f {SITE} {UNIT}; exit 1; fi\n"
            "/usr/bin/systemctl daemon-reload\n"
            "/usr/bin/systemctl enable assertion-memory-pair.service\n"
            "/usr/bin/systemctl reload-or-restart nginx.service\n")
    return "#cloud-config\n" + json.dumps(
        {"write_files": entries, "runcmd": [["/bin/sh", "-c", boot]]},
        indent=2, sort_keys=True) + "\n"


if __name__ == "__main__":
    import argparse
    from pathlib import Path

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("trusted_declaration", type=Path)
    args = parser.parse_args()
    declaration = json.loads(args.trusted_declaration.read_text(encoding="utf-8"))
    print(cloud_config(**declaration), end="")
