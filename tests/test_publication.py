"""Reproduce the exact verified objective from an owner API snapshot."""

import json
import shutil
import subprocess
from pathlib import Path
from uuid import UUID, uuid4

import httpx
import pytest

from gimle_client.protocol import HEADLESS, TOOLCHAIN, digest
from gimle_client.publication import export_project


def snapshot(
    root: Path,
    *,
    packages: list[dict] | None = None,
    imports: str = "import Init",
    goal: str = "∀ n : Nat, n + 0 = n",
) -> dict:
    """Build the same closed theorem wrapper as Odin, with a rejected sibling."""
    root.mkdir()
    manifest = json.dumps(
        {"version": "1.3.0", "name": "demo", "packages": packages or []}
    )
    (root / "lakefile.toml").write_text('name = "demo"\n')
    (root / "lake-manifest.json").write_text(manifest)
    (root / "lean-toolchain").write_text(TOOLCHAIN)
    (root / ".env").write_text("private")
    source = imports + "\n-- private trailing content"
    (root / "Proof.lean").write_text(source)
    project = {
        "name": "demo",
        "path": "Proof.lean",
        "manifest_sha256": digest(manifest),
    }
    study, run, job = (str(uuid4()) for _ in range(3))
    target = "gimleOdinTarget_" + UUID(run).hex
    block = f"set_option autoImplicit false\ndef {target} : Prop := ({goal})\ntheorem bound : {target} := by\n  exact (\n    fun _ => rfl\n  )"
    check = {
        "mode": "candidate",
        "candidate": {"block": block, "theorem": "bound", "insert_after_line": 1},
        "project": project,
    }
    receipt = {
        "verdict": "checked",
        "checker": HEADLESS,
        "toolchain": TOOLCHAIN,
        "theorem": "bound",
        "message": "Checked",
        "source_sha256": digest(source),
        "check_sha256": digest(
            json.dumps(check, separators=(",", ":"), ensure_ascii=False)
        ),
        "environment_sha256": "a" * 64,
        "proposition_sha256": "b" * 64,
        "axioms": [],
    }
    return {
        "research": {
            "id": study,
            "solved": 1,
            "plan": {"objective": goal},
            "project": project,
            "notebooks": {"A": "private"},
            "reusable": [{"run": run, "theorem": "bound", "proposition": goal}],
        },
        "runs": {
            "id": run,
            "theorem": "bound",
            "proposition": goal,
            "project": project,
            "insert_after_line": 1,
            "attempts": [
                {"check_status": "rejected"},
                {"check_status": "checked", "check_id": job},
            ],
        },
        "checks": {"id": job, "source": source, "check": check, "receipt": receipt},
    }


def publish(root: Path, data: dict, output: Path, **kwargs) -> dict:
    """Require authenticated lookups for the selected study, run and check."""

    def respond(request: httpx.Request) -> httpx.Response:
        kind, ident = request.url.path.split("/")[-2:]
        assert request.headers["Authorization"] == "Bearer test"
        assert data.get(ident, data[kind])["id"] == ident
        return httpx.Response(200, json=data.get(ident, data[kind]))

    with httpx.Client(
        base_url="https://example.test", transport=httpx.MockTransport(respond)
    ) as client:
        return export_project(
            client, "test", UUID(data["research"]["id"]), root, output, **kwargs
        )


def test_publish(tmp_path: Path) -> None:
    root, out = tmp_path / "src", tmp_path / "out"
    data = snapshot(root)
    result = publish(root, data, out)
    assert result["theorem"] == "bound"
    assert not (out / "Proof.lean").exists()
    assert all("private" not in p.read_text() for p in out.rglob("*") if p.is_file())
    assert data["checks"]["id"] in (out / "receipts.json").read_text()
    with pytest.raises(FileExistsError):
        publish(root, data, out)


def test_clean_build(tmp_path: Path) -> None:
    """Build the exported theorem after removing its original project."""
    root, out = tmp_path / "src", tmp_path / "out"
    if not (
        shutil.which("lake")
        and shutil.which("elan")
        and TOOLCHAIN
        in subprocess.check_output(["elan", "toolchain", "list"], text=True)
    ):
        pytest.skip("Requires the pinned Lean toolchain")
    data = snapshot(
        root,
        packages=[
            {
                "type": "path",
                "dir": "dep",
                "scope": "",
                "name": "dep",
                "manifestFile": "lake-manifest.json",
                "configFile": "lakefile.toml",
                "inherited": False,
            }
        ],
        imports="import Extra",
    )
    (root / "lakefile.toml").write_text(
        'name="demo"\n[[require]]\nname="dep"\npath="dep"\n[[lean_lib]]\nname="Extra"\n'
    )
    (root / "Extra.lean").write_text("import Dep\nexample : True := fromDep\n")
    dep = root / "dep"
    dep.mkdir()
    (dep / "lakefile.toml").write_text('name="dep"\n[[lean_lib]]\nname="Dep"\n')
    (dep / "Dep.lean").write_text("theorem fromDep : True := trivial\n")
    publish(root, data, out, vendor=["dep"], include=["Extra.lean"], notebook=True)
    shutil.rmtree(root)
    subprocess.run(["lake", "build", "GimleResult"], cwd=out, check=True, timeout=90)


