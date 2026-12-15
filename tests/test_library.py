"""Authenticated, receipt-bound Lean module export."""

import json
from pathlib import Path
from uuid import uuid4

import httpx
import pytest

from gimle_client.library import export_library
from gimle_client.protocol import HEADLESS, TOOLCHAIN, digest


def candidate(name: str, source: str = "import Init\n") -> dict:
    """Make a bound Glitnir response as returned by the account API."""
    block = f"theorem {name} : True := by trivial"
    check = {
        "mode": "candidate",
        "candidate": {"block": block, "theorem": name, "insert_after_line": 1},
    }
    return {
        "id": str(uuid4()),
        "source": source,
        "check": check,
        "receipt": {
            "verdict": "checked",
            "message": "Checked by Glitnir",
            "checker": HEADLESS,
            "toolchain": TOOLCHAIN,
            "theorem": name,
            "source_sha256": digest(source),
            "check_sha256": digest(
                json.dumps(check, separators=(",", ":"), ensure_ascii=False)
            ),
            "environment_sha256": "a" * 64,
            "proposition_sha256": "b" * 64,
            "axioms": [],
        },
    }


def export(root: Path, *records: dict) -> dict:
    """Exercise the owner-only check lookup."""
    from uuid import UUID

    (root / "lakefile.toml").write_text('name = "demo"')
    (root / "lake-manifest.json").write_text("{}")
    (root / "lean-toolchain").write_text(TOOLCHAIN)

    def respond(request: httpx.Request) -> httpx.Response:
        assert request.headers["authorization"] == "Bearer test"
        assert request.method == "GET"
        return httpx.Response(
            200,
            json=next(
                r
                for r in records
                if request.url.path == "/v1/glitnir/checks/" + r["id"]
            ),
        )

    with httpx.Client(
        base_url="https://example.test", transport=httpx.MockTransport(respond)
    ) as client:
        return export_library(client, "test", root, [UUID(r["id"]) for r in records])


def test_library(tmp_path: Path) -> None:
    """A stable version binds two separate imports and detects local edits."""
    a, b = candidate("leftLemma"), candidate("rightLemma")
    result = export(tmp_path, a, b)
    assert export(tmp_path, b, a) == result
    path = tmp_path / result["directory"]
    assert (path / "All.lean").read_text().count("import ") == 2
    assert a["id"] in (path / "receipts.json").read_text()
    module = next(path.glob("L*.lean"))
    module.write_text("changed")
    with pytest.raises(ValueError):
        export(tmp_path, a, b)
    assert module.read_text() == "changed"


@pytest.mark.parametrize(
    "field",
    [
        "source",
        "block",
        "theorem",
        "verdict",
        "toolchain",
        "axioms",
        "receipt",
        "duplicate",
    ],
)
def test_invalid_library(tmp_path: Path, field: str) -> None:
    """Fail closed before creating any module."""
    a, b = candidate("leftLemma"), candidate("rightLemma")
    if field == "duplicate":
        b = candidate("leftLemma")
    elif field == "receipt":
        b["receipt"] = None
    elif field == "source":
        b["source"] = "different"
    elif field == "block":
        b["check"]["candidate"]["block"] = "different"
    else:
        b["receipt"][field] = None if field == "axioms" else "rejected"
    with pytest.raises(ValueError):
        export(tmp_path, a, b)
    assert not list(tmp_path.glob("Gimle*"))


def test_cli_export_and_recheck(tmp_path: Path, monkeypatch, capsys) -> None:
    """Require a reviewed export and check the consumer as well as each lemma."""
    import sys

    from gimle_client import cli, library
    from gimle_client.protocol import Receipt

    record = candidate("leftLemma")
    monkeypatch.setenv("GIMLE_API_KEY", "test")
    monkeypatch.setenv("GIMLE_API_URL", "https://example.test")
    transport = httpx.MockTransport(lambda req: httpx.Response(200, json=record))
    original = httpx.Client
    monkeypatch.setattr(
        cli.httpx, "Client", lambda **kw: original(transport=transport, **kw)
    )
    args = ["gimle", "odin", "library", record["id"], "--project-root", str(tmp_path)]
    monkeypatch.setattr(sys, "argv", args)
    (tmp_path / "lakefile.toml").write_text('name = "demo"')
    (tmp_path / "lake-manifest.json").write_text("{}")
    (tmp_path / "lean-toolchain").write_text(TOOLCHAIN)
    assert cli.main() == 0
    info = json.loads(capsys.readouterr().out)
    assert info["verification"] == "candidate receipts only"
    (tmp_path / "Result.lean").write_text(
        info["import"] + "\ntheorem finalResult : True := leftLemma"
    )
    monkeypatch.setattr(library.subprocess, "run", lambda *a, **kw: None)
    calls = []

    def evaluate(source, check, binding, *, projects):
        calls.append(check["project"]["path"])
        return Receipt(verdict="checked", claims={"leftLemma": "checked"}, message="ok")

    monkeypatch.setattr(library, "evaluate_headless", evaluate)
    args.extend(["--recheck", "Result.lean"])
    assert cli.main() == 0
    assert len(calls) == 2 and calls[-1] == "Result.lean"
    (tmp_path / "lean-toolchain").write_text("different")
    assert cli.main() == 1
    assert len(calls) == 2


