"""A worker may outlive its lease while checking Lean."""

import json

import httpx
import pytest

from gimle_client import worker
from gimle_client.protocol import Receipt


@pytest.mark.parametrize(
    "status,detail",
    [
        (404, "Unknown lease"),
        (409, "Lease is no longer active"),
        (401, "Unauthorized"),
        (404, "Not Found"),
    ],
)
def test_completion_after_timeout(monkeypatch, status, detail):
    """Continue polling only after a recognized stale lease response."""
    claims = []

    def respond(request):
        if request.url.path.endswith("/claim"):
            claims.append(request.read())
            return httpx.Response(
                200,
                json={
                    "id": "job",
                    "source": "example",
                    "lease": json.loads(request.content)["lease"],
                },
            )
        if len(claims) == 1:
            return httpx.Response(status, json={"detail": detail})
        return httpx.Response(200, json={"state": "completed"})

    monkeypatch.setattr(
        worker,
        "evaluate",
        lambda source: Receipt(verdict="unavailable", message="test"),
    )
    with httpx.Client(
        base_url="https://example.org", transport=httpx.MockTransport(respond)
    ) as client:
        if detail in ("Unauthorized", "Not Found"):
            with pytest.raises(httpx.HTTPStatusError):
                worker.run_once(client)
            return
        assert worker.run_once(client) is False
        assert worker.run_once(client)
        assert claims[0] != claims[1]
