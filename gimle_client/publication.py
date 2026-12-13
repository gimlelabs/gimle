"""Export a checked Odin objective without executing code from the study."""

import json
import re
import tomllib
from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import UUID

import httpx

from .library import Record, _module, permitted_axioms
from .protocol import TOOLCHAIN, digest, validate_project_path


def _objective(
    client: httpx.Client,
    key: str,
    study: UUID,
    root: Path,
    *,
    notebook: bool,
    discussion: bool,
) -> tuple[str, dict]:
    """Bind the study objective to its original Odin target and Glitnir check."""

    def fetch(route: str) -> dict:
        response = client.get(
            "/v1/" + route, headers={"Authorization": "Bearer " + key}
        )
        response.raise_for_status()
        return response.json()

    data = fetch(f"odin/research/{study}")
    goal = data["plan"].get("objective")
    if data["id"] != str(study) or not data["solved"] or not goal:
        raise ValueError("Select a study round with a verified Lean objective.")
    for item in data["reusable"]:
        if item["proposition"] != goal:
            continue
        run_id = UUID(item["run"])
        run = fetch(f"odin/runs/{run_id}")
        theorem = item["theorem"]
        if (
            run["id"] != str(run_id)
            or run["theorem"] != theorem
            or run["proposition"] != goal
            or run.get("project") != data["project"]
        ):
            raise ValueError("Odin run does not match the study.")
        target = f"gimleOdinTarget_{run_id.hex}"
        header = f"set_option autoImplicit false\ndef {target} : Prop := ({goal})\ntheorem {theorem} : {target} := by\n"
        for attempt in run["attempts"]:
            if attempt.get("check_status") != "checked":
                continue
            job = UUID(attempt["check_id"])
            record = Record.model_validate(fetch(f"glitnir/checks/{job}"))
            check = record.check
            if (
                record.id != job
                or check.candidate.theorem != theorem
                or (check.project.model_dump() if check.project else None)
                != data["project"]
                or check.candidate.insert_after_line != run.get("insert_after_line", 2)
            ):
                raise ValueError("Glitnir check does not match the run.")
            if not permitted_axioms(record.receipt):
                continue
            source = _module(record, root)
            if not (check.candidate.block if check.project else source).startswith(
                header
            ):
                raise ValueError("Unexpected Odin objective declaration.")
            index = {
                "study": str(study),
                "run": str(run_id),
                "check_id": str(job),
                "theorem": theorem,
                "objective": goal,
                "project": data["project"],
                "receipt": record.receipt.model_dump(exclude_none=True),
            }
            if notebook:
                source = _notebook(source, index, data, discussion, header)
            return source, index
    raise ValueError("No checked attempt for this objective in the study history.")


def _quoted(text: str) -> str:
    """Keep untrusted prose on one line inside an inert Markdown code span."""
    value = " ".join(text.split())
    value = value.replace("/-", "/ −").replace("-/", "− /")
    return (
        "` "
        + value.translate(
            str.maketrans({"`": "ˋ", "[": "［", "]": "］", "<": "‹", ">": "›"})
        )
        + " `"
    )


def _notebook(
    source: str, index: dict, study: dict, discussion: bool, header: str
) -> str:
    """Place Glitnir prose after imports without changing the checked proof."""
    prefix, marker, rest = source.partition(header)
    body = marker + rest
    title = index["theorem"]
    if not re.fullmatch("[a-zA-Z][a-zA-Z0-9_]{0,79}", title):
        raise ValueError("Invalid notebook theorem name.")
    parts = [f"# {title}"]
    if discussion:
        parts.append("## Research question\n\n" + _quoted(study["problem"]))
    goal = index["objective"]
    unsafe = any(token in goal for token in ("/-", "-/", "`", "\r", "\n"))
    statement = (
        "See the Lean definition below for the exact statement."
        if unsafe
        else f"`{goal}`"
    )
    parts.extend(["## Lean objective", statement])
    node = next(
        (node for node in study.get("graph", []) if node.get("run") == index["run"]),
        None,
    )
    if node and node["depends_on"]:
        parts.append(
            "Odin supplied the following prerequisites to the prover. Their proofs are included in the term below.\n\n"
            + "\n".join("- " + _quoted(name) for name in node["depends_on"])
        )
    if discussion:
        for step in study["steps"]:
            if (
                step["phase"] == "compare"
                and step["team"] == ""
                and step.get("failed") is False
                and not step.get("cancelled")
                and not step.get("timed_out")
                and step.get("notes")
            ):
                parts.append(
                    f"## Round {int(study['round'])} · Team comparison\n\nThese are the agents’ observations. Lean checks only the formal proof.\n\n"
                    + _quoted(step["notes"])
                )
    parts.append(
        "## Proof\n\nThe definition fixes the goal before the proof term is introduced."
    )
    closing = "## Reproduce the result\n\nGlitnir checked the original candidate. Its receipt is in `receipts.json`. Build this module with `lake build GimleResult` and run Glitnir on this file for a fresh check."
    return (
        prefix
        + "/-!\n"
        + "\n\n".join(parts)
        + "\n-/\n\n"
        + body
        + "\n/-!\n"
        + closing
        + "\n-/\n"
    )


def _read(path: Path) -> str:
    """Never follow links when collecting local project files."""
    if path.resolve(strict=True) != path or not path.is_file():
        raise ValueError(f"Expected a regular file without links: {path.name}")
    return path.read_bytes().decode("utf-8")


