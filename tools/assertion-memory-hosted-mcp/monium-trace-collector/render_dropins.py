"""Output reviewed config text only; no filesystem/devices/cloud access."""
import re

PROJECTS = {"test": "monkqtd8gcc63d2qvsm8", "prod": "monmr1v8fq060idasqvb"}


def render(release, versions):
    if not re.fullmatch(r"[0-9a-f]{64}", release):
        raise ValueError("invalid release digest")
    if set(versions) != set(PROJECTS) or len(set(versions.values())) != 2:
        raise ValueError("expected both distinct pinned versions")
    base = "/etc/assertion-monium"
    logs = f"{base}/logs-releases/{release}"
    out = {}
    for lane, project in PROJECTS.items():
        pin = versions[lane]
        if not re.fullmatch(r"[0-9a-z]{20}", pin):
            raise ValueError("invalid Lockbox version")
        out[f"assertion-monium-traces@{lane}.service"] = (
            "[Service]\n"
            f"LoadCredentialEncrypted=monium-logs-{lane}:{base}/credentials/{lane}/{pin}.cred\n"
            f"Environment=MONIUM_LOGS_PROJECT={project}\n"
            "ExecStart=\n"
            f"ExecStart=/usr/bin/python3 -I {logs}/credential_exec.py {lane} "
            f"--config={base}/traces-common.yaml --config={base}/traces-{lane}.yaml "
            f"--config={logs}/logs-common.opt-in.json --config={logs}/logs-{lane}.opt-in.json "
            f"--config={logs}/logs-application-auth.json\n")
    return out
