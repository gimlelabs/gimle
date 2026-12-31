"""Role processes survive network outages but stop on denied access."""

import sys
import time
from importlib import metadata

import httpx
import pytest

from gimle_client import odin_runner, worker


@pytest.mark.parametrize("role", ["glitnir", "odin"])
@pytest.mark.parametrize("denied", [401, 403])
def test_reconnect_after_sleep(monkeypatch, capsys, role, denied):
    """Simulate a stale socket, a down API and a revoked key after reconnection."""
    requests = []

    def respond(request):
        requests.append(request)
        if len(requests) <= 3:
            raise httpx.ReadError("offline")
        if len(requests) <= 6:
            return httpx.Response(503)
        if len(requests) == 7:
            return httpx.Response(200, content=b"null")
        return httpx.Response(denied, text="private response")

    original = httpx.Client
    monkeypatch.setattr(
        httpx,
        "Client",
        lambda **kw: original(transport=httpx.MockTransport(respond), **kw),
    )
    monkeypatch.setattr(time, "sleep", lambda _: None)
    monkeypatch.setenv("GIMLE_API_URL", "https://example.test")
    monkeypatch.setattr(worker, "_supports_headless", lambda: True)
    monkeypatch.setattr(odin_runner, "codex_command", lambda: ("codex",))
    monkeypatch.setattr(
        sys, "argv", ["test", "run" if role == "glitnir" else "--codex"]
    )
    main = worker.client_main if role == "glitnir" else odin_runner.main
    assert main(background_key="private-key", stopping=lambda: len(requests) > 9) == 77
    assert len(requests) == 8
    assert requests[0].headers["X-Gimle-Worker-Version"] == metadata.version(
        "gimle-worker"
    )
    assert len({r.content for r in requests[:7]}) == 1
    err = capsys.readouterr().err
    assert "private" not in err and "Setup" in err and "key rejected" in err


def test_receipt_retry_uses_the_same_proof(monkeypatch):
    """Retry delivery without calling Lean a second time."""
    calls = []
    receipts = []

    def evaluate(source: str):
        calls.append(source)
        return worker.Receipt(verdict="rejected", message="invalid proof")

    def respond(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/claim"):
            return httpx.Response(
                200, json={"id": "job", "source": "bad proof", "lease": "x" * 43}
            )
        receipts.append(request.content)
        return httpx.Response(503 if len(receipts) == 1 else 200)

    monkeypatch.setattr(worker, "evaluate", evaluate)
    monkeypatch.setattr(time, "sleep", lambda _: None)
    with httpx.Client(
        base_url="https://example.test", transport=httpx.MockTransport(respond)
    ) as client:
        assert worker.run_once(client, lease="x" * 43)
    assert calls == ["bad proof"]
    assert len(receipts) == 2 and receipts[0] == receipts[1]
