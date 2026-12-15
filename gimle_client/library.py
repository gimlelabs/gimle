"""Export checked candidates as immutable, independently importable Lean modules."""

import hashlib
import json
import os
import subprocess
import time
from collections import defaultdict
from collections.abc import Iterator
from dataclasses import dataclass, field
from graphlib import CycleError, TopologicalSorter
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


def permitted_axioms(receipt: Receipt) -> bool:
    """Match the research service's standard Lean axiom policy."""
    return receipt.axioms is not None and set(receipt.axioms).issubset(
        {"propext", "Classical.choice", "Quot.sound"}
    )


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
        or not permitted_axioms(receipt)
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


def _module_inventory(root: Path, search_path: str) -> frozenset[Path] | None:
    """Track resolution order changes, including shadowing by external packages."""
    modules = set()
    for entry in search_path.split(os.pathsep):
        directory = (root / entry).resolve()
        if not directory.is_dir():
            return None
        for folder, dirs, files in directory.walk(on_error=_raise_walk_error):
            # Path.walk reports directory symlinks under files. Fall back to
            # Lean rather than rely on an incomplete or cyclic inventory.
            for name in files:
                path = folder / name
                if path.is_symlink():
                    return None
                if name.endswith(".lean"):
                    modules.add(path)
    return frozenset(modules)


@dataclass
class ImportCache:
    """One watch session's Lean dependency edges. Never stores receipts."""

    context: tuple = ()
    edges: dict[str, tuple[str, set[str]]] = field(default_factory=dict)
    hits: int = 0

    def prepare(self, root: Path, search_path: str, inputs: dict[str, str]) -> None:
        """Invalidate on resolution changes, file additions, removal or Lake edits."""
        modules = _module_inventory(root, search_path)
        context = (
            modules,
            root,
            search_path,
            frozenset(inputs),
            frozenset(
                (path, sha)
                for path, sha in inputs.items()
                if not path.endswith(".lean") or Path(path).name == "lakefile.lean"
            ),
        )
        if modules is None or context != self.context:
            self.edges.clear()
            self.context = context
        self.hits = 0


def export_library(
    client: httpx.Client,
    key: str,
    root: Path,
    checks: list[UUID],
    *,
    recheck: str | None = None,
    recheck_dependents: bool = False,
    import_cache: ImportCache | None = None,
) -> dict:
    """Write a content-addressed import tree. Only run reviewed files on explicit request."""
    if recheck is not None and recheck_dependents:
        raise ValueError("Choose one recheck mode.")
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
    elif recheck is not None or recheck_dependents:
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

    if recheck_dependents:
        graph = (
            _source_imports(root, import_cache)
            if import_cache is not None
            else _source_imports(root)
        )
        if import_cache is not None:
            result["import_cache_hits"] = import_cache.hits
        consumers = _dependents(graph, name, entries)
        build = ["./" + path + ":deps" for path in consumers]
        result["dependents"] = consumers
    elif recheck is not None:
        consumers = [recheck]
        build = []
    else:
        return result
    result["local_receipts"] = _recheck(root, manifest, name, entries, consumers, build)
    result["verification"] = "local files checked"
    return result


def _source_imports(
    root: Path, cache: ImportCache | None = None
) -> dict[str, set[str]]:
    """Ask the pinned Lean frontend to resolve imports using Lake's source path."""
    env = _checker_env()
    current = "Lake source path"
    graph = {}
    try:
        env["LEAN_SRC_PATH"] = subprocess.run(
            ["lake", "env", "printenv", "LEAN_SRC_PATH"],
            cwd=root,
            env=env,
            capture_output=True,
            text=True,
            check=True,
            timeout=60,
        ).stdout.strip()
        if cache is not None:
            inputs = _watch_inputs(root)
            cache.prepare(root, env["LEAN_SRC_PATH"], inputs)
        for folder, dirs, files in root.walk(on_error=_raise_walk_error):
            if folder != root and {"lakefile.toml", "lakefile.lean"}.intersection(
                files
            ):
                dirs.clear()
                continue
            dirs[:] = sorted(d for d in dirs if not d.startswith("."))
            for filename in sorted(files):
                path = folder / filename
                if (
                    filename.startswith(".")
                    or path.suffix != ".lean"
                    or path == root / "lakefile.lean"
                ):
                    continue
                current = path.relative_to(root).as_posix()
                validate_project_path(current)
                if path.is_symlink() or not path.is_file():
                    raise ValueError(f"Expected a regular Lean file: {current}")
                if cache is not None:
                    key = inputs.get(current)
                    cached = cache.edges.get(current)
                    if cached and cached[0] == key:
                        graph[current] = cached[1].copy()
                        cache.hits += 1
                        continue
                output = subprocess.run(
                    ["lean", "--src-deps", str(path)],
                    cwd=root,
                    env=env,
                    capture_output=True,
                    text=True,
                    check=True,
                    timeout=60,
                ).stdout
                dependencies = {
                    (root / line).resolve() for line in output.splitlines() if line
                }
                graph[current] = {
                    dep.relative_to(root).as_posix()
                    for dep in dependencies
                    if dep.is_relative_to(root)
                }
                if cache is not None and key is not None:
                    cache.edges[current] = (key, graph[current].copy())
    except (subprocess.CalledProcessError, subprocess.TimeoutExpired) as error:
        raise ValueError(
            f"Could not resolve imports for {current}. Check Lake and the project imports."
        ) from error
    return graph


