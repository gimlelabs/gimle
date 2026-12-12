"""Export checked candidates as immutable, independently importable Lean modules."""

import json
import subprocess
from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import UUID

import httpx
from pydantic import BaseModel, ConfigDict, Field

from .protocol import (
    HEADLESS,
    TOOLCHAIN,
    Receipt,
    digest,
    prepared_project,
    validate_project_path,
)
from .worker import _checker_env, evaluate_headless, project_source


class Candidate(BaseModel):
    """The declaration and insertion point covered by a candidate receipt."""

    model_config = ConfigDict(extra="forbid", strict=True)
    block: str = Field(min_length=1)
    theorem: str = Field(min_length=1)
    insert_after_line: int = Field(ge=1)


class Project(BaseModel):
    """The worker's enrolled Lake context."""

    model_config = ConfigDict(extra="forbid", strict=True)
    name: str
    path: str
    manifest_sha256: str


class Check(BaseModel):
    """Preserve the field order of the service's canonical check JSON."""

    model_config = ConfigDict(extra="forbid", strict=True)
    mode: str
    candidate: Candidate
    project: Project | None = None


class Record(BaseModel):
    """A complete account-owned candidate response."""

    id: UUID
    source: str
    check: Check
    receipt: Receipt


def _module(record: Record, root: Path) -> str:
    """Materialize only the checked prefix and declaration, never the trailing file."""
    check = record.check
    candidate = check.candidate
    receipt = record.receipt
    if (
        check.mode != "candidate"
        or receipt.verdict != "checked"
        or receipt.checker != HEADLESS
        or receipt.toolchain != TOOLCHAIN
        or receipt.theorem != candidate.theorem
        or not receipt.proposition_sha256
        or not receipt.environment_sha256
        or receipt.axioms is None
        or not set(receipt.axioms).issubset(
            {"propext", "Classical.choice", "Quot.sound"}
        )
        or receipt.source_sha256 != digest(record.source)
        or receipt.check_sha256 != digest(check.model_dump_json(exclude_none=True))
    ):
        raise ValueError(f"Missing or mismatched candidate receipt for {record.id}")
    if check.project:
        project_source(root, check.project.model_dump(), record.source)
    lines = record.source.split("\n")
    if candidate.insert_after_line > len(lines):
        raise ValueError("Invalid candidate insertion point")
    prefix = lines[: candidate.insert_after_line]
    # Avoid duplicating shared project declarations across sibling modules.
    if check.project and any(
        line.strip() and not line.strip().startswith(("--", "import "))
        for line in prefix
    ):
        raise ValueError("Choose a project insertion point immediately after imports.")
    return "\n".join(prefix + [candidate.block, ""])


def export_library(
    client: httpx.Client,
    key: str,
    root: Path,
    checks: list[UUID],
    *,
    recheck: str | None = None,
) -> dict:
    """Write a content-addressed import tree. Only run reviewed files on explicit request."""
    if not 1 <= len(checks) <= 64 or len(set(checks)) != len(checks):
        raise ValueError("Provide 1–64 distinct Glitnir check IDs.")
    root = root.resolve(strict=True)
    manifest = prepared_project(root)
    if (root / "lean-toolchain").read_text(encoding="utf-8").strip() != TOOLCHAIN:
        raise ValueError(f"Expected {TOOLCHAIN} in lean-toolchain.")
    files = {}
    entries = {}
    for job in sorted(checks):
        response = client.get(
            f"/v1/glitnir/checks/{job}", headers={"Authorization": "Bearer " + key}
        )
        response.raise_for_status()
        try:
            record = Record.model_validate(response.json())
        except ValueError:
            raise ValueError(
                f"Expected a complete Glitnir candidate for {job}"
            ) from None
        if record.id != job or record.receipt.theorem in entries:
            raise ValueError("Unexpected check identity or duplicate theorem name.")
        module = "L" + job.hex
        source = _module(record, root)
        files[module + ".lean"] = source
        entries[record.receipt.theorem] = {
            "module": module,
            "check_id": str(job),
            "module_sha256": digest(source),
            "receipt": record.receipt.model_dump(exclude_none=True),
            "project": record.check.project.model_dump()
            if record.check.project
            else None,
        }
    index = {
        "format": 1,
        "manifest_sha256": manifest,
        "toolchain": TOOLCHAIN,
        "lemmas": entries,
    }
    files["receipts.json"] = json.dumps(index, sort_keys=True, indent=2) + "\n"
    name = "GimleV" + digest(files["receipts.json"])[:24]
    files["All.lean"] = "".join(
        f"import {name}.{entry['module']}\n" for entry in entries.values()
    )
    directory = root / name
    if directory.is_symlink():
        raise ValueError("Refusing a linked library directory.")
    if directory.exists():
        if (
            not directory.is_dir()
            or set(files) != {p.name for p in directory.iterdir()}
            or any(
                p.is_symlink()
                or not p.is_file()
                or p.read_bytes() != files[p.name].encode()
                for p in directory.iterdir()
            )
        ):
            raise ValueError(
                "Library contents changed. Inspect the existing directory before retrying."
            )
    elif recheck:
        raise ValueError("Export and review this version before rechecking it.")
    else:
        with TemporaryDirectory(dir=root) as temp:
            folder = Path(temp) / name
            folder.mkdir()
            for filename, text in files.items():
                (folder / filename).write_bytes(text.encode())
            folder.rename(directory)
    result = {
        "verification": "candidate receipts only",
        "directory": name,
        "lakefile_toml": f'[[lean_lib]]\nname = "{name}"',
        "build": f"lake build {name}.All",
        "import": f"import {name}.All",
        "theorems": list(entries),
    }

    if recheck:
        result["local_receipts"] = _recheck(root, manifest, name, entries, recheck)
        result["verification"] = "local files checked"
    return result


def _recheck(
    root: Path, manifest: str, name: str, entries: dict, consumer: str
) -> dict:
    """Rebuild the reviewed import tree and replay each leaf and consumer."""
    path = validate_project_path(consumer)
    if (
        not (root / path).resolve(strict=True).is_relative_to(root)
        or path.parts[0] == name
    ):
        raise ValueError("Choose a separate project-relative consumer file.")
    try:
        subprocess.run(
            ["lake", "build", name + ".All"],
            cwd=root,
            env=_checker_env(),
            stdout=subprocess.DEVNULL,
            check=True,
            timeout=600,
        )
    except (subprocess.CalledProcessError, subprocess.TimeoutExpired):
        raise ValueError(
            "Lake build failed. Register the library and check its imports."
        ) from None
    targets = {
        f"{name}/{item['module']}.lean": theorem for theorem, item in entries.items()
    }
    targets[consumer] = None
    receipts = {}
    for filename, theorem in targets.items():
        project = {"name": "local", "path": filename, "manifest_sha256": manifest}
        check = {"mode": "file", "project": project}
        source = (root / filename).read_text(encoding="utf-8")
        if theorem and digest(source) != entries[theorem]["module_sha256"]:
            raise ValueError("Library changed during build.")
        binding = digest(json.dumps(check, separators=(",", ":"), ensure_ascii=False))
        receipt = evaluate_headless(source, check, binding, projects={"local": root})
        if receipt.verdict != "checked" or (
            theorem and (receipt.claims or {}).get(theorem) != "checked"
        ):
            raise ValueError(f"{filename} did not verify: {receipt.message}")
        receipts[filename] = receipt.model_dump(exclude_none=True)
    return receipts