def test_project_binding(tmp_path: Path) -> None:
    """Bind the on-disk project, insertion point, and Lake manifest."""
    record = candidate("leftLemma", "import Init\n-- trailing text")
    path = tmp_path / "Proof.lean"
    path.write_text(record["source"])
    check = record["check"]
    check["project"] = {
        "name": "demo",
        "path": "Proof.lean",
        "manifest_sha256": digest("{}"),
    }
    record["receipt"]["check_sha256"] = digest(json.dumps(check, separators=(",", ":")))
    result = export(tmp_path, record)
    assert (
        "trailing text"
        not in next((tmp_path / result["directory"]).glob("L*.lean")).read_text()
    )
    path.write_text("changed")
    with pytest.raises(ValueError, match="differs"):
        export(tmp_path, record)
    path.write_text(record["source"])
    check["project"]["manifest_sha256"] = "a" * 64
    record["receipt"]["check_sha256"] = digest(json.dumps(check, separators=(",", ":")))
    with pytest.raises(ValueError, match="manifest"):
        export(tmp_path, record)


def test_dependency_build(tmp_path: Path) -> None:
    """Opt in to the real Lake smoke check with the pinned toolchain installed."""
    import os
    import subprocess

    if os.getenv("GIMLE_TEST_LAKE") != "1":
        pytest.skip("Set GIMLE_TEST_LAKE=1 to run the Lake dependency check")
    a, b = candidate("leftLemma"), candidate("rightLemma")
    result = export(tmp_path, a, b)
    config = tmp_path / "lakefile.toml"
    config.write_text(
        'name = "demo"\n'
        + result["lakefile_toml"]
        + '\n[[lean_lib]]\nname = "Result"\n'
    )
    (tmp_path / "lake-manifest.json").unlink()
    subprocess.run(["lake", "update"], cwd=tmp_path, check=True)
    (tmp_path / "Result.lean").write_text(
        result["import"]
        + "\ntheorem combined : True ∧ True := ⟨leftLemma, rightLemma⟩\n"
    )
    build = ["lake", "build", "Result"]
    subprocess.run(build, cwd=tmp_path, check=True)
    from gimle_client.library import _dependents, _source_imports

    (tmp_path / "Indirect.lean").write_text("import Result\n")
    (tmp_path / "Unrelated.lean").write_text("-- import Result\nimport Init\n")
    (tmp_path / ".lake/Ignore.lean").write_text("import MissingModule\n")
    root = tmp_path.resolve()
    name = result["directory"]
    entries = json.loads((root / name / "receipts.json").read_text())["lemmas"]
    graph = _source_imports(root)
    assert _dependents(graph, name, entries) == ["Result.lean", "Indirect.lean"]
    unrelated = root / "Unrelated.lean"
    unrelated.write_text("import MissingModule\n")
    with pytest.raises(ValueError, match="Unrelated.lean"):
        _source_imports(root)
    unrelated.write_text("import Init\n")
    module = next((tmp_path / result["directory"]).glob("L*.lean"))
    content = module.read_bytes()
    module.write_text("import Init\n")
    broken = subprocess.run(
        build, cwd=tmp_path, capture_output=True, text=True, check=False
    )
    assert broken.returncode and "Unknown identifier" in broken.stdout + broken.stderr
    module.write_bytes(content)
    subprocess.run(build, cwd=tmp_path, check=True)


