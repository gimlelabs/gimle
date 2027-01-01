"""Keep Lean diagnostics and worker failures distinct on the wire."""

import pytest

from gimle_client import worker


@pytest.mark.parametrize("partial", [False, True])
def test_file_rejection(monkeypatch: pytest.MonkeyPatch, partial: bool) -> None:
    """Preserve both first-command and partial errors across receipt encoding."""
    source = "example : False := by trivial"
    detail = {"line": 1, "column": 22, "message": "Tactic failed"}
    result = {
        "status": "checked_snapshot" if partial else "rejected",
        "message": "failed",
        "source_sha256": worker.digest(source),
        "first_lean_error": detail,
        "withheld": {"from_line": 1},
        "theorems": [],
        "environment_sha256": "b" * 64,
    }
    monkeypatch.setattr(worker, "_headless", lambda *_: {"result": result})
    receipt = worker.evaluate_headless(source, {"mode": "file"}, "a" * 64)
    assert receipt.verdict == "rejected"
    assert receipt.model_dump()["first_lean_error"] == detail
    assert receipt.message == "Line 1, column 22: Tactic failed"
    result["source_sha256"] = "0" * 64
    assert (
        worker.evaluate_headless(source, {"mode": "file"}, "a" * 64).verdict
        == "unavailable"
    )


def test_file_infrastructure(monkeypatch: pytest.MonkeyPatch) -> None:
    """Never infer rejection from a message in an unavailable result."""
    result = {"status": "unavailable", "message": "timeout:2:2: error: failed"}
    monkeypatch.setattr(worker, "_headless", lambda *_: {"result": result})
    receipt = worker.evaluate_headless("source", {"mode": "file"}, "a" * 64)
    assert receipt.verdict == "unavailable"
    assert "first_lean_error" not in receipt.model_dump(exclude_none=True)


@pytest.mark.parametrize("version", ["1.0.0", "1.4.1", "3.1.1"])
def test_pilot_version(monkeypatch: pytest.MonkeyPatch, version: str) -> None:
    """The legacy pilot keeps its exact target and identifies the bundled checker."""
    source = worker.TARGET + "by rfl\n"
    report = {
        "source_sha256": worker.digest(source),
        "status": "checked_snapshot",
        "environment_sha256": "a" * 64,
        "theorems": [
            {
                "name": "addingZero",
                "status": "checked",
                "axioms": [],
                "type": "∀ (n : Nat), Eq (instHAdd.hAdd n 0) n",
            }
        ],
    }
    monkeypatch.setattr(worker.metadata, "version", lambda _: version)
    monkeypatch.setattr(worker, "_headless", lambda *_: {"result": report})
    receipt = worker.evaluate(source)
    assert receipt.verdict == "checked"
    assert receipt.checker == f"glitnir-{version}"
    report["theorems"][0]["type"] = "True"
    assert worker.evaluate(source).verdict != "checked"
    report["source_sha256"] = "b" * 64
    assert worker.evaluate(source).verdict == "unavailable"


@pytest.mark.parametrize("version", ["1.4.2", "3.1.2"])
def test_unknown_checker_stops_before_execution(
    monkeypatch: pytest.MonkeyPatch, version: str
) -> None:
    """Never start an unqualified checker on a legacy job."""
    monkeypatch.setattr(worker.metadata, "version", lambda _: version)
    monkeypatch.setattr(
        worker, "_headless", lambda *_: pytest.fail("unexpected checker")
    )
    assert worker.evaluate(worker.TARGET + "by rfl\n").verdict == "unavailable"


def test_large_partial_keeps_error(monkeypatch: pytest.MonkeyPatch) -> None:
    """Optional earlier claims must not turn a rejection into a service error."""
    result = {
        "status": "checked_snapshot",
        "message": "partial",
        "source_sha256": worker.digest("source"),
        "first_lean_error": {"line": 999, "column": 0, "message": "bad proof"},
        "withheld": {"from_line": 999},
        "theorems": [{"name": f"theorem{i}", "status": "checked"} for i in range(998)],
        "environment_sha256": "b" * 64,
    }
    monkeypatch.setattr(worker, "_headless", lambda *_: {"result": result})
    receipt = worker.evaluate_headless("source", {"mode": "file"}, "a" * 64)
    assert receipt.verdict == "rejected"
    assert receipt.first_lean_error.line == 999
    assert receipt.claims is None
