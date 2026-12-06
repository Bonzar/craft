"""Nonroot fixed-command frontend. Actual authorization stays in the broker."""
import argparse
import json
import os
import sys

from broker import chunks, exchange, COMMAND_DENIED
import visual_auth


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("product", choices=("base-test", "base-prod", "visual-test", "visual-prod"))
    parser.add_argument("socket")
    args = parser.parse_args()
    command = os.environ.get("SSH_ORIGINAL_COMMAND", "")
    prefix = ()
    if args.product == "base-test":
        allowed = command == "configured-base-test"
    elif args.product == "base-prod":
        allowed = command == "configured-prod-receive"
    else:
        match = visual_auth.COMMAND.fullmatch(command)
        allowed = match is not None and match[1] == args.product.removeprefix("visual-")
        if allowed:
            prefix = ((command + "\n").encode("ascii"),)
    if os.geteuid() != 0 and allowed:
        from itertools import chain
        try:
            receipt = exchange(args.socket, chain(prefix, chunks(sys.stdin.buffer)))
            print(json.dumps(receipt, separators=(",", ":")))
            return int(receipt.get("status") == "rejected")
        except (OSError, ValueError):
            pass
    print(json.dumps(COMMAND_DENIED, separators=(",", ":")))
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
