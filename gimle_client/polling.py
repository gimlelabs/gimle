"""Common connection policy for the two personal worker roles."""

import os
import secrets
import sys
import time
from collections.abc import Callable
from importlib import metadata

import httpx

TRANSIENT = {429, 500, 502, 503, 504}


def worker_headers(key: str) -> dict[str, str]:
    """Report the installed distribution without changing legacy claim payloads."""
    headers = {"Authorization": "Bearer " + key}
    try:
        headers["X-Gimle-Worker-Version"] = metadata.version("gimle-worker")
    except metadata.PackageNotFoundError:
        pass
    return headers


def poll(
    role: str,
    attempt: Callable[[str], bool],
    *,
    once: bool,
    stopping: Callable[[], bool] | None,
) -> int:
    """Back off after outages, honoring drain requests and permanent denials."""
    delay = 2
    lease = secrets.token_urlsafe(32)
    while not stopping or not stopping():
        try:
            worked = attempt(lease)
        except (httpx.TransportError, httpx.HTTPStatusError) as error:
            if isinstance(error, httpx.HTTPStatusError):
                status = error.response.status_code
                if status in (401, 403):
                    print(
                        f"{role} key rejected. Check access and replace the key in Setup.",
                        file=sys.stderr,
                    )
                    return os.EX_NOPERM
                # Odin rejects late reports after an assignment expires.
                stale = status == 409 and role == "Odin"
                if status not in TRANSIENT and not stale:
                    raise
            if once:
                raise
            # A claim may have been accepted even when its reply was lost.
            # Never reuse a lease after starting a job or delivering a report.
            if not error.request.url.path.endswith("/claim"):
                lease = secrets.token_urlsafe(32)
            print(f"{role} request failed. Retrying in {delay}s.", file=sys.stderr)
            pause = delay
            delay = min(delay * 2, 60)
        else:
            if once:
                return 0
            lease = secrets.token_urlsafe(32)
            delay = 2
            pause = 0 if worked else (3 if role == "Odin" else 2)
        for _ in range(pause):
            if stopping and stopping():
                return 0
            time.sleep(1)
    return 0
