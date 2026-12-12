"""Bound the local planning call and reuse only exact server offers."""

import json
import sys
from uuid import uuid4

import httpx
import pytest

from gimle_client import cli, odin_runner, planning


@pytest.mark.parametrize(
    "bad",
    [
        [],
        [("goal", "True", ["missing"])],
        [("goal", "True", ["goal"])],
        [("extra", "False", []), ("goal", "True", [])],
        [("goal", "False", [])],
        [("goal", "True", []), ("goal", "True", [])],
        [("bad.name", "True", [])],
    ],
)
def test_reject_invalid_graph(bad):
    """No disconnected work, cycles or changes to the target."""
    with pytest.raises(ValueError):
        planning.validate_graph(
            {
                "nodes": [
                    {"theorem": t, "proposition": p, "depends_on": d} for t, p, d in bad
                ]
            },
            "True",
            3,
            {},
        )


@pytest.mark.parametrize("mode", ["reuse", "plan", "preview", "retry", "recover"])
def test_plan(monkeypatch, capsys, mode):
    """Exact objectives bypass Codex and retries never replan."""
    study, run = str(uuid4()), str(uuid4())
    monkeypatch.setenv("GIMLE_API_KEY", "test")
    monkeypatch.setenv("GIMLE_API_URL", "https://example.org")
    monkeypatch.setattr(
        sys,
        "argv",
        ["gimle", "odin", "plan", study, "--codex"]
        + (["--retry-failed"] if mode == "recover" else [])
        + ([] if mode == "preview" else ["--submit"]),
    )
    path = "/v1/odin/research/" + study
    offers = [
        {
            "theorem": "known",
            "proposition": "True" if mode == "reuse" else "1 = 1",
            "run": run,
        }
    ]
    posted = []

    def handler(request):
        assert request.headers["authorization"] == "Bearer test"
        if request.method == "GET":
            assert request.url.path == path
            return httpx.Response(
                200,
                json={
                    "problem": "test",
                    "plan": {"objective": "True"},
                    "reusable": offers,
                    "graph": offers if mode == "retry" else [],
                    "notebooks": {"secret": "private notes"},
                },
            )
        assert request.url.path == path + "/graph"
        posted.append(json.loads(request.content))
        return httpx.Response(202, json={"graph": posted[-1]["nodes"]})

    client = httpx.Client
    monkeypatch.setattr(
        httpx,
        "Client",
        lambda **kw: client(transport=httpx.MockTransport(handler), **kw),
    )

    def generate(command, job, **kw):
        assert mode in ("plan", "preview", "recover")
        prompt = odin_runner._agent_input(job, True)
        assert b"private notes" not in prompt and b"1 = 1" in prompt
        return {
            "proof": json.dumps(
                {
                    "nodes": [
                        {"theorem": "one", "proposition": "1 = 1"},
                        {
                            "theorem": "goal",
                            "proposition": "True",
                            "depends_on": ["one"],
                        },
                    ]
                }
            )
        }

    monkeypatch.setattr(odin_runner, "suggest", generate)
    monkeypatch.setattr(odin_runner.shutil, "which", lambda name: "/bin/false")
    assert cli.main() == 0
    assert len(posted) == int(mode in ("reuse", "plan", "recover"))
    if posted:
        assert posted[0]["nodes"][0]["reuse_run"] == run
        assert "max_attempts" not in posted[0]["nodes"][0]
        if mode == "recover":
            assert posted[0]["nodes"][1]["max_attempts"] == 2
    assert run in capsys.readouterr().out


def test_reviewed_plan(tmp_path):
    """Submit exactly the preview, rejecting any changed proof reference."""
    source = tmp_path / "plan.json"
    run = str(uuid4())
    data = {
        "nodes": [
            {"theorem": "ok", "proposition": "True", "depends_on": [], "reuse_run": run}
        ]
    }
    source.write_text(json.dumps(data))

    def handler(request):
        if request.method == "GET":
            return httpx.Response(
                200,
                json={
                    "plan": {"objective": "True"},
                    "reusable": [{"proposition": "True", "run": run}],
                },
            )
        assert json.loads(request.content) == data
        return httpx.Response(202, json=data)

    with httpx.Client(
        base_url="https://example.org", transport=httpx.MockTransport(handler)
    ) as client:
        assert planning.plan(client, {}, uuid4(), 4, True, source) == data
        source.write_text(source.read_text().replace(run, str(uuid4())))
        with pytest.raises(ValueError):
            planning.plan(client, {}, uuid4(), 4, True, source)
    with pytest.raises(ValueError):
        planning.Goal(theorem="bad", proposition="False\x00True")


def test_long_planner_output():
    """The output byte limit still applies without the proof term character cap."""
    result = odin_runner.suggest(
        (sys.executable, "-c", "print('x'*9000)"), {"planning": {}}
    )
    assert len(result["proof"]) == 9000


def test_recovery_prompt():
    """Only the repair prompt carries the diagnostic as data."""
    job = {
        "theorem": "fact",
        "proposition": "True",
        "recovery": {
            "reason": "rejected",
            "message": "type mismatch",
            "previous_run": "private-id",
        },
    }
    text = odin_runner._agent_input(job, True).decode()
    assert "private-id" not in text
    assert "type mismatch" in text and "different" in text
    assert "type mismatch" not in odin_runner._agent_input(job, False).decode()


def test_recovery_requires_matching_preview(tmp_path):
    """The owner explicitly confirms the extra budget on submission."""
    data = {
        "nodes": [
            {
                "theorem": "ok",
                "proposition": "True",
                "depends_on": [],
                "max_attempts": 2,
            }
        ]
    }
    source = tmp_path / "plan.json"
    source.write_text(json.dumps(data))

    def handler(request):
        if request.method == "GET":
            return httpx.Response(
                200, json={"plan": {"objective": "True"}, "reusable": []}
            )
        assert json.loads(request.content) == data
        return httpx.Response(202, json=data)

    with httpx.Client(
        base_url="https://example.org", transport=httpx.MockTransport(handler)
    ) as client:
        with pytest.raises(ValueError, match="--retry-failed"):
            planning.plan(client, {}, uuid4(), 4, True, source)
        assert planning.plan(client, {}, uuid4(), 4, True, source, True) == data


@pytest.mark.parametrize("builtin", [True, False])
def test_recovery_offer(builtin):
    """An arbitrary adapter named Codex cannot claim a recovery job."""

    def handler(request):
        assert request.headers.get("X-Gimle-Recovery") == ("1" if builtin else None)
        return httpx.Response(200, content=b"null")

    with httpx.Client(
        base_url="https://example.org", transport=httpx.MockTransport(handler)
    ) as client:
        assert not odin_runner.run_once(
            client, {"Codex": ("unused",)}, use_codex=builtin
        )
