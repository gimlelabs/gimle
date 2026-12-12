"""Read one Odin Research round with the installed Gimle client's credentials."""

import argparse
import json
import os
from uuid import UUID

import httpx

from gimle_client.cli import api_origin


def progress(record: dict) -> dict:
    """Keep notebook text, focus, project details and proposals out of routine polls."""
    fields = ("id", "solved", "round", "previous", "next", "remaining", "paused")
    step_fields = ("team", "phase", "agent", "run", "proof_status", "failed", "status")
    return {
        **{key: record[key] for key in fields if key in record},
        "steps": [
            {key: step[key] for key in step_fields if key in step}
            for step in record["steps"]
        ],
    }


def main() -> None:
    """Fetch only the requested round. Never submit work or follow redirects."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("study", type=UUID)
    parser.add_argument(
        "--full", action="store_true", help="Include the problem and all team notebooks"
    )
    args = parser.parse_args()
    key = os.getenv("GIMLE_API_KEY")
    if not key:
        parser.error("Sign in with a Gimle API key first.")
    try:
        origin = api_origin()
    except ValueError:
        parser.error("Set GIMLE_API_URL to an HTTPS or loopback HTTP origin.")
    try:
        with httpx.Client(
            base_url=origin, timeout=15, follow_redirects=False
        ) as client:
            response = client.get(
                f"/v1/odin/research/{args.study}",
                headers={"Authorization": "Bearer " + key},
            )
            record = response.raise_for_status().json()
    except httpx.HTTPStatusError as error:
        parser.error(f"Study lookup returned HTTP {error.response.status_code}.")
    except (httpx.RequestError, ValueError):
        parser.error("Could not read the study. Check connectivity and configuration.")
    if not isinstance(record, dict) or record.get("id") != str(args.study):
        parser.error("Unexpected study identity.")
    if not isinstance(record.get("steps"), list) or not all(
        isinstance(step, dict) for step in record["steps"]
    ):
        parser.error("Invalid study steps.")
    print(json.dumps(record if args.full else progress(record), ensure_ascii=False))


if __name__ == "__main__":
    main()
