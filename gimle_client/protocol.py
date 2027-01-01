"""Shared Glitnir worker protocol and wire types."""

import hashlib
import re
from pathlib import Path, PurePosixPath
from typing import Literal, get_args

from pydantic import BaseModel, ConfigDict, Field

TARGET = "theorem addingZero (n : Nat) : n + 0 = n := "
TOOLCHAIN = "leanprover/lean4:v4.36.0"
HEADLESS = "glitnir.headless/v1"
LegacyChecker = Literal["glitnir-1.0.0", "glitnir-1.4.1", "glitnir-3.1.0"]
LEGACY_CHECKERS = get_args(LegacyChecker)


PROJECT_NAME = r"^[a-zA-Z0-9][a-zA-Z0-9_-]{0,47}$"


def validate_project_path(value: str) -> PurePosixPath:
    """Accept only a relative, portable Lean source path."""
    path = PurePosixPath(value)
    if (
        any(part in {"", ".", ".."} for part in value.split("/"))
        or any(char in value for char in ("\\", "\x00", ":"))
        or path.suffix != ".lean"
        or path.is_absolute()
    ):
        raise ValueError("Expected a project-relative Lean source path.")
    return path


def manifest_digest(root: Path) -> str:
    """Hash the saved Lake dependency manifest without normalizing its bytes."""
    manifest = root / "lake-manifest.json"
    if not manifest.is_file():
        raise ValueError("The project needs a saved lake-manifest.json.")
    with manifest.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def prepared_project(root: Path) -> str:
    """Return the manifest hash for a checkout with a Lake configuration."""
    if not any(
        (root / marker).is_file() for marker in ("lakefile.toml", "lakefile.lean")
    ):
        raise ValueError("Expected a Lake project directory.")
    return manifest_digest(root)


def project_roots(values: list[str]) -> dict[str, Path]:
    """Resolve operator-approved names and local paths."""
    projects = {}
    for value in values:
        name, sep, folder = value.partition("=")
        if (
            not sep
            or not folder
            or not re.fullmatch(PROJECT_NAME, name)
            or name in projects
            or len(projects) == 16
        ):
            raise ValueError("Use up to 16 distinct --project NAME=ROOT settings")
        root = Path(folder).expanduser().resolve(strict=True)
        prepared_project(root)
        projects[name] = root
    return projects


def project_offers(projects: dict[str, Path] | None) -> dict[str, str]:
    """Advertise current manifests only for configured, readable checkouts."""
    offered = {}
    for name, root in (projects or {}).items():
        try:
            offered[name] = prepared_project(root)
        except (OSError, ValueError):
            continue
    return offered


class LeanDiagnostic(BaseModel):
    """First Lean error, using Lean's line and column numbering."""

    model_config = ConfigDict(extra="forbid", strict=True)
    line: int = Field(ge=1)
    column: int = Field(ge=0)
    message: str = Field(min_length=1, max_length=1024)


class Receipt(BaseModel):
    """Observation by the account's trusted worker."""

    model_config = ConfigDict(extra="forbid")
    verdict: Literal["checked", "rejected", "unavailable"]
    message: str = Field(max_length=2048)
    first_lean_error: LeanDiagnostic | None = None
    source_sha256: str | None = Field(default=None, pattern="^[0-9a-f]{64}$")
    environment_sha256: str | None = Field(default=None, pattern="^[0-9a-f]{64}$")
    theorem: str | None = Field(default=None, max_length=128)
    axioms: list[str] | None = Field(default=None, max_length=64)
    toolchain: Literal["leanprover/lean4:v4.36.0"] | None = None
    checker: LegacyChecker | Literal["glitnir.headless/v1"] | None = None
    check_sha256: str | None = Field(default=None, pattern="^[0-9a-f]{64}$")
    proposition_sha256: str | None = Field(default=None, pattern="^[0-9a-f]{64}$")
    claims: dict[str, Literal["checked", "admitted", "assumptions"]] | None = None


def digest(value: str) -> str:
    """Fingerprint protocol input or a high-entropy credential."""
    return hashlib.sha256(value.encode()).hexdigest()