def test_dependent_cli(tmp_path: Path, monkeypatch, capsys) -> None:
    """Discover the transitive closure and require every consumer to pass."""
    import sys

    from gimle_client import cli, library
    from gimle_client.protocol import Receipt

    record = candidate("shared")
    info = export(tmp_path, record)
    name = info["directory"]
    monkeypatch.setenv("GIMLE_API_KEY", "test")
    monkeypatch.setenv("GIMLE_API_URL", "https://example.test")
    transport = httpx.MockTransport(lambda req: httpx.Response(200, json=record))
    original = httpx.Client
    monkeypatch.setattr(
        cli.httpx, "Client", lambda **kw: original(transport=transport, **kw)
    )
    args = [
        "gimle",
        "odin",
        "library",
        record["id"],
        "--project-root",
        str(tmp_path),
        "--recheck-dependents",
    ]
    monkeypatch.setattr(sys, "argv", args)
    (tmp_path / "Middle.lean").write_text(info["import"])
    (tmp_path / "End.lean").write_text("import Middle")
    imports = {
        "Middle.lean": {name + "/All.lean"},
        "End.lean": {"Middle.lean"},
        "Other.lean": set(),
    }
    monkeypatch.setattr(library, "_source_imports", lambda root: imports)
    builds = []
    monkeypatch.setattr(library.subprocess, "run", lambda cmd, **kw: builds.append(cmd))
    calls = []
    reject = False

    def evaluate(source, check, binding, *, projects):
        calls.append(check["project"]["path"])
        if reject and calls[-1] == "End.lean":
            return Receipt(verdict="rejected", message="broken")
        return Receipt(verdict="checked", claims={"shared": "checked"}, message="ok")

    monkeypatch.setattr(library, "evaluate_headless", evaluate)
    assert cli.main() == 0
    assert calls[1:] == ["Middle.lean", "End.lean"]
    assert json.loads(capsys.readouterr().out)["dependents"] == calls[1:]
    assert builds[0][-2:] == ["./Middle.lean:deps", "./End.lean:deps"]
    calls.clear()
    reject = True
    assert cli.main() == 1
    failure = capsys.readouterr()
    assert "End.lean" in failure.err and not failure.out
    imports["Middle.lean"].add("End.lean")
    assert cli.main() == 1
    assert "cycle" in capsys.readouterr().err.lower()
    imports.clear()
    assert cli.main() == 1
    assert "No dependent" in capsys.readouterr().err
    assert len(calls) == 3
    imports["End.lean"] = {name + "/All.lean"}
    monkeypatch.setattr(
        library.subprocess,
        "run",
        lambda *a, **kw: (tmp_path / "End.lean").write_text("import Init"),
    )
    assert cli.main() == 1
    assert "Source changed" in capsys.readouterr().err


def test_version_scoped_graph() -> None:
    """Follow individual leaves and diamonds once without crossing versions."""
    from gimle_client.library import _dependents

    graph = {
        "A.lean": {"New/L1.lean"},
        "B.lean": {"New/All.lean"},
        "C.lean": {"A.lean", "B.lean"},
        "OldConsumer.lean": {"Old/All.lean"},
    }
    assert _dependents(graph, "New", {"shared": {"module": "L1"}}) == [
        "A.lean",
        "B.lean",
        "C.lean",
    ]


def test_watch_changes(tmp_path: Path, monkeypatch) -> None:
    """Refresh after edits and suppress stale results if inputs change mid-build."""
    from gimle_client import library

    source = tmp_path / "Result.lean"
    source.write_text("first")
    calls = []

    def replay(*args, **kwargs):
        assert kwargs["recheck_dependents"]
        calls.append(source.read_text())
        if len(calls) == 2:
            source.write_text("third")
        if len(calls) == 4:
            raise ValueError("review changes")
        return {"verification": "local files checked"}

    monkeypatch.setattr(library, "export_library", replay)

    def tick(seconds):
        if len(calls) == 1:
            source.write_text("second")
        elif len(calls) == 3:
            (tmp_path / "lake-manifest.json").write_text("{}")
        elif len(calls) == 4:
            (tmp_path / "lean-toolchain").write_text("new")

    monkeypatch.setattr(library.time, "sleep", tick)
    events = library.watch_library(None, "test", tmp_path, [uuid4()])
    assert next(events)["verification"] == "local files checked"
    assert next(events)["verification"] == "local files checked"
    assert calls == ["first", "second", "third"]
    assert next(events)["verification"] == "stale"
    assert next(events)["verification"] == "local files checked"


def test_watch_receipt_integrity(tmp_path: Path) -> None:
    """Changing receipt bytes or directory membership invalidates the last result."""
    from gimle_client.library import _watch_inputs

    folder = tmp_path / "GimleV0123456789"
    folder.mkdir()
    receipt = folder / "receipts.json"
    receipt.write_text("{}")
    before = _watch_inputs(tmp_path)
    receipt.write_text("invalid")
    after = _watch_inputs(tmp_path)
    assert before != after
    (folder / "unexpected").mkdir()
    assert after != _watch_inputs(tmp_path)


def test_watch_retries_and_stops_on_revocation(tmp_path: Path, monkeypatch) -> None:
    """A network failure should retry, but revoked keys should stop polling."""
    from gimle_client import library

    request = httpx.Request("GET", "https://example.test")
    statuses = iter([503, 200, 401])

    def replay(*args, **kwargs):
        httpx.Response(next(statuses), request=request).raise_for_status()
        return {"verification": "local files checked"}

    monkeypatch.setattr(library, "export_library", replay)
    monkeypatch.setattr(library.time, "sleep", lambda _seconds: None)
    events = library.watch_library(None, "test", tmp_path, [uuid4()])
    assert next(events)["verification"] == "stale"
    assert next(events)["verification"] == "local files checked"
    (tmp_path / "Proof.lean").write_text("-- changed")
    with pytest.raises(httpx.HTTPStatusError):
        next(events)