def _raise_walk_error(error: OSError) -> None:
    """Never claim complete discovery after an unreadable directory."""
    raise error


def _dependents(graph: dict[str, set[str]], name: str, entries: dict) -> list[str]:
    """Find all consumers of this reviewed version, dependencies first."""
    seeds = {f"{name}/All.lean"} | {
        f"{name}/{item['module']}.lean" for item in entries.values()
    }
    reverse = defaultdict(set)
    for path, imports in graph.items():
        for dependency in imports:
            reverse[dependency].add(path)
    affected = set(seeds)
    pending = list(seeds)
    while pending:
        for path in reverse[pending.pop()] - affected:
            affected.add(path)
            pending.append(path)
    affected -= seeds
    if not affected:
        raise ValueError(
            "No dependent Lean files found for this library version. Check the imports."
        )
    order = TopologicalSorter()
    for path in sorted(affected):
        order.add(path, *sorted(graph[path] & affected))
    try:
        return list(order.static_order())
    except CycleError as error:
        raise ValueError(
            f"Import cycle among dependent files: {error.args[1]}"
        ) from error


def _recheck(
    root: Path,
    manifest: str,
    name: str,
    entries: dict,
    consumers: list[str],
    build: list[str],
) -> dict:
    """Rebuild the reviewed import tree and replay each leaf and consumer."""
    snapshots = {}
    for consumer in consumers:
        path = root / validate_project_path(consumer)
        if (
            path.resolve(strict=True) != path
            or path.is_relative_to(root / name)
            or not path.is_file()
        ):
            raise ValueError("Choose a separate project-relative consumer file.")
        snapshots[consumer] = path.read_bytes()
    try:
        subprocess.run(
            ["lake", "build", name + ".All", *build],
            cwd=root,
            env=_checker_env(),
            stdout=subprocess.DEVNULL,
            check=True,
            timeout=600,
        )
    except (subprocess.CalledProcessError, subprocess.TimeoutExpired):
        raise ValueError(
            "Lake build failed. Register the library and dependent modules and check their imports."
        ) from None
    targets = {
        f"{name}/{item['module']}.lean": theorem for theorem, item in entries.items()
    }
    targets.update(dict.fromkeys(consumers))
    receipts = {}
    for filename, theorem in targets.items():
        project = {"name": "local", "path": filename, "manifest_sha256": manifest}
        check = {"mode": "file", "project": project}
        path = root / filename
        if path.resolve(strict=True) != path or not path.is_file():
            raise ValueError(f"Source path changed during build: {filename}")
        content = path.read_bytes()
        if filename in snapshots and content != snapshots[filename]:
            raise ValueError(f"Source changed during build: {filename}")
        source = content.decode("utf-8")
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


def _watch_inputs(root: Path) -> dict[str, str]:
    """Fingerprint local sources and Lake inputs, ignoring build products."""
    files = {}
    for folder, dirs, names in root.walk(on_error=_raise_walk_error):
        reviewed = folder.parent == root and folder.name.startswith("GimleV")
        if reviewed:
            for d in dirs:
                files[(folder / d).relative_to(root).as_posix()] = "directory"
            dirs.clear()
        else:
            dirs[:] = [d for d in dirs if not d.startswith(".")]
        for name in names:
            if (
                not reviewed
                and not name.endswith(".lean")
                and name
                not in {
                    "lake-manifest.json",
                    "lakefile.toml",
                    "lean-toolchain",
                }
            ):
                continue
            path = folder / name
            if path.is_symlink() or not path.is_file():
                raise ValueError(f"Expected a regular file: {path}")
            with path.open("rb") as stream:
                files[path.relative_to(root).as_posix()] = hashlib.file_digest(
                    stream, "sha256"
                ).hexdigest()
    return files


def watch_library(
    client: httpx.Client, key: str, root: Path, checks: list[UUID]
) -> Iterator[dict]:
    """Replay trusted consumers on edits, discarding results overtaken by a save."""
    root = root.resolve(strict=True)
    previous = None
    cache = ImportCache()
    while True:
        try:
            before = _watch_inputs(root)
            if before != previous:
                try:
                    result = export_library(
                        client,
                        key,
                        root,
                        checks,
                        recheck_dependents=True,
                        import_cache=cache,
                    )
                except ValueError as error:
                    result = {"verification": "stale", "error": str(error)}
                if _watch_inputs(root) == before:
                    previous = before
                    yield result
                else:
                    cache = ImportCache()
                    previous = None
        except (
            OSError,
            ValueError,
            httpx.RequestError,
            httpx.HTTPStatusError,
        ) as error:
            if (
                isinstance(error, httpx.HTTPStatusError)
                and error.response.status_code < 500
            ):
                raise
            cache = ImportCache()
            previous = None
            yield {
                "verification": "stale",
                "error": "Cannot read project or receipts. Retrying.",
            }
        time.sleep(2)