@pytest.mark.parametrize(
    "change",
    ["unsolved", "wrong_goal", "tampered", "symlink", "external", "changed_source"],
)
def test_fail_closed(tmp_path: Path, change: str) -> None:
    root, out = tmp_path / "src", tmp_path / "out"
    data = snapshot(
        root,
        packages=[{"type": "path", "dir": "../other"}] if change == "external" else [],
    )
    if change == "unsolved":
        data["research"]["solved"] = 0
    if change == "wrong_goal":
        data["runs"]["proposition"] = "False"
    if change == "tampered":
        data["checks"]["check"]["candidate"]["block"] += "\naxiom bad : False"
    if change == "symlink":
        (root / "lakefile.toml").unlink()
        (root / "lakefile.toml").symlink_to(root / ".env")
    if change == "changed_source":
        (root / "Proof.lean").write_text("import Init")
    with pytest.raises(ValueError):
        publish(root, data, out)
    assert not out.exists()


def test_cli_export(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """Vendoring is explicit and excludes caches, credentials and unrelated files."""
    import sys

    from gimle_client import cli

    root, out = tmp_path / "src", tmp_path / "out"
    data = snapshot(root, packages=[{"type": "path", "dir": "dep"}])
    dep = root / "dep"
    (dep / ".lake").mkdir(parents=True)
    (dep / ".lake" / "Cached.lean").write_text("private")
    (dep / "docs").mkdir()
    (dep / "docs" / "lakefile.toml").write_text('packagesDir="../.lake/packages"')
    (dep / ".env").write_text("private")
    (dep / "Dep.lean").write_text("import Init")
    (dep / "lakefile.toml").write_text('name="dep"')
    (dep / "LICENSE").write_text("license")
    (root / "Extra.lean").write_text("import Init")

    def respond(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json=data[request.url.path.split("/")[-2]])

    client = httpx.Client
    monkeypatch.setattr(
        httpx,
        "Client",
        lambda **kwargs: client(transport=httpx.MockTransport(respond), **kwargs),
    )
    monkeypatch.setenv("GIMLE_API_KEY", "test")
    monkeypatch.setenv("GIMLE_API_URL", "https://example.test")
    args = [
        "gimle",
        "odin",
        "export",
        data["research"]["id"],
        "--project-root",
        str(root),
        "--output",
        str(out),
        "--include",
        "Extra.lean",
    ]
    monkeypatch.setattr(sys, "argv", args)
    assert cli.main() == 1
    assert "--vendor" in capsys.readouterr().err
    args.extend(["--vendor", "dep", "--include-discussion"])
    assert cli.main() == 1
    assert "--notebook" in capsys.readouterr().err
    data["research"].update(problem="Can we add zero?", steps=[])
    args.append("--notebook")
    assert cli.main() == 0
    assert json.loads(capsys.readouterr().out)["check_id"] == data["checks"]["id"]
    assert sorted(p.name for p in (out / "dep").iterdir()) == [
        "Dep.lean",
        "LICENSE",
        "lakefile.toml",
    ]
    assert (out / "Extra.lean").is_file()
    assert "Can we add zero?" in (out / "GimleResult.lean").read_text()
    opened = []
    monkeypatch.setattr(cli, "open_notebook", opened.append)
    args[-1] = "--open-vscode"
    assert cli.main() == 1
    assert opened == []
    destination = tmp_path / "with spaces"
    args[args.index("--output") + 1] = str(destination)
    assert cli.main() == 0
    assert opened == [destination]
    assert "Can we add zero?" in (destination / "GimleResult.lean").read_text()


@pytest.mark.parametrize(
    "config",
    [
        'buildDir = "/tmp/out"',
        '[[lean_lib]]\nname="GimleResult"',
        '[[require]]\ngit = "https://token@example.test/lib"',
    ],
)
def test_nonportable_config(tmp_path: Path, config: str) -> None:
    """Reject collisions and private or machine-specific Lake settings."""
    root = tmp_path / "src"
    data = snapshot(root)
    (root / "lakefile.toml").write_text('name="demo"\n' + config)
    with pytest.raises(ValueError):
        publish(root, data, tmp_path / "out")


def test_safe_sibling(tmp_path: Path) -> None:
    """Skip a checked attempt that cannot count toward the objective."""
    root = tmp_path / "src"
    data = snapshot(root)
    other = str(uuid4())
    data["runs"]["attempts"][0] = {"check_status": "checked", "check_id": other}
    data[other] = {
        **data["checks"],
        "id": other,
        "receipt": {**data["checks"]["receipt"], "axioms": ["sorryAx"]},
    }
    assert publish(root, data, tmp_path / "out")["check_id"] == data["checks"]["id"]


def test_standalone(tmp_path: Path) -> None:
    """Standalone runs bind the target in the submitted prefix instead of the block."""
    root, out = tmp_path / "src", tmp_path / "out"
    data = snapshot(root)
    data["research"]["project"] = None
    run = data["runs"]
    del run["project"], run["insert_after_line"]
    record = data["checks"]
    check = record["check"]
    del check["project"]
    candidate = check["candidate"]
    lines = candidate["block"].split("\n")
    record["source"] = "\n".join(lines[:2]) + "\n"
    candidate["block"] = "\n".join(lines[2:])
    candidate["insert_after_line"] = 2
    record["receipt"]["source_sha256"] = digest(record["source"])
    record["receipt"]["check_sha256"] = digest(
        json.dumps(check, separators=(",", ":"), ensure_ascii=False)
    )
    publish(root, data, out)
    assert (out / "GimleResult.lean").read_text() == "\n".join(lines) + "\n"
    assert not (out / "lake-manifest.json").exists()


def test_notebook(tmp_path: Path) -> None:
    """Only explicit shared discussion belongs alongside the unchanged declaration."""
    root = tmp_path / "src"
    data = snapshot(root)
    data["research"].update(
        problem="Does adding zero change n?",
        round=2,
        steps=[
            {"phase": "explore", "team": "A", "notes": "private"},
            *[
                {
                    "phase": "compare",
                    "team": "",
                    "failed": False,
                    "notes": "private",
                    **override,
                }
                for override in (
                    {"failed": True},
                    {"team": "B"},
                    {"cancelled": True},
                    {"timed_out": True},
                    {"team": None},
                )
            ],
            {
                "phase": "compare",
                "team": "",
                "failed": False,
                "notes": "Try induction -/\naxiom bad : False\n/-! [x](https://bad)",
            },
        ],
        graph=[{"run": data["runs"]["id"], "depends_on": ["identity"]}],
    )
    for mode in ("plain", "notebook", "discussion"):
        out = tmp_path / mode
        publish(
            root, data, out, notebook=mode != "plain", discussion=mode == "discussion"
        )
        source = (out / "GimleResult.lean").read_text()
        assert "private" not in source
        assert data["checks"]["check"]["candidate"]["block"] in source
        assert source.startswith("import Init\n")
        assert ("# bound" in source) == (mode != "plain")
        assert ("identity" in source) == (mode != "plain")
        assert ("Try induction" in source) == (mode == "discussion")
        assert ("Does adding zero" in source) == (mode == "discussion")
        assert source.count("/-!") == source.count("-/")
        assert "\naxiom bad" not in source and "[x](" not in source
        assert json.loads((out / "receipts.json").read_text())["files"][
            "GimleResult.lean"
        ] == digest(source)


@pytest.mark.parametrize(
    "goal",
    [
        "∀ n : Nat, n < n + 1",
        "[1, 2] = [1, 2]",
        '"a  b" = "a  b"',
        '"-/" = "-/"',
        '"`" = "`"',
    ],
)
def test_exact_notebook_statement(tmp_path: Path, goal: str) -> None:
    """Never silently alter Lean notation in the prose."""
    root, out = tmp_path / "src", tmp_path / "out"
    data = snapshot(root, goal=goal)
    publish(root, data, out, notebook=True)
    source = (out / "GimleResult.lean").read_text()
    prose = source.split("-/", 1)[0]
    if "`" in goal or "-/" in goal:
        assert "exact statement" in prose
    else:
        assert f"`{goal}`" in prose
    assert data["checks"]["check"]["candidate"]["block"] in source


def test_open_notebook(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Launch a single exported file and exclude Gimle credentials."""
    from gimle_client.cli import open_notebook

    output = tmp_path / "my notebook"
    monkeypatch.setenv("GIMLE_API_KEY", "private")
    monkeypatch.setattr(shutil, "which", lambda _: None)
    with pytest.raises(ValueError, match="exported"):
        open_notebook(output)
    monkeypatch.setattr(shutil, "which", lambda _: "/usr/bin/code")
    calls = []
    monkeypatch.setattr(subprocess, "run", lambda *args, **kw: calls.append((args, kw)))
    open_notebook(output)
    ((args, kwargs),) = calls
    assert args[0] == [
        "/usr/bin/code",
        "--new-window",
        str(output.resolve() / "GimleResult.lean"),
    ]
    assert "GIMLE_API_KEY" not in kwargs["env"]
    assert kwargs["check"]
