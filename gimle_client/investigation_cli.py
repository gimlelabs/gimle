"""HTTP client for the investigation operations."""

import argparse
import json
import sys
from pathlib import Path
from uuid import UUID, uuid4

import httpx


def add_commands(commands: argparse._SubParsersAction) -> None:
    """Expose the investigation API without importing any server code."""
    actions = commands.add_parser(
        "investigation", help="Check a claim and plan measurements through the API"
    ).add_subparsers(dest="operation", required=True)
    register = actions.add_parser("register", help="Register observations or a replay")
    source = register.add_mutually_exclusive_group(required=True)
    source.add_argument("--example", choices=("battery", "tank"))
    source.add_argument("--dataset", type=Path, metavar="JSON")
    discover = actions.add_parser("discover", help="Rank recorded alternatives")
    discover.add_argument("dataset_id", type=UUID)
    create = actions.add_parser(
        "create", help="Bind a question to a discovery or simulation table"
    )
    origin = create.add_mutually_exclusive_group(required=True)
    origin.add_argument("--discovery-id", type=UUID)
    origin.add_argument("--archive", type=Path, metavar="JSON")
    question = create.add_mutually_exclusive_group(required=True)
    question.add_argument("--example", choices=("battery", "tank"))
    question.add_argument("--claim", type=Path, metavar="JSON")
    verify = actions.add_parser("verify", help="Check the original or updated claim")
    get = actions.add_parser("get", help="Read an investigation and optional session")
    prove = actions.add_parser(
        "prove", help="Recompute a supported study and check a conditional Lean proof"
    )
    proof = actions.add_parser("proof", help="Read a proof run and its checked source")
    proof.add_argument("investigation_id", type=UUID)
    proof.add_argument("run_id", type=UUID)
    for action in (verify, get, prove):
        action.add_argument("investigation_id", type=UUID)
        action.add_argument("--session-id", type=UUID)
    design = actions.add_parser("design", help="Find a bounded measurement plan")
    design.add_argument("investigation_id", type=UUID)
    design.add_argument("--max-queries", required=True, type=int)
    evidence = actions.add_parser(
        "evidence", help="Recheck the plan and return evidence"
    )
    start = actions.add_parser("start", help="Start a measurement session")
    for action in (evidence, start):
        action.add_argument("design_id", type=UUID)
    observe = actions.add_parser("observe", help="Record a requested measurement")
    observe.add_argument("session_id", type=UUID)
    observe.add_argument("--expected-revision", type=int, required=True)
    observe.add_argument("--query-id", required=True)
    observe.add_argument("--unit", required=True)
    observe.add_argument(
        "--value", required=True, help="Decimal text in the requested unit"
    )
    for write in (register, discover, create, design, start, observe, prove):
        write.add_argument(
            "--request-id", type=UUID, help="Reuse this UUID for an exact retry"
        )


def _field(value: object) -> object:
    """Read JSON files verbatim as objects and encode UUID arguments as strings."""
    if isinstance(value, Path):
        try:
            payload = json.loads(value.read_text(encoding="utf-8"))
        except (UnicodeError, ValueError) as exc:
            raise ValueError(f"Invalid JSON in {value}") from exc
        if not isinstance(payload, dict):
            raise TypeError(f"Expected a JSON object in {value}")
        return payload
    return str(value) if isinstance(value, UUID) else value


def run(client: httpx.Client, key: str, args: argparse.Namespace) -> dict:
    """Submit one HTTP request. Keep stdout machine-readable on successful writes."""
    fields = {
        name: _field(value)
        for name, value in vars(args).items()
        if name not in ("command", "operation") and value is not None
    }
    paths = {
        "register": "/v1/datasets",
        "discover": "/v1/discover",
        "create": "/v1/investigations",
        "verify": "/v1/verify",
        "design": "/v1/experiments/design",
        "evidence": "/v1/experiments/designs/{design_id}/evidence",
        "start": "/v1/experiments/designs/{design_id}/sessions",
        "observe": "/v1/experiments/sessions/{session_id}/observe",
        "get": "/v1/investigations/{investigation_id}",
        "prove": "/v1/investigations/{investigation_id}/proofs",
        "proof": "/v1/investigations/{investigation_id}/proofs/{run_id}",
    }
    template = paths[args.operation]
    path = template.format(**fields)
    headers = {"Authorization": "Bearer " + key}
    for name in ("design_id", "session_id", "investigation_id", "run_id"):
        if "{" + name + "}" in template:
            del fields[name]
    if hasattr(args, "request_id"):
        fields["request_id"] = str(args.request_id or uuid4())
        print(f"Request ID: {fields['request_id']}", file=sys.stderr)
    if args.operation in ("get", "evidence", "proof"):
        response = client.get(path, headers=headers, params=fields, timeout=60)
    else:
        response = client.post(path, headers=headers, json=fields, timeout=60)
    if response.status_code in {403, 409, 422}:
        try:
            error = response.json()
        except ValueError:
            error = None
        if isinstance(error, dict) and isinstance(error.get("detail"), str):
            print(json.dumps(error["detail"]), file=sys.stderr)
    response.raise_for_status()
    return response.json()
