"""Measure personal worker checks and incremental import discovery."""

import json
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from gimle_client import library, worker


def test_incremental_dependencies(tmp_path: Path, monkeypatch) -> None:
    """A changed file gets fresh imports, and a new path invalidates all."""
    a = tmp_path / "A.lean"
    b = tmp_path / "B.lean"
    a.write_text("import B")
    b.write_text("-- b")
    calls = []

    def run(args, **kwargs):
        if args[0] == "lake":
            return SimpleNamespace(stdout=str(tmp_path))
        calls.append(Path(args[-1]).name)
        return SimpleNamespace(
            stdout="B.lean" if Path(args[-1]).read_text() == "import B" else ""
        )

    monkeypatch.setattr(library.subprocess, "run", run)
    cache = library.ImportCache()

    def scan():
        return library._source_imports(tmp_path, cache)

    assert scan()["A.lean"] == {"B.lean"}
    a.write_text("-- no imports")
    assert scan()["A.lean"] == set()
    assert calls == ["A.lean", "B.lean", "A.lean"]
    (tmp_path / "C.lean").write_text("-- c")
    scan()
    assert calls[-3:] == ["A.lean", "B.lean", "C.lean"]
    (tmp_path / "lake-manifest.json").write_text("{}")
    scan()
    assert len(calls) == 9


def test_benchmark(monkeypatch, capsys) -> None:
    """Measure fresh checks without API keys or a reusable verdict cache."""
    monkeypatch.setattr(sys, "argv", ["gimle-worker", "benchmark", "--runs", "2"])
    calls = []

    def evaluate(source, check, binding):
        calls.append(source)
        return SimpleNamespace(verdict="checked", environment_sha256="a" * 64)

    monkeypatch.setattr(worker, "evaluate_headless", evaluate)
    assert worker.client_main() == 0
    assert len(calls) == 2 and calls[0] == calls[1]
    result = json.loads(capsys.readouterr().out)
    assert len(result["elapsed_ms"]) == 2 and result["environment_sha256"] == "a" * 64
    monkeypatch.setattr(
        worker, "evaluate_headless", lambda *args: SimpleNamespace(verdict="rejected")
    )
    assert worker.client_main() != 0
    monkeypatch.setattr(sys, "argv", ["gimle-worker", "benchmark", "--runs", "100"])
    with pytest.raises(SystemExit):
        worker.client_main()


def test_import_cache_external_shadow(tmp_path: Path, monkeypatch) -> None:
    """An earlier package can start shadowing a local module between edits."""
    root = tmp_path / "project"
    package = root / ".lake" / "packages" / "lib"
    package.mkdir(parents=True)
    (root / "Proof.lean").write_text("import X")
    (root / "X.lean").write_text("-- x")

    def run(args, **kwargs):
        if args[0] == "lake":
            return SimpleNamespace(stdout=f"{package}:{root}")
        path = package / "X.lean" if (package / "X.lean").exists() else root / "X.lean"
        return SimpleNamespace(stdout=str(path))

    monkeypatch.setattr(library.subprocess, "run", run)
    cache = library.ImportCache()
    assert library._source_imports(root, cache)["Proof.lean"] == {"X.lean"}
    (package / "X.lean").write_text("-- shadow")
    assert library._source_imports(root, cache)["Proof.lean"] == {
        ".lake/packages/lib/X.lean"
    }


def test_replay_cache_reader_environment(monkeypatch) -> None:
    """Forward only explicit trust configuration to the isolated headless reader."""
    monkeypatch.setenv("GLITNIR_SHARED_CACHE", "/srv/imports")
    monkeypatch.setenv("GLITNIR_CACHE_SIGNERS", "/etc/glitnir/allowed_signers")
    monkeypatch.setenv("GLITNIR_REPLAY_SIGNING_KEY", "/private/never")
    env = worker._checker_env()
    assert env["GLITNIR_SHARED_CACHE"] == "/srv/imports"
    assert env["GLITNIR_CACHE_SIGNERS"] == "/etc/glitnir/allowed_signers"
    assert "GLITNIR_REPLAY_SIGNING_KEY" not in env
    monkeypatch.setenv("GLITNIR_CACHE_SIGNERS", "./from-project")
    assert "GLITNIR_SHARED_CACHE" not in worker._checker_env()
