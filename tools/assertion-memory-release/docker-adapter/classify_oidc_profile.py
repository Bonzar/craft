"""Print only the signature-verified profile of the protected direct job."""
import os
from pathlib import Path
import sys

from probe_oidc import DESCRIPTOR, identity_token

portainer = Path(__file__).resolve().parents[1] / "oci/coolify/bootstrap/portainer"
sys.path.insert(0, str(portainer))
from base_test_oidc import classify_direct


if __name__ == "__main__":
    try:
        result = classify_direct(identity_token(os.environ), DESCRIPTOR, revision=os.environ["GITHUB_SHA"])
    except Exception:
        result = "mismatch"
    print(result)
    raise SystemExit(0 if result in ("self", "absent") else 1)
