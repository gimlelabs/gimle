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
    module = next((tmp_path / result["directory"]).glob("L*.lean"))
    content = module.read_bytes()
    module.write_text("import Init\n")
    broken = subprocess.run(
        build, cwd=tmp_path, capture_output=True, text=True, check=False
    )
    assert broken.returncode and "Unknown identifier" in broken.stdout + broken.stderr
    module.write_bytes(content)
    subprocess.run(build, cwd=tmp_path, check=True)
