"""Check the client release boundary and write a portable checksum."""

import hashlib
import os
import tomllib
from pathlib import Path
from zipfile import ZipFile


def main() -> None:
    """Reject unexpected release tags, wheels or files."""
    project = tomllib.loads(Path("pyproject.toml").read_text())["project"]
    version = project["version"]
    if (
        os.getenv("GITHUB_REF_TYPE") == "tag"
        and os.getenv("GITHUB_REF_NAME") != f"v{version}"
    ):
        raise SystemExit(f"Expected tag v{version}")
    prefix = f"gimle_worker-{version}"
    wheel = Path("dist") / f"{prefix}-py3-none-any.whl"
    if list(wheel.parent.glob("*.whl")) != [wheel]:
        raise SystemExit(f"Expected exactly {wheel}")
    expected = {
        f"gimle_client/{name}.py"
        for name in (
            "__init__",
            "cli",
            "investigation_cli",
            "services",
            "signin",
            "library",
            "worker",
            "odin_runner",
            "planning",
            "polling",
            "protocol",
            "publication",
            "report",
        )
    }
    expected.add("gimle_client/report.html")
    expected.update(
        f"{prefix}.dist-info/{name}"
        for name in (
            "METADATA",
            "WHEEL",
            "entry_points.txt",
            "RECORD",
            "licenses/LICENSE",
        )
    )
    with ZipFile(wheel) as archive:
        if sorted(archive.namelist()) != sorted(expected):
            raise SystemExit("Unexpected wheel contents")
        if (
            archive.read(f"{prefix}.dist-info/licenses/LICENSE")
            != Path("LICENSE").read_bytes()
        ):
            raise SystemExit("Packaged license differs from repository license")
    digest = hashlib.sha256(wheel.read_bytes()).hexdigest()
    wheel.with_name("SHA256SUMS").write_text(f"{digest}  {wheel.name}\n")


if __name__ == "__main__":
    main()