def _portable(value: object) -> None:
    """Reject machine-specific paths and authenticated dependency URLs."""
    if isinstance(value, dict):
        for item in value.values():
            _portable(item)
    elif isinstance(value, list):
        for item in value:
            _portable(item)
    elif isinstance(value, str) and (
        value.startswith(("/", "~", "git@"))
        or "\\" in value
        or ".." in value.split("/")
        or ("://" in value and not re.fullmatch(r"https://[A-Za-z0-9._:/-]+", value))
    ):
        raise ValueError(
            "Use portable relative paths and public HTTPS URLs in Lake files."
        )


def _project_files(root: Path, vendor: list[str], include: list[str]) -> dict[str, str]:
    """Copy only reviewed inputs, omitting caches, notebooks and unrelated sources."""
    config = _read(root / "lakefile.toml")
    settings = tomllib.loads(config)
    if any(
        entry["name"] == "GimleResult"
        for kind in ("lean_lib", "lean_exe")
        for entry in settings.get(kind, [])
    ):
        raise ValueError("GimleResult is reserved for the exported theorem.")
    if (root / "lakefile.lean").exists() or settings.get("srcDir", ".") != ".":
        raise ValueError("Use a lakefile.toml project with sources at the root.")
    toolchain = _read(root / "lean-toolchain")
    if toolchain.strip() != TOOLCHAIN:
        raise ValueError(f"Expected {TOOLCHAIN} in lean-toolchain.")
    manifest = _read(root / "lake-manifest.json")
    files = {
        "lean-toolchain": toolchain,
        "lake-manifest.json": manifest,
        "lakefile.toml": config + '\n[[lean_lib]]\nname = "GimleResult"\n',
    }
    for package in json.loads(manifest)["packages"]:
        if package["type"] == "git" and re.fullmatch(
            "[0-9a-f]{40}", package.get("rev", "")
        ):
            continue
        folder = package.get("dir", "")
        if (
            package["type"] != "path"
            or not re.fullmatch("[A-Za-z0-9_-]+", folder)
            or folder not in vendor
        ):
            raise ValueError(
                "Use pinned Git dependencies or explicitly --vendor each local dependency directly under the root."
            )
        base = root / folder
        if base.resolve(strict=True) != base or not base.is_dir():
            raise ValueError("Expected an unlinked local package directory.")
        if not (base / "lakefile.toml").is_file() or (base / "lakefile.lean").exists():
            raise ValueError("Vendored dependencies require a lakefile.toml.")
        for directory, dirs, names in base.walk(on_error=_walk_error):
            if directory != base and {"lakefile.toml", "lakefile.lean"}.intersection(
                names
            ):
                dirs.clear()
                continue
            dirs[:] = [d for d in dirs if not d.startswith(".")]
            for name in names:
                if name.startswith("."):
                    continue
                if name.endswith(".lean") or name in {
                    "lakefile.toml",
                    "lake-manifest.json",
                    "lean-toolchain",
                    "LICENSE",
                    "LICENSE.md",
                }:
                    file = directory / name
                    files[file.relative_to(root).as_posix()] = _read(file)
    for filename in include:
        path = validate_project_path(filename)
        if any(part.startswith(".") for part in path.parts) or path.as_posix() in files:
            raise ValueError("Choose distinct non-hidden Lean files.")
        files[path.as_posix()] = _read(root / path)
    for filename, content in files.items():
        if Path(filename).name == "lakefile.toml":
            _portable(tomllib.loads(content))
        elif Path(filename).name == "lake-manifest.json":
            _portable(json.loads(content))
    return files


def _walk_error(error: OSError) -> None:
    """Abort if a package cannot be read in full."""
    raise error


def export_project(
    client: httpx.Client,
    key: str,
    study: UUID,
    root: Path,
    output: Path,
    *,
    vendor: list[str] | None = None,
    include: list[str] | None = None,
    notebook: bool = False,
    discussion: bool = False,
) -> dict:
    """Write an independent Lake project only after validating the complete selection."""
    if discussion and not notebook:
        raise ValueError("Use --include-discussion with --notebook.")
    if output.exists() or output.is_symlink():
        raise FileExistsError("Choose a new export directory.")
    root = root.resolve(strict=True)
    try:
        source, index = _objective(
            client, key, study, root, notebook=notebook, discussion=discussion
        )
        if index["project"]:
            files = _project_files(root, vendor or [], include or [])
            if (
                digest(files["lake-manifest.json"])
                != index["project"]["manifest_sha256"]
            ):
                raise ValueError("Lake manifest changed during export.")
        else:
            files = {
                "lean-toolchain": TOOLCHAIN + "\n",
                "lakefile.toml": 'name = "publication"\n[[lean_lib]]\nname = "GimleResult"\n',
            }
    except (KeyError, TypeError, AttributeError) as error:
        raise ValueError("Incomplete study, run, check or Lake manifest.") from error
    if "GimleResult.lean" in files:
        raise ValueError("GimleResult is reserved for the exported theorem.")
    files["GimleResult.lean"] = source
    index["files"] = {name: digest(content) for name, content in files.items()}
    files["receipts.json"] = json.dumps(index, sort_keys=True, indent=2) + "\n"
    files["README.md"] = (
        "# Odin Research objective\n\nReview the Lean sources and dependencies before running `lake build GimleResult`. The receipt covers the original Glitnir candidate. Rebuild independently to check the exported module.\n"
    )
    with TemporaryDirectory(dir=output.parent) as temp:
        stage = Path(temp) / "project"
        stage.mkdir()
        for filename, content in files.items():
            dest = stage / filename
            dest.parent.mkdir(parents=True, exist_ok=True)
            with dest.open("xb") as stream:
                stream.write(content.encode())
        stage.rename(output)
    return {
        "directory": str(output),
        "theorem": index["theorem"],
        "check_id": index["check_id"],
        "build": "lake build GimleResult",
        "verification": "original candidate receipt only",
    }
