"""Agent isolation and project binding."""

from uuid import uuid4

CLAIM = "/v1/odin/runner/claim"


def test_local_adapter_gets_only_the_lemma_and_no_gimle_credentials(
    monkeypatch, tmp_path
):
    import sys

    from gimle_client.odin_runner import suggest

    monkeypatch.setenv("GIMLE_ODIN_KEY", "sensitive")
    script = tmp_path / "adapter.py"
    script.write_text(
        "import json, os, sys\n"
        "assert 'GIMLE_ODIN_KEY' not in os.environ\n"
        "assert json.load(sys.stdin) == {'theorem': 'demo', 'proposition': 'True'}\n"
        "print('True.intro')\n"
    )
    assert suggest(
        (sys.executable, str(script)),
        {"theorem": "demo", "proposition": "True", "lease": "secret"},
    ) == {"proof": "True.intro"}


def test_project_runner_rechecks_saved_file_before_and_after_agent(
    tmp_path, monkeypatch
):
    import httpx

    from gimle_client import odin_runner
    from gimle_client.protocol import manifest_digest

    (tmp_path / "lakefile.toml").write_text('name = "proofs"\n')
    (tmp_path / "lake-manifest.json").write_text("{}")
    saved = tmp_path / "Proof.lean"
    source = "import Init\n"
    saved.write_text(source)
    project = {
        "name": "proofs",
        "path": "Proof.lean",
        "manifest_sha256": manifest_digest(tmp_path),
    }
    completions = []
    calls = []

    def transport(request):
        import json

        payload = json.loads(request.content)
        if request.url.path == CLAIM:
            assert payload["projects"] == {"proofs": project["manifest_sha256"]}
            return httpx.Response(
                200,
                json={
                    "id": str(uuid4()),
                    "lease": payload["lease"],
                    "theorem": "demo",
                    "proposition": "True",
                    "context": {
                        "project": project,
                        "source": source,
                        "insert_after_line": 1,
                    },
                },
            )
        completions.append(payload["attempts"])
        return httpx.Response(200, json={"state": "completed"})

    def agent(command, job, *, codex, project_root):
        assert project_root == tmp_path
        assert job["context"]["project"]["path"] == "Proof.lean"
        calls.append(command)
        saved.write_text("-- Changed while the agent was running\n")
        return {"proof": "True.intro"}

    monkeypatch.setattr(odin_runner, "suggest", agent)
    with httpx.Client(
        base_url="https://gimle.test", transport=httpx.MockTransport(transport)
    ) as client:
        for _ in range(2):
            assert odin_runner.run_once(
                client, {"Local": ("/local/agent",)}, projects={"proofs": tmp_path}
            )
    assert calls == [("/local/agent",)]
    assert completions == [{"Local": {"failure": "project_changed"}}] * 2


def test_runner_executes_only_the_selected_agents(monkeypatch):
    import json

    import httpx

    from gimle_client import odin_runner

    calls = []

    def transport(request):
        payload = json.loads(request.content)
        if request.url.path == CLAIM:
            assert payload["supports_run_options"] is True
            return httpx.Response(
                200,
                json={
                    "id": str(uuid4()),
                    "lease": payload["lease"],
                    "theorem": "demo",
                    "proposition": "True",
                    "agents": ["Claude-Code"],
                    "attempt_timeout_seconds": 45,
                },
            )
        assert payload["attempts"] == {"Claude-Code": {"proof": "True.intro"}}
        return httpx.Response(200, json={"state": "completed"})

    def agent(command, job, *, codex, project_root):
        assert job["attempt_timeout_seconds"] == 45
        calls.append(command)
        return {"proof": "True.intro"}

    monkeypatch.setattr(odin_runner, "suggest", agent)
    with httpx.Client(
        base_url="https://gimle.test", transport=httpx.MockTransport(transport)
    ) as client:
        assert odin_runner.run_once(
            client, {"Codex": ("/codex",), "Claude-Code": ("/claude",)}
        )
    assert calls == [("/claude",)]
