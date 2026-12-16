"""Approve a desktop session without putting credentials in a browser URL."""

import json
import re
import socket
import time
import webbrowser

import httpx

PRODUCTION = "https://api.gimlelabs.com"
SITES = {
    PRODUCTION: "https://app.gimlelabs.com",
    "https://staging-api.gimlelabs.com": "https://staging-app.gimlelabs.com",
}
PREFIXES = {"api": "gimle_", "odin": "gimle_odin_", "glitnir": "gimle_worker_"}


def validate_bundle(value: object) -> dict[str, str]:
    """Accept only the expected roles and credential formats."""
    if (
        not isinstance(value, dict)
        or "api" not in value
        or any(
            name not in PREFIXES
            or not isinstance(key, str)
            or not re.fullmatch(PREFIXES[name] + r"[a-zA-Z0-9_-]{43}", key)
            for name, key in value.items()
        )
    ):
        raise ValueError("Invalid Gimle sign-in. Run gimle login again.")
    return value


def authorize(origin: str, channel: socket.socket | None = None) -> dict[str, str]:
    """Open the fixed account URL and poll only the initiating API."""
    url = SITES[origin] + "/signin?section=connect"
    with httpx.Client(base_url=origin, timeout=10, follow_redirects=False) as client:
        start = client.post("/v1/device").raise_for_status().json()
        if (
            not isinstance(start, dict)
            or not re.fullmatch(r"[A-F0-9]{4}(-[A-F0-9]{4}){2}", str(start.get("code")))
            or not re.fullmatch(r"[a-zA-Z0-9_-]{43}", str(start.get("secret")))
        ):
            raise ValueError("Invalid Gimle sign-in request.")
        code = start["code"]
        deadline = time.monotonic() + 300
        if channel is not None:
            channel.sendall((code + "\n").encode())
        else:
            print(
                f"Enter {code} at {url} within five minutes. Never share this code.",
                flush=True,
            )
            webbrowser.open(url)
        while time.monotonic() < deadline:
            time.sleep(3)
            response = client.post(
                "/v1/device/token",
                headers={"Authorization": "Bearer " + start["secret"]},
            )
            if response.status_code == 202:
                continue
            if response.status_code == 409:
                raise ValueError(
                    "Revoke an unused worker in Setup before signing in again."
                )
            if response.status_code == 400:
                break
            return validate_bundle(response.raise_for_status().json())
        raise ValueError("Sign-in expired. Start again with gimle login.")


def saved_bundle(value: str) -> dict[str, str]:
    """Read an atomic OS-store entry without displaying malformed input."""
    try:
        return validate_bundle(json.loads(value))
    except json.JSONDecodeError:
        raise ValueError("Invalid saved sign-in. Run gimle login again.") from None
