"""Read current limits on demand in the operator's own Cloud session."""
import argparse
import json
import shutil
import signal
import subprocess
import time


RESERVE_PERCENT = 20


class QuotaUnavailable(Exception):
    """The client started but could not obtain account limits."""


def unavailable(reason=None):
    # Never forward raw errors, account details or a partial set of limits.
    result = {"status": "unknown", "reservePercent": RESERVE_PERCENT, "windows": []}
    if reason:
        result["reason"] = reason
    return result


def _window(raw, now, received):
    if not isinstance(raw, dict):
        return None
    minutes = raw.get("windowDurationMins")
    reset = raw.get("resetsAt")
    used = raw.get("usedPercent")
    if (type(minutes) is not int or minutes <= 0 or type(reset) is not int
            or type(used) not in (int, float) or not 0 <= used <= 100
            or not now <= received < reset < now + minutes * 60):
        return None
    elapsed = minutes * 60 - (reset - now)
    projected = used * (minutes * 60) / elapsed
    return {"minutes": minutes, "remainingPercent": int(100 - used),
            "resetAt": reset, "projectedRemainingPercent": max(0, int(100 - projected))}


def assess(response, now, received=None):
    """All supplied limits must permit an estimate. Never expose account or bucket IDs."""
    if not isinstance(response, dict):
        return unavailable()
    if received is None:
        received = now
    allowed = response.get("ordinaryUsageAllowed")
    limits = response.get("rateLimitsByLimitId")
    hold = allowed is False
    incomplete = allowed is not True or (limits is not None and not isinstance(limits, dict))
    snapshots = [response.get("rateLimits")]
    if isinstance(limits, dict):
        snapshots.extend(limits.values())

    windows = []
    for limit in snapshots:
        if not isinstance(limit, dict):
            incomplete = True
            continue
        if limit.get("spendControlReached") or limit.get("rateLimitReachedType"):
            hold = True
        individual = limit.get("individualLimit")
        if individual is not None:
            # This limit has a reset time but no period start or duration.
            # We can see an exhausted reserve, never infer a sustainable rate.
            incomplete = True
            if isinstance(individual, dict):
                remaining = individual.get("remainingPercent")
                if type(remaining) is int and 0 <= remaining <= RESERVE_PERCENT:
                    hold = True
        for key in ("primary", "secondary"):
            raw = limit.get(key)
            if raw is None and key == "secondary":
                continue
            window = _window(raw, now, received)
            if window is None:
                incomplete = True
                continue
            if window["projectedRemainingPercent"] <= RESERVE_PERCENT:
                hold = True
            # The legacy snapshot commonly mirrors one entry in the map.
            if window not in windows:
                windows.append(window)

    result = unavailable()
    if not incomplete:
        result.update(status="estimate", windows=windows)
    if hold:
        result["status"] = "hold"
    return result


def _read(proc):
    def call(method, idx=None, params=None):
        data = {"method": method}
        if idx is not None:
            data["id"] = idx
        if params is not None:
            data["params"] = params
        proc.stdin.write(json.dumps(data) + "\n")
        proc.stdin.flush()
        if idx is None:
            return
        for line in proc.stdout:
            answer = json.loads(line)
            if answer.get("id") == idx:
                if "error" in answer:
                    if method == "account/rateLimits/read":
                        raise QuotaUnavailable()
                    raise OSError("client initialization failed")
                if "result" not in answer:
                    raise ValueError("missing result")
                return answer["result"]
        raise EOFError()

    call("initialize", 1, {"clientInfo": {"name": "staffing-read-only", "version": "1.0"}})
    call("initialized")
    # Bound the sample by the actual request, excluding CLI initialization.
    # Using the receipt time as the start can make slow replies look cheaper.
    start = int(time.time())
    data = call("account/rateLimits/read", 2)
    return data, start, int(time.time())


def capacity(executable):
    """No thread start, login, write or credit action. Stop the transient CLI."""
    def timeout(*unused):
        raise TimeoutError()
    previous = signal.signal(signal.SIGALRM, timeout)
    try:
        with subprocess.Popen([executable, "app-server", "--stdio"], text=True,
                              stdin=subprocess.PIPE, stdout=subprocess.PIPE, cwd="/tmp",
                              stderr=subprocess.DEVNULL) as proc:
            try:
                signal.alarm(22)
                summary = assess(*_read(proc))
                return unavailable("incomplete") if summary["status"] == "unknown" else summary
            finally:
                signal.alarm(0)
                proc.stdin.close()
                try:
                    proc.wait(2)
                except subprocess.TimeoutExpired:
                    proc.terminate()
                    try:
                        proc.wait(2)
                    except subprocess.TimeoutExpired:
                        proc.kill()
    except QuotaUnavailable:
        return unavailable("quota_unavailable")
    except (OSError, EOFError):
        return unavailable("client_unavailable")
    except (ValueError, TypeError, AttributeError, OverflowError):
        return unavailable("invalid_reply")
    finally:
        signal.signal(signal.SIGALRM, previous)


def main():
    argparse.ArgumentParser(description=__doc__).parse_args()
    cli = shutil.which("codex")
    summary = capacity(cli) if cli else unavailable("client_unavailable")
    print(json.dumps(summary, separators=(",", ":")))
    return {"estimate": 0, "hold": 1, "unknown": 2}[summary["status"]]


if __name__ == "__main__":
    raise SystemExit(main())
