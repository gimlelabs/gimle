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


@pytest.mark.parametrize(
    "mode", ["reuse", "plan", "preview", "retry", "recover", "switch", "adaptive"]
)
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
        + (["--proof-order", "codex-first"] if mode == "switch" else [])
        + (
            ["--proof-order", "adaptive", "--max-attempts", "2"]
            if mode == "adaptive"
            else []
        )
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
        assert mode in ("plan", "preview", "recover", "switch", "adaptive")
        if mode == "adaptive":
            assert job["planning"]["max_new_goals"] == 1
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
    assert len(posted) == int(
        mode in ("reuse", "plan", "recover", "switch", "adaptive")
    )
    if posted:
        assert posted[0]["nodes"][0]["reuse_run"] == run
        assert "max_attempts" not in posted[0]["nodes"][0]
        if mode in ("switch", "adaptive"):
            assert posted[0]["nodes"][1]["proof_order"] == "codex-first"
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


def test_switch_preview(tmp_path):
    """Only explicit matching choices authorize the second provider."""
    data = {
        "nodes": [
            {
                "theorem": "ok",
                "proposition": "True",
                "depends_on": [],
                "max_attempts": 2,
                "proof_order": "claude-first",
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
        for order in (None, "codex-first"):
            with pytest.raises(ValueError):
                planning.plan(client, {}, uuid4(), 4, True, source, True, order)
        assert (
            planning.plan(client, {}, uuid4(), 4, True, source, True, "claude-first")
            == data
        )


def test_switch_runner(tmp_path, monkeypatch):
    """Only explicitly opted-in graph work goes to isolated Claude Code."""
    monkeypatch.setenv("UNRELATED_SECRET", "private")
    monkeypatch.setenv("USER", "test-user")
    script = tmp_path / "agent.py"
    script.write_text("""import sys,os
assert "UNRELATED_SECRET" not in os.environ
assert os.environ["USER"]=="test-user"
text=sys.stdin.read()
assert 'import Batteries' in text and 'private-tail' not in text
assert 'type mismatch' in text and 'private-id' not in text
assert 'proof term' in text and 'GIMLE_ODIN_KEY' not in os.environ
print('{"result":"A simple combination suffices.","structured_output":{"proof":"True.intro"}}')
""")

    def handler(request):
        payload = json.loads(request.content)
        if request.url.path.endswith("/claim"):
            assert request.headers.get("X-Gimle-Proof-Switch") == "1"
            assert payload["agents"] == ["Codex"] and not payload["claude_research"]
            return httpx.Response(
                200,
                json={
                    "lease": payload["lease"],
                    "id": str(uuid4()),
                    "agents": ["Claude-Code"],
                    "proof_order": "codex-first",
                    "theorem": "demo",
                    "proposition": "True",
                    "context": {
                        "project": {"path": "Demo.lean"},
                        "source": "import Batteries\nprivate-tail",
                        "insert_after_line": 1,
                    },
                    "recovery": {
                        "previous_run": "private-id",
                        "message": "type mismatch",
                        "reason": "rejected",
                    },
                },
            )
        assert payload["attempts"] == {"Claude-Code": {"proof": "True.intro"}}
        return httpx.Response(200, json={})

    with (
        httpx.Client(
            base_url="https://example.org", transport=httpx.MockTransport(handler)
        ) as client,
        pytest.MonkeyPatch.context() as patch,
    ):
        patch.setattr(odin_runner, "_project_root", lambda *_: tmp_path)
        assert odin_runner.run_once(
            client,
            {"Codex": ("unused",)},
            use_codex=True,
            research=True,
            claude_proofs=(sys.executable, str(script)),
        )


def test_bound_order():
    """A submitted plan cannot silently switch order."""
    graph = [{"proof_order": "codex-first", "max_attempts": 2}]

    def handler(request):
        return httpx.Response(200, json={"graph": graph})

    with httpx.Client(
        base_url="https://example.org", transport=httpx.MockTransport(handler)
    ) as client:
        assert planning.plan(
            client, {}, uuid4(), 4, True, proof_order="codex-first"
        ) == {"graph": graph}
        with pytest.raises(ValueError, match="already"):
            planning.plan(client, {}, uuid4(), 4, True, proof_order="claude-first")


def test_unstructured_claude_response():
    """Never pass free-form explanations to Lean as switched proofs."""
    job = {
        "proof_order": "claude-first",
        "agents": ["Claude-Code"],
        "theorem": "demo",
        "proposition": "True",
    }
    result = odin_runner.suggest(
        (sys.executable, "-c", "print('A direct proof suffices. True.intro')"), job
    )
    assert result == {"failure": "agent_error"}


def test_adaptive_preview_and_budget(tmp_path, monkeypatch):
    """Only verified paired results influence the next round's reviewed order."""
    study, prior = uuid4(), uuid4()
    history = [
        {"status": "verified", "proof_order": "codex-first", "previous_run": "first"},
        {"status": "interrupted", "proof_order": "codex-first"},
        {"status": "verified", "reuse_run": "other"},
        {"status": "verified"},
    ]
    posts = []

    def handler(request):
        if request.method == "POST":
            posts.append(json.loads(request.content))
            return httpx.Response(202, json={"graph": posts[-1]["nodes"]})
        if request.url.path.endswith(str(prior)):
            return httpx.Response(200, json={"id": str(prior), "graph": history})
        assert request.url.path.endswith(str(study))
        return httpx.Response(
            200,
            json={
                "previous": str(prior),
                "plan": {"objective": "True"},
                "problem": "Test",
                "reusable": [],
            },
        )

    def suggest(command, job, **kwargs):
        return {
            "proof": json.dumps({"nodes": [{"theorem": "goal", "proposition": "True"}]})
        }

    monkeypatch.setattr(odin_runner.shutil, "which", lambda name: "/bin/false")
    monkeypatch.setattr(odin_runner, "suggest", suggest)
    with httpx.Client(
        base_url="https://example.org", transport=httpx.MockTransport(handler)
    ) as client:
        preview = planning.plan(
            client, {}, study, 4, False, proof_order="adaptive", max_attempts=2
        )
        assert preview["nodes"][0]["proof_order"] == "claude-first"
        saved = tmp_path / "plan.json"
        saved.write_text(json.dumps(preview))
        with pytest.raises(ValueError, match="budget"):
            planning.plan(
                client,
                {},
                study,
                4,
                True,
                saved,
                proof_order="adaptive",
                max_attempts=1,
            )
        history.append({"status": "verified", "proof_order": "codex-first"})
        with pytest.raises(ValueError, match="outdated"):
            planning.plan(client, {}, study, 4, True, saved, proof_order="adaptive")
        assert not posts
        history.pop()
        planning.plan(
            client, {}, study, 4, True, saved, proof_order="adaptive", max_attempts=2
        )
        assert posts == [preview]


def test_impossible_budget_and_bound_order(monkeypatch):
    """Reject impossible paired plans before calling Codex or queuing work."""
    record = {"plan": {"objective": "True"}, "reusable": []}

    def handler(request):
        assert request.method == "GET"
        return httpx.Response(200, json=record)

    monkeypatch.setattr(
        odin_runner, "suggest", lambda *a, **kw: pytest.fail("unexpected planner call")
    )
    with httpx.Client(
        base_url="https://example.org", transport=httpx.MockTransport(handler)
    ) as client:
        with pytest.raises(ValueError, match="budget"):
            planning.plan(
                client, {}, uuid4(), 4, True, proof_order="adaptive", max_attempts=1
            )
        record["reusable"] = [{"run": str(uuid4()), "proposition": "True"}]
        assert planning.plan(
            client, {}, uuid4(), 4, False, proof_order="adaptive", max_attempts=1
        )["nodes"][0]["reuse_run"]
        record["graph"] = [{"status": "running"}]
        with pytest.raises(ValueError, match="different proof order"):
            planning.plan(client, {}, uuid4(), 4, True, proof_order="adaptive")


@pytest.mark.parametrize("reason", ["cancelled", "timed_out", "usage"])
def test_closed_study_never_plans(reason, monkeypatch):
    """Do not spend a planning call on closed research."""

    def read(request):
        assert request.method == "GET"
        return httpx.Response(
            200,
            json={
                reason: {"remaining": 0} if reason == "usage" else True,
                "graph": [],
                "problem": "test",
                "plan": {"objective": "True"},
                "reusable": [],
            },
        )

    monkeypatch.setattr(
        odin_runner, "suggest", lambda *a, **kw: pytest.fail("Unexpected planning call")
    )
    with (
        httpx.Client(
            base_url="https://test.local", transport=httpx.MockTransport(read)
        ) as client,
        pytest.raises(ValueError, match="closed|exhausted"),
    ):
        planning.plan(client, {}, uuid4(), 3, False)


@pytest.mark.parametrize(
    "mode",
    [
        "normal",
        "share",
        "paused",
        "cancelled",
        "timed_out",
        "solved",
        "exhausted",
        "changed",
        "race",
        "wrong_parent",
        "unbounded",
        "limit",
        "waiting",
        "late_pause",
        "manual",
        "extended",
    ],
)
def test_follow_rounds(mode, monkeypatch):
    """Only submit a new plan for an eligible linked round with an explicit budget."""
    first, second, proof = uuid4(), uuid4(), uuid4()
    initial = {
        "id": str(first),
        "problem": "test",
        "round": 1,
        "plan": {"objective": "True", "proof_budget": 4},
        "usage": {"remaining": 3},
        "steps": [
            {"team": "", "phase": "compare", "notes": "try induction", "failed": False}
        ],
        "graph": [
            {"theorem": "old", "status": "no_verified_proof", "proposition": "True"}
        ],
        "next": str(second),
        "remaining": 1,
        "reusable": [],
    }
    child = {
        **initial,
        "id": str(second),
        "previous": str(first),
        "round": 2,
        "next": None,
        "remaining": 0,
        "steps": [
            {"team": "A", "phase": "explore", "notes": "private notes"},
            {"team": "", "phase": "compare", "status": "Waiting"},
        ],
        "graph": [],
        "reusable": [{"proposition": "1 = 1", "run": str(proof)}],
        "focus": "sensitive instructions",
    }
    if mode in ("solved", "paused", "cancelled", "timed_out"):
        child[mode] = True
    if mode == "manual":
        initial["remaining"] = 0
    if mode == "extended":
        child["remaining"] = 3
    if mode == "exhausted":
        child["usage"] = {"remaining": 0}
    if mode == "changed":
        child["plan"] = {"objective": "False", "proof_budget": 4}
    if mode == "wrong_parent":
        child["previous"] = str(uuid4())
    if mode == "unbounded":
        initial["plan"]["proof_budget"] = None
    posts = []
    prompts = []
    reads = []

    def handler(request):
        if request.method == "POST":
            assert request.url.path.endswith(f"/{second}/graph")
            posts.append(json.loads(request.content))
            return httpx.Response(202, json={"graph": posts[-1]["nodes"]})
        if request.url.path.endswith(str(first)):
            reads.append(first)
            if mode == "waiting" and len(reads) == 1:
                return httpx.Response(
                    200,
                    json={
                        **initial,
                        "steps": [{"phase": "compare", "status": "Running"}],
                        "next": None,
                    },
                )
            return httpx.Response(200, json=initial)
        assert mode != "manual"
        assert request.url.path.endswith(str(second))
        if prompts and mode == "race":
            return httpx.Response(200, json={**child, "graph": initial["graph"]})
        if prompts and mode == "late_pause":
            return httpx.Response(200, json={**child, "paused": True})
        return httpx.Response(200, json=child)

    def generate(command, job, **kw):
        prompts.append(job["planning"])
        return {
            "proof": json.dumps(
                {
                    "nodes": [
                        {"theorem": "known", "proposition": "1 = 1"},
                        {
                            "theorem": "objective",
                            "proposition": "True",
                            "depends_on": ["known"],
                        },
                    ]
                }
            )
        }

    monkeypatch.setattr(odin_runner, "suggest", generate)
    monkeypatch.setattr(odin_runner, "codex_command", lambda **kw: ("test",))
    monkeypatch.setattr(planning.time, "sleep", lambda delay: None)
    with httpx.Client(
        base_url="https://example.org", transport=httpx.MockTransport(handler)
    ) as client:

        def follow():
            return planning.follow_rounds(
                client,
                {},
                first,
                1 if mode == "limit" else 2,
                4,
                False,
                None,
                3,
                mode == "share",
            )

        if mode in ("changed", "wrong_parent", "unbounded", "extended"):
            with pytest.raises(ValueError):
                follow()
        else:
            follow()
    assert len(posts) == int(mode in ("normal", "share", "waiting"))
    assert len(prompts) == int(
        mode in ("normal", "share", "waiting", "race", "late_pause")
    )
    if posts:
        assert posts[0]["nodes"][0]["reuse_run"] == str(proof)
        prompt = json.dumps(prompts)
        assert ("try induction" in prompt) == (mode == "share")
        assert (
            "no_verified_proof" in prompt
            and "private notes" not in prompt
            and "sensitive instructions" not in prompt
        )


@pytest.mark.parametrize(
    "flags",
    [
        ["--codex", "--follow-rounds", "2"],
        ["--codex", "--submit", "--share-comparison"],
        ["--codex", "--submit", "--follow-rounds", "21"],
        ["--submit-file", "preview.json", "--follow-rounds", "1"],
    ],
)
def test_follow_flags(monkeypatch, flags):
    """Unattended model calls need explicit generation, submission and round consent."""
    monkeypatch.setenv("GIMLE_API_KEY", "test")
    monkeypatch.setenv("GIMLE_API_URL", "https://example.org")
    monkeypatch.setattr(sys, "argv", ["gimle", "odin", "plan", str(uuid4()), *flags])
    with pytest.raises(SystemExit) as error:
        cli.main()
    assert error.value.code == 2


def test_follow_cli(monkeypatch, capsys):
    """Report one accepted graph as JSON without waiting for its verification."""
    study = str(uuid4())
    run = str(uuid4())
    monkeypatch.setenv("GIMLE_API_KEY", "test")
    monkeypatch.setenv("GIMLE_API_URL", "https://example.org")
    monkeypatch.setattr(
        sys,
        "argv",
        ["gimle", "odin", "plan", study, "--codex", "--submit", "--follow-rounds", "1"],
    )

    def handler(request):
        assert request.headers["authorization"] == "Bearer test"
        if request.method == "POST":
            assert json.loads(request.content)["nodes"][0]["reuse_run"] == run
            return httpx.Response(202)
        return httpx.Response(
            200,
            json={
                "id": study,
                "plan": {"proof_budget": 1, "objective": "True"},
                "usage": {"remaining": 1},
                "graph": [],
                "steps": [{"status": "Waiting"}],
                "next": None,
                "reusable": [{"proposition": "True", "run": run}],
            },
        )

    client = httpx.Client
    monkeypatch.setattr(
        httpx,
        "Client",
        lambda **kw: client(transport=httpx.MockTransport(handler), **kw),
    )
    assert cli.main() == 0
    captured = capsys.readouterr()
    assert json.loads(captured.out)["submitted"] == [study]
    assert "Submitted graph" in captured.err


@pytest.mark.parametrize("mode", ["normal", "invalid", "disabled", "reuse"])
def test_runner_plans(monkeypatch, mode):
    """Plan with the runner lease alone and avoid leaking extraneous snapshots."""
    run = str(uuid4())
    step = str(uuid4())

    def respond(request):
        data = json.loads(request.content)
        if request.url.path.endswith("/claim"):
            assert bool(data.get("research_director")) == (mode != "disabled")
            assert bool(data.get("parallel_split")) == (mode != "disabled")
            assert bool(data.get("recursive_split")) == (mode != "disabled")
            assert bool(data.get("auto_plan")) == (mode != "disabled")
            return httpx.Response(
                200,
                json={
                    "lease": data["lease"],
                    "id": step,
                    "planning": {
                        "problem": "test",
                        "plan": {"objective": "True"},
                        "usage": {"remaining": 1},
                        "reusable": [
                            {
                                "proposition": "True" if mode == "reuse" else "1 = 1",
                                "run": run,
                            }
                        ],
                        "notebooks": "private",
                        "previous_round": {
                            "goals": [
                                {
                                    "proposition": "False",
                                    "status": "no_verified_proof",
                                    "failure": "type mismatch",
                                    "message": "private",
                                },
                                {
                                    "proposition": "True",
                                    "status": "blocked",
                                    "requires": [0],
                                    "failure": "private",
                                },
                                {
                                    "proposition": "0 = 1",
                                    "status": "no_verified_proof",
                                    "failure": "private",
                                    "requires": [True, "private"],
                                },
                            ],
                            "comparison": "feedback",
                            "notebook": "private",
                        },
                    },
                },
            )
        assert request.url.path == f"/v1/odin/research/{step}/complete"
        if mode == "invalid":
            assert data["failed"] and "graph" not in data
        elif mode == "reuse":
            assert data["graph"]["nodes"][0]["reuse_run"] == run
        else:
            assert data["graph"]["nodes"][0]["proposition"] == "True"
            assert data["usage"]["input_tokens"] == 10
        return httpx.Response(200, json={"state": "completed"})

    def generate(command, job, **kw):
        assert mode in ("normal", "invalid") and job["report_usage"]
        assert job["planning"]["max_new_goals"] == 1
        goals = job["planning"]["previous_round"]["goals"]
        assert goals[0]["failure"] == "type mismatch"
        assert goals[1]["requires"] == [0]
        assert goals[2] == {"proposition": "0 = 1", "status": "no_verified_proof"}
        assert "feedback" in str(job) and "private" not in str(job)
        return {
            "proof": "oops"
            if mode == "invalid"
            else json.dumps({"nodes": [{"theorem": "result", "proposition": "True"}]}),
            "usage": {"input_tokens": 10, "output_tokens": 2},
        }

    monkeypatch.setattr(odin_runner, "suggest", generate)
    monkeypatch.setattr(odin_runner, "codex_command", lambda **kw: ("test",))
    with httpx.Client(
        base_url="https://test.local", transport=httpx.MockTransport(respond)
    ) as client:

        def run_one():
            return odin_runner.run_once(
                client,
                {"Codex": ("test",)},
                use_codex=True,
                research=True,
                auto_plan=mode != "disabled",
            )

        if mode == "disabled":
            with pytest.raises(ValueError):
                run_one()
        else:
            assert run_one()


@pytest.mark.parametrize("status", ["Planning", "Waiting for planner"])
def test_pending_runner_blocks_local_call(status):
    """Do not pay twice when a runner assignment is pending."""
    with httpx.Client() as client, pytest.raises(ValueError, match="--auto-plan"):
        planning.plan(
            client, {}, uuid4(), 4, False, snapshot={"planning_status": status}
        )


def test_decompose(monkeypatch):
    """Planner cannot substitute a different proposition for a checked team."""
    monkeypatch.setattr(odin_runner, "codex_command", lambda **kw: ("test",))

    data = {
        "problem": "pair",
        "plan": {"objective": "True ∧ 1 = 1"},
        "provers": {"A": "First", "B": "Second"},
        "locked": {"A": "True"},
        "usage": {"remaining": 2},
        "reusable": [],
    }

    def suggest(command, job, **kwargs):
        assert "independent" in planning.odin_runner._agent_input(job, True).decode()
        return {"proof": json.dumps({"assignments": goals})}

    monkeypatch.setattr(planning.odin_runner, "suggest", suggest)
    goals = {"A": "True", "B": "1 = 1"}
    assert planning.planning_report(data)["assignments"] == goals
    goals["A"] = "False"
    assert planning.planning_report(data)["failed"]


def test_split(monkeypatch):
    """Only refine the server-selected parent within the offered budget."""
    monkeypatch.setattr(odin_runner, "codex_command", lambda **kw: ("test",))
    data = {
        "problem": "pair",
        "plan": {"objective": "True ∧ 1 = 1"},
        "provers": {"A": "first", "B": "second"},
        "locked": {"A": "True"},
        "outcomes": {"A": {"proposition": "True"}, "B": {"proposition": "1 = 1"}},
        "usage": {"remaining": 4},
    }
    reply = {"children": ["2 = 2", "3 = 3"]}
    monkeypatch.setattr(
        odin_runner, "suggest", lambda *a, **kw: {"proof": json.dumps(reply)}
    )
    assert planning.planning_report(data)["failed"]
    data["split_team"] = "B"
    assert planning.planning_report(data)["children"] == reply["children"]
    assert "children" in odin_runner._agent_input({"planning": data}, True).decode()
    for bad in [["True", "4 = 4"], ["1 = 1", "2 = 2"], ["2 = 2"]]:
        reply["children"] = bad
        assert planning.planning_report(data)["failed"]


def test_review_alternative():
    """Untrusted optional strategies must be short, safe and single-line."""
    for method in ["Change variables", "a\nb", "x" * 401, "", 42, "<invoke>"]:
        result = odin_runner._report(
            "review",
            json.dumps({"notes": "Parity", "alternative": method}),
            memory=True,
        )
        if method == "Change variables":
            assert result["alternative"] == method
        else:
            assert "alternative" not in result


def test_parallel_split(monkeypatch):
    """Only accept complete, disjoint pairs for the selected branches."""
    monkeypatch.setattr(odin_runner, "codex_command", lambda **kw: ("test",))
    data = {
        "plan": {"objective": "True ∧ 1 = 1"},
        "provers": {"A": "a", "B": "b"},
        "outcomes": {"A": {"proposition": "True"}, "B": {"proposition": "1 = 1"}},
        "locked": {},
        "split_teams": ["A", "B"],
        "usage": {"remaining": 7},
    }
    parts = {"A": ["2 = 2", "3 = 3"], "B": ["4 = 4", "5 = 5"]}
    reply = {"children": parts}
    monkeypatch.setattr(
        odin_runner, "suggest", lambda *a, **kw: {"proof": json.dumps(reply)}
    )
    assert planning.planning_report(data)["children"] == parts
    for bad in [
        {"A": parts["A"]},
        parts | {"B": parts["A"]},
        parts | {"B": ["True", "7 = 7"]},
        parts | {"B": "xx"},
    ]:
        reply["children"] = bad
        assert planning.planning_report(data)["failed"]
    reply["children"] = parts
    data["usage"]["remaining"] = 6
    assert planning.planning_report(data)["failed"]


def test_director(monkeypatch):
    """The director may focus either stalled branch within the remaining budget."""
    data = {
        "problem": "pair",
        "plan": {"objective": "True ∧ 1 = 1"},
        "provers": {"A": "a", "B": "b"},
        "outcomes": {"A": {"proposition": "True"}, "B": {"proposition": "1 = 1"}},
        "locked": {},
        "focus_teams": ["A", "B"],
        "usage": {"remaining": 5},
    }
    monkeypatch.setattr(odin_runner, "codex_command", lambda **kw: ("test",))
    reply = {}
    monkeypatch.setattr(
        odin_runner, "suggest", lambda *a, **kw: {"proof": json.dumps(reply)}
    )
    pair = ["2 = 2", "3 = 3"]
    for team in "AB":
        reply["children"] = {team: pair}
        assert planning.planning_report(data)["children"] == reply["children"]
    assert "retry" in odin_runner._agent_input({"planning": data}, True).decode()
    for bad in [
        {"C": pair},
        {"A": pair, "B": pair},
        {"B": ["True", "5 = 5"]},
        {"A": ["2 = 2"]},
        pair,
    ]:
        reply["children"] = bad
        assert planning.planning_report(data)["failed"]
    reply["children"] = {"A": pair}
    data["usage"]["remaining"] = 4
    assert planning.planning_report(data)["failed"]


def test_nested_split(monkeypatch):
    """Check the target, previous child goals and cost of rebuilding ancestors."""
    monkeypatch.setattr(odin_runner, "codex_command", lambda **kw: ("test",))
    data = {
        "problem": "pair",
        "plan": {"objective": "True ∧ 1 = 1"},
        "provers": {"A": "first", "B": "second"},
        "locked": {"A": "True"},
        "outcomes": {"A": {"proposition": "True"}, "B": {"proposition": "1 = 1"}},
        "split_team": "B",
        "refinement": {
            "target": "2 = 2",
            "existing": ["2 = 2", "3 = 3"],
            "attempts": 5,
        },
        "usage": {"remaining": 5},
    }
    reply = {"children": ["4 = 4", "5 = 5"]}
    monkeypatch.setattr(
        odin_runner, "suggest", lambda *a, **kw: {"proof": json.dumps(reply)}
    )
    assert planning.planning_report(data)["children"] == reply["children"]
    assert (
        "refinement.target"
        in odin_runner._agent_input({"planning": data}, True).decode()
    )
    data["usage"]["remaining"] = 4
    assert planning.planning_report(data)["failed"]
    data["usage"]["remaining"] = 5
    for goal in data["refinement"]["existing"]:
        reply["children"][0] = goal
        assert planning.planning_report(data)["failed"]
