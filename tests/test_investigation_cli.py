"""Check the investigation CLI commands as HTTP translations, without a scientific backend."""

import json
import shlex
import sys
from pathlib import Path
from uuid import uuid4

import httpx
import pytest

from gimle_client import cli


def test_investigation_commands(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    """Preserve values, exact paths, authorization and retries on all investigation operations."""
    key = "test-key"
    monkeypatch.setenv("GIMLE_API_KEY", key)
    monkeypatch.setenv("GIMLE_API_URL", "https://api.example.test")
    client = httpx.Client
    sent = []

    def reply(request: httpx.Request) -> httpx.Response:
        """Return a representative server response without interpreting its contents."""
        assert request.extensions["timeout"]["read"] >= 20
        assert request.headers["authorization"] == "Bearer " + key
        sent.append(
            (
                request.method,
                str(request.url),
                json.loads(request.content) if request.content else {},
            )
        )
        return httpx.Response(200, json={"server": "result"})

    monkeypatch.setattr(
        httpx, "Client", lambda **kw: client(transport=httpx.MockTransport(reply), **kw)
    )
    ref, session, rid = (str(uuid4()) for _ in range(3))
    archive, claim = tmp_path / "data.json", tmp_path / "claim.json"
    archive.write_text('{"name":"case"}')
    claim.write_text('{"property":"output_below","target":"10"}')
    for args, path, fields, write in [
        ("register --example tank", "datasets", {"example": "tank"}, True),
        (
            f"prove {ref} --session-id {session}",
            f"investigations/{ref}/proofs",
            {"session_id": session},
            True,
        ),
        (f"proof {ref} {session}", f"investigations/{ref}/proofs/{session}", {}, False),
        (f"discover {ref}", "discover", {"dataset_id": ref}, True),
        (
            f"create --discovery-id {ref} --example tank",
            "investigations",
            {"discovery_id": ref, "example": "tank"},
            True,
        ),
        (
            f"create --archive {shlex.quote(str(archive))} --claim {shlex.quote(str(claim))}",
            "investigations",
            {
                "archive": json.loads(archive.read_text()),
                "claim": json.loads(claim.read_text()),
            },
            True,
        ),
        (
            f"verify {ref} --session-id {session}",
            "verify",
            {"investigation_id": ref, "session_id": session},
            False,
        ),
        (
            f"design {ref} --max-queries 2",
            "experiments/design",
            {"investigation_id": ref, "max_queries": 2},
            True,
        ),
        (f"evidence {ref}", f"experiments/designs/{ref}/evidence", {}, False),
        (f"start {ref}", f"experiments/designs/{ref}/sessions", {}, True),
        (
            f"observe {session} --expected-revision 0 --query-id flow_150 --unit Lpm --value 11.7",
            f"experiments/sessions/{session}/observe",
            {
                "expected_revision": 0,
                "query_id": "flow_150",
                "unit": "Lpm",
                "value": "11.7",
            },
            True,
        ),
        (
            f"get {ref} --session-id {session}",
            f"investigations/{ref}?session_id={session}",
            {},
            False,
        ),
    ]:
        argv = ["gimle", "investigation", *shlex.split(args)]
        if write:
            argv.extend(["--request-id", rid])
            fields["request_id"] = rid
        monkeypatch.setattr(sys, "argv", argv)
        assert cli.main() == 0
        output = capsys.readouterr()
        assert json.loads(output.out) == {"server": "result"} and key not in output.err
        assert sent.pop() == (
            "POST" if fields else "GET",
            "https://api.example.test/v1/" + path,
            fields,
        )


def test_bad_archive(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    """Reject invalid JSON locally without printing credentials or inputs."""
    monkeypatch.setenv("GIMLE_API_KEY", "never-print-me")
    monkeypatch.setenv("GIMLE_API_URL", "https://api.example.test")
    path = tmp_path / "archive.json"
    path.write_text("invalid contents")
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "gimle",
            "investigation",
            "create",
            "--archive",
            str(path),
            "--claim",
            str(path),
        ],
    )
    assert cli.main() == 2
    output = capsys.readouterr()
    assert "Invalid JSON" in output.err and not output.out
    assert "never-print-me" not in output.err and "invalid contents" not in output.err
