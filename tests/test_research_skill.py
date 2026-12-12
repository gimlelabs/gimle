"""Exercise the published skill against the real CLI and an offline transport."""

import hashlib
import json
import runpy
import shlex
import sys
from pathlib import Path
from uuid import uuid4

import httpx
import pytest

from gimle_client import cli

SKILL = Path(__file__).resolve().parents[1] / "skills" / "gimle-research"


def test_walkthrough(tmp_path, monkeypatch, capsys) -> None:
    """Parse and submit each example, then trace a study to its receipt."""
    monkeypatch.chdir(tmp_path)
    source = "import Batteries.Data.Nat.Lemmas\ntheorem first (n : Nat) : n + 0 = n := by rfl\n"
    block = "theorem bitsBound : ∀ (n : Nat) (f : Fin n → Bool), Nat.ofBits f < 2 ^ n := fun _ f => Nat.ofBits_lt_two_pow f\n"
    (tmp_path / "Proof.lean").write_text(source)
    (tmp_path / "Lemma.lean").write_text(block)
    (tmp_path / "lake-manifest.json").write_text("{}")
    (tmp_path / "lakefile.toml").write_text('name = "proofs"')
    monkeypatch.setenv("GIMLE_API_URL", "https://example.test")
    monkeypatch.setenv("GIMLE_API_KEY", "fixture-key")
    study, run, check = [str(uuid4()) for _ in range(3)]
    result = {
        f"/v1/odin/research/{study}": {
            "id": study,
            "steps": [{"run": run, "notes": "private"}],
            "notebooks": {"A": ["private"]},
        },
        f"/v1/odin/runs/{run}": {"attempts": [{"check_id": check}]},
        f"/v1/glitnir/checks/{check}": {
            "source": source,
            "receipt": {
                "verdict": "checked",
                "theorem": "bitsBound",
                "axioms": [],
                "source_sha256": hashlib.sha256(source.encode()).hexdigest(),
            },
        },
    }
    submissions = {}

    def respond(request: httpx.Request) -> httpx.Response:
        assert request.headers["authorization"] == "Bearer fixture-key"
        assert request.url.host == "example.test"
        path = request.url.path
        if request.method == "GET":
            return httpx.Response(200, json=result[path])
        data = json.loads(request.content)
        submissions[data.get("mode", path)] = data
        return httpx.Response(202, json={"id": study})

    client = httpx.Client
    monkeypatch.setattr(
        httpx,
        "Client",
        lambda **kw: client(transport=httpx.MockTransport(respond), **kw),
    )
    for example in (SKILL / "SKILL.md").read_text().split("```sh\n")[1:]:
        args = shlex.split(example.split("```")[0].replace("\\\n", " "))
        if args[:2] in (["gimle", "glitnir"], ["gimle", "odin"]):
            monkeypatch.setattr(sys, "argv", args)
            assert cli.main() == 0
    assert submissions["file"]["project"]["path"] == "Proof.lean"
    assert submissions["file"]["source"] == source
    candidate = submissions["candidate"]
    assert candidate["candidate"] == {
        "block": block,
        "insert_after_line": 1,
        "theorem": "bitsBound",
    }
    spec = {field: candidate[field] for field in ("mode", "candidate", "project")}
    expected = hashlib.sha256(
        json.dumps(spec, ensure_ascii=False, separators=(",", ":")).encode()
    ).hexdigest()
    result[f"/v1/glitnir/checks/{check}"].update(check=spec)
    result[f"/v1/glitnir/checks/{check}"]["receipt"]["check_sha256"] = expected
    plan = submissions["/v1/odin/research"]
    lemma = submissions["/v1/odin/runs"]
    assert plan["objective"] == lemma["proposition"]
    assert plan["context"] == lemma["context"]
    assert plan["teams"] == 2 and plan["rounds"] == 1 and not plan["mixed"]
    capsys.readouterr()
    monkeypatch.setattr(sys, "argv", ["read_study.py", study])
    runpy.run_path(str(SKILL / "scripts/read_study.py"), run_name="__main__")
    summary = capsys.readouterr().out
    assert "private" not in summary
    run_id = json.loads(summary)["steps"][0]["run"]
    monkeypatch.setattr(sys, "argv", ["read_study.py", study, "--full"])
    runpy.run_path(str(SKILL / "scripts/read_study.py"), run_name="__main__")
    assert json.loads(capsys.readouterr().out)["notebooks"] == {"A": ["private"]}
    monkeypatch.setattr(sys, "argv", ["gimle", "odin", "get", run_id])
    assert cli.main() == 0
    check_id = json.loads(capsys.readouterr().out)["attempts"][0]["check_id"]
    monkeypatch.setattr(sys, "argv", ["gimle", "glitnir", "get", check_id])
    assert cli.main() == 0
    evidence = json.loads(capsys.readouterr().out)
    receipt = evidence["receipt"]
    assert receipt["verdict"] == "checked" and receipt["axioms"] == []
    assert receipt["theorem"] == lemma["theorem"]
    assert receipt["check_sha256"] == expected
    assert evidence["check"]["candidate"]["block"] == block
    assert receipt["source_sha256"] == hashlib.sha256(source.encode()).hexdigest()


@pytest.mark.parametrize(
    "endpoint", ["http://example.test", "https://user:secret@example.test"]
)
def test_study_invalid_origin(monkeypatch, capsys, endpoint) -> None:
    """Fail before opening a client and never print credentials."""
    monkeypatch.setenv("GIMLE_API_URL", endpoint)
    monkeypatch.setenv("GIMLE_API_KEY", "secret")
    monkeypatch.setattr(
        httpx, "Client", lambda **kw: pytest.fail("unexpected connection")
    )
    monkeypatch.setattr(sys, "argv", ["read_study.py", str(uuid4())])
    with pytest.raises(SystemExit) as exc:
        runpy.run_path(str(SKILL / "scripts/read_study.py"), run_name="__main__")
    assert exc.value.code == 2
    assert "secret" not in capsys.readouterr().err
