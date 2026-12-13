"""Research reports expose the proof graph without exporting private notes."""

import os
import sys
from pathlib import Path
from uuid import uuid4

import httpx
import pytest

from gimle_client import cli
from gimle_client.report import render_report


def study() -> dict:
    """A partially complete round with a reused lemma and a retry."""
    first = str(uuid4())
    return {
        "id": str(uuid4()),
        "round": 2,
        "solved": 0,
        "problem": "private question",
        "notebooks": {"A": "private notes"},
        "memory": [{"text": "private data"}],
        "plan": {"objective": "∀ n : Nat, n < n + 1"},
        "graph": [
            {
                "theorem": "base",
                "proposition": "True",
                "status": "verified",
                "run": first,
                "reuse_run": first,
                "depends_on": [],
            },
            {
                "theorem": "step",
                "proposition": "1 < 2",
                "status": "running",
                "run": str(uuid4()),
                "previous_run": str(uuid4()),
                "depends_on": ["base"],
            },
            {
                "theorem": "finish",
                "proposition": "∀ n : Nat, n < n + 1",
                "status": "waiting",
                "run": None,
                "depends_on": ["base", "step"],
            },
        ],
    }


def test_report_cli(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """A single owner request writes a portable snapshot without overwriting files."""
    data = study()

    def respond(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/v1/odin/research/" + data["id"]
        assert request.headers["authorization"] == "Bearer test-secret"
        return httpx.Response(200, json=data)

    client = httpx.Client
    monkeypatch.setattr(
        httpx,
        "Client",
        lambda **kw: client(transport=httpx.MockTransport(respond), **kw),
    )
    monkeypatch.setenv("GIMLE_API_KEY", "test-secret")
    monkeypatch.setenv("GIMLE_API_URL", "https://example.test")
    out = tmp_path / "report.html"
    monkeypatch.setattr(
        sys, "argv", ["gimle", "odin", "report", data["id"], "--output", str(out)]
    )
    assert cli.main() == 0
    html = out.read_text()
    if os.name == "posix":
        assert out.stat().st_mode & 0o077 == 0
    assert "private" not in html and "test-secret" not in html
    assert "Objective open" in html and "Reused" in html
    assert data["graph"][1]["previous_run"] in html
    assert "1 &lt; 2" in html and "finish" in html
    assert 'src="http' not in html
    out.write_text("keep")
    assert cli.main() == 1 and out.read_text() == "keep"


def test_escape_and_empty() -> None:
    """No synthetic nodes or invented proof links when no graph was scheduled."""
    data = study()
    data["graph"] = []
    data["plan"]["objective"] = "</script><img src=x>"
    html = render_report(data)
    assert "No proof graph" in html and "<img" not in html
    data["plan"]["objective"] = None
    assert "No formal objective" in render_report(data)


@pytest.mark.parametrize("bad", ["cycle", "unknown", "duplicate"])
def test_invalid_graph(bad: str) -> None:
    """Malformed dependencies fail before producing a misleading picture."""
    data = study()
    nodes = data["graph"]
    if bad == "duplicate":
        nodes.append(nodes[0])
    else:
        nodes[0]["depends_on"] = ["finish" if bad == "cycle" else "absent"]
    with pytest.raises(ValueError):
        render_report(data)


def test_objective_and_long_edge() -> None:
    """Prefer a verified objective and reserve space for a cross-layer edge."""
    data = study()
    data["solved"] = 1
    data["graph"][0]["proposition"] = data["plan"]["objective"]
    data["graph"].reverse()
    html = render_report(data)
    assert 'data-start="2"' in html
    assert 'class="map gutter"' in html
    assert "graph goals verified" in html
