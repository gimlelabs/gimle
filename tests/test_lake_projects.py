"""Glitnir project validation."""

from gimle_client.worker import evaluate_headless


def test_mismatched_source_or_symlink_never_launches_checker(tmp_path, monkeypatch):
    from gimle_client import worker

    def unexpected(*args, **kwargs):
        raise AssertionError("checker should not run")

    monkeypatch.setattr(worker.subprocess, "run", unexpected)
    root = tmp_path / "trusted"
    root.mkdir()
    (root / "lakefile.toml").write_text('name = "trusted"')
    (root / "Proof.lean").write_text("different")
    outside = tmp_path / "Outside.lean"
    outside.write_text("submitted")
    (root / "Alias.lean").symlink_to(outside)

    for path in ("Proof.lean", "Alias.lean"):
        check = {"mode": "file", "project": {"name": "demo", "path": path}}
        receipt = evaluate_headless(
            "submitted", check, "a" * 64, projects={"demo": root}
        )
        assert receipt.verdict == "unavailable"


def test_project_requires_lake_root_and_matching_manifest(tmp_path):
    import pytest

    from gimle_client.protocol import manifest_digest
    from gimle_client.worker import project_source

    source = "theorem ok : True := trivial\n"
    proof = tmp_path / "Proof.lean"
    proof.write_text(source)
    config = tmp_path / "lakefile.toml"
    config.write_text('name = "demo"')
    manifest = tmp_path / "lake-manifest.json"
    manifest.write_text("{}\n")
    project = {"path": "Proof.lean", "manifest_sha256": manifest_digest(tmp_path)}
    assert project_source(tmp_path, project, source) == proof
    manifest.write_text('{"packages": []}\n')
    with pytest.raises(ValueError, match="manifest differs"):
        project_source(tmp_path, project, source)
    config.unlink()
    with pytest.raises(ValueError, match="no longer has a Lake file"):
        project_source(tmp_path, project, source)
