"""Glitnir worker for account-owned proof jobs."""

import argparse
import getpass
import json
import os
import re
import secrets
import subprocess
import sys
import tempfile
import time
import warnings
from collections.abc import Callable
from contextlib import nullcontext
from importlib import metadata
from pathlib import Path

import httpx

from .polling import TRANSIENT, poll, worker_headers
from .protocol import (
    HEADLESS,
    LEGACY_CHECKERS,
    TARGET,
    TOOLCHAIN,
    LeanDiagnostic,
    Receipt,
    digest,
    manifest_digest,
    project_offers,
    project_roots,
    validate_project_path,
)


def _checker_env() -> dict[str, str]:
    """Give Lean the pinned toolchain without the worker's credentials."""
    env = {
        key: os.environ[key]
        for key in ("HOME", "PATH", "TMPDIR", "LANG", "ELAN_HOME")
        if key in os.environ
    }
    # Only the headless reader gets the cache location and trust policy.
    cache_keys = ("GLITNIR_SHARED_CACHE", "GLITNIR_CACHE_SIGNERS")
    if all(os.path.isabs(os.getenv(key, "")) for key in cache_keys):
        env.update({key: os.environ[key] for key in cache_keys})
    env.update(ELAN_TOOLCHAIN=TOOLCHAIN, GLITNIR_EXECUTION_BACKEND="local")
    return env


def _supports_headless() -> bool:
    try:
        probe = subprocess.run(
            [sys.executable, "-I", "-m", "glitnir.service.headless", "--version"],
            env=_checker_env(),
            check=False,
            capture_output=True,
            timeout=15,
        )
    except (OSError, subprocess.TimeoutExpired):
        return False
    return probe.returncode == 0 and probe.stdout.strip() == HEADLESS.encode()


def _headless(
    source: str, candidate: dict | None = None, *, saved_path: Path | None = None
) -> dict:
    """Invoke Glitnir's versioned subprocess interface with a stripped environment."""
    request = {"source_sha256": digest(source)}
    if candidate is not None:
        request["candidate"] = candidate
    scratch = (
        tempfile.TemporaryDirectory(prefix="gimle-check-")
        if saved_path is None
        else nullcontext(str(saved_path.parent))
    )
    with scratch as directory:
        path = saved_path or Path(directory) / "Candidate.lean"
        if saved_path is None:
            path.write_bytes(source.encode())
        process = subprocess.run(
            [sys.executable, "-I", "-m", "glitnir.service.headless", str(path)],
            input=json.dumps(request).encode(),
            check=False,
            cwd=directory,
            env=_checker_env(),
            capture_output=True,
            timeout=300,
        )
    if process.returncode:
        raise ValueError("Install a Glitnir wheel with headless v1 support.")
    response = json.loads(process.stdout)
    if (
        not isinstance(response, dict)
        or response.get("schema") != HEADLESS
        or response.get("source_sha256") != request["source_sha256"]
        or response.get("toolchain") != TOOLCHAIN
        or response.get("mode") != ("candidate" if candidate is not None else "file")
        or not isinstance(response.get("result"), dict)
    ):
        raise ValueError("Invalid or unbound Glitnir headless response.")
    if candidate is not None and (
        response.get("candidate_sha256") != digest(candidate["block"])
        or response.get("theorem") != candidate["theorem"]
        or response.get("insert_after_line") != candidate["insert_after_line"]
    ):
        raise ValueError("Glitnir did not bind the candidate inputs.")
    return response


def evaluate(source: str) -> Receipt:
    """Preserve the existing addingZero contract for legacy jobs."""
    binding = {"source_sha256": digest(source)}

    def outcome(verdict, message, **fields):
        return Receipt(verdict=verdict, message=message[:2048], **binding, **fields)

    if not source.startswith(TARGET):
        return outcome(
            "rejected",
            "The candidate must preserve the published addingZero declaration prefix.",
        )
    try:
        checker = f"glitnir-{metadata.version('glitnir')}"
        if checker not in LEGACY_CHECKERS:
            return outcome("unavailable", "Unsupported Glitnir version for the pilot.")
        report = _headless(source)["result"]
    except (OSError, subprocess.TimeoutExpired, ValueError) as error:
        return outcome("unavailable", str(error))
    if report.get("status") == "unavailable":
        return outcome(
            "unavailable", str(report.get("message", "Checker unavailable."))
        )
    if report.get("source_sha256") != binding["source_sha256"]:
        return outcome("unavailable", "The checker did not bind the saved source.")
    if report.get("status") == "rejected":
        return outcome(
            "rejected",
            report["message"],
            checker=checker,
            first_lean_error=report.get("first_lean_error"),
        )
    claims = report.get("theorems") or []
    if not isinstance(claims, list) or not all(isinstance(c, dict) for c in claims):
        return outcome("unavailable", "Invalid theorem list from checker.")
    claim = next((c for c in claims if c.get("name") == "addingZero"), {})
    raw_axioms = claim.get("axioms")
    axioms = None
    if isinstance(raw_axioms, list):
        if not all(
            isinstance(a, dict) and isinstance(a.get("name"), str) for a in raw_axioms
        ):
            return outcome("unavailable", "Invalid axiom list from checker.")
        axioms = [a["name"][:128] for a in raw_axioms[:64]]
    environment = report.get("environment_sha256")
    if environment is not None and not re.fullmatch("[0-9a-f]{64}", str(environment)):
        return outcome("unavailable", "Invalid checker environment digest.")
    fields = {
        "theorem": claim.get("name"),
        "axioms": axioms,
        "checker": checker,
        "toolchain": TOOLCHAIN,
        "environment_sha256": environment,
    }
    if (
        report.get("status") == "checked_snapshot"
        and len(claims) == 1
        and (
            claim.get("status") == "checked"
            and claim.get("axioms") == []
            and not claim.get("example")
            and claim.get("type") == "∀ (n : Nat), Eq (instHAdd.hAdd n 0) n"
            and fields["environment_sha256"]
            and not report.get("withheld")
            and not report.get("non_claims")
        )
    ):
        return outcome(
            "checked", "Glitnir independently replayed the named theorem.", **fields
        )
    withheld = report.get("withheld")
    diagnostic = withheld.get("message") if isinstance(withheld, dict) else None
    return outcome(
        "rejected",
        str(
            diagnostic
            or "The submitted source did not establish the single, axiom-free addingZero target."
        ),
        **fields,
    )


def project_source(root: Path, project: dict, source: str) -> Path:
    """Resolve an enrolled project's exact saved file under that Lake root."""
    if not any(
        (root / marker).is_file() for marker in ("lakefile.lean", "lakefile.toml")
    ):
        raise ValueError("The configured Lake project no longer has a Lake file.")
    try:
        path = (root / validate_project_path(project["path"])).resolve(strict=True)
    except OSError:
        raise ValueError("The saved project file could not be opened.") from None
    if not path.is_relative_to(root) or not path.is_file():
        raise ValueError("The source path is outside the configured project.")
    if len(path.relative_to(root).parts) > 64:
        raise ValueError("The source exceeds Glitnir's Lake root discovery depth.")
    for parent in path.parents:
        if parent == root:
            break
        if any(
            (parent / marker).is_file() for marker in ("lakefile.lean", "lakefile.toml")
        ):
            raise ValueError("Configure the nested Lake project directly.")
    with path.open("rb") as saved:
        if saved.read(64_001).replace(b"\r\n", b"\n") != source.encode():
            raise ValueError(
                "The saved project file differs from the submitted source."
            )
    try:
        manifest = manifest_digest(root)
    except OSError:
        raise ValueError("The saved Lake manifest could not be opened.") from None
    if manifest != project["manifest_sha256"]:
        raise ValueError("The project Lake manifest differs from the submitted hash.")
    return path


def evaluate_headless(
    source: str,
    check: dict,
    check_sha256: str,
    *,
    projects: dict[str, Path] | None = None,
) -> Receipt:
    """Convert a headless file or candidate result into a queue receipt."""
    binding = {
        "source_sha256": digest(source),
        "checker": HEADLESS,
        "check_sha256": check_sha256,
    }
    candidate = check.get("candidate")
    project = check.get("project")
    root = None
    try:
        if project:
            root = (projects or {}).get(project["name"])
            if root is None:
                raise ValueError("This worker has no matching Lake project.")
            saved_path = project_source(root, project, source)
            response = _headless(source, candidate, saved_path=saved_path)
            if project_source(root, project, source) != saved_path:
                raise ValueError("The saved project path changed while checking.")
        else:
            response = _headless(source, candidate)
        result = response["result"]
        status = result["status"]
        message = result["message"]
        fields = {"toolchain": TOOLCHAIN}
        if candidate is not None:
            if status not in {"checked", "rejected", "unavailable"}:
                raise ValueError("Invalid candidate status.")
            fields.update(
                theorem=response["theorem"],
                environment_sha256=response["environment_sha256"],
                axioms=result.get("axioms"),
                proposition_sha256=result.get("proposition_sha256"),
            )
        elif status == "checked_snapshot":
            if result["source_sha256"] != binding["source_sha256"]:
                raise ValueError("Glitnir did not bind the saved source.")
            claims = {item["name"]: item["status"] for item in result["theorems"]}
            fields.update(
                environment_sha256=result["environment_sha256"], claims=claims
            )
            status = (
                "checked"
                if not result["withheld"]
                and claims
                and all(claim == "checked" for claim in claims.values())
                else "rejected"
            )
            if status == "rejected":
                withheld = result.get("withheld") or {}
                message = withheld.get("message") or (
                    "The file did not produce a complete snapshot of checked theorems."
                )
        elif status == "rejected":
            if result["source_sha256"] != binding["source_sha256"] or not result.get(
                "first_lean_error"
            ):
                raise ValueError(
                    "Glitnir did not bind a Lean error to the saved source."
                )
        elif status != "unavailable":
            raise ValueError("Invalid file status.")
        if (
            candidate is None
            and status == "rejected"
            and result.get("first_lean_error")
        ):
            diagnostic = LeanDiagnostic.model_validate(result["first_lean_error"])
            if root is not None:
                diagnostic.message = diagnostic.message.replace(str(root) + "/", "")
            fields["first_lean_error"] = diagnostic
            message = f"Line {diagnostic.line}, column {diagnostic.column}: {diagnostic.message}"
        if status == "checked" and not fields.get("environment_sha256"):
            raise ValueError("Checked result has no environment digest.")
        if root is not None:
            message = message.replace(str(root) + "/", "")
        receipt = Receipt(verdict=status, message=message[:2048], **binding, **fields)
        if receipt.first_lean_error and len(receipt.model_dump_json()) > 16000:
            # Partial claims are optional on rejection. Keep the actual error.
            receipt.claims = None
        if len(receipt.model_dump_json()) > 16000:
            raise ValueError("The check report exceeds the receipt size limit.")
        return receipt
    except (
        OSError,
        subprocess.TimeoutExpired,
        ValueError,
        KeyError,
        TypeError,
    ) as error:
        message = (
            "Glitnir exceeded the worker's check deadline."
            if isinstance(error, subprocess.TimeoutExpired)
            else str(error)
        )
        if root is not None:
            message = message.replace(str(root) + "/", "")
        return Receipt(verdict="unavailable", message=message[:2048], **binding)


def run_once(
    client: httpx.Client,
    projects: dict[str, Path] | None = None,
    *,
    lease: str | None = None,
) -> bool:
    """Claim one request and deliver its result, retrying the same completion."""
    lease = lease or secrets.token_urlsafe(32)
    for attempt in range(3):
        try:
            response = client.post(
                "/v1/glitnir/worker/claim",
                json={
                    "lease": lease,
                    "protocol": HEADLESS,
                    "projects": project_offers(projects),
                },
            )
            if response.status_code in TRANSIENT and attempt < 2:
                time.sleep(attempt + 1)
                continue
            break
        except httpx.TransportError:
            if attempt == 2:
                raise
            time.sleep(attempt + 1)
    response.raise_for_status()
    job = response.json()
    if job is None:
        return False
    result = (
        evaluate_headless(
            job["source"], job["check"], job["check_sha256"], projects=projects
        )
        if "check" in job
        else evaluate(job["source"])
    )
    body = {"lease": job["lease"], "receipt": result.model_dump(exclude_none=True)}
    for attempt in range(3):
        try:
            response = client.post(
                f"/v1/glitnir/worker/{job['id']}/complete", json=body
            )
            if response.status_code in TRANSIENT and attempt < 2:
                time.sleep(attempt + 1)
                continue
            if response.status_code in (404, 409):
                try:
                    error = response.json()
                except ValueError:
                    error = None
                if (
                    response.status_code == 404 and error == {"detail": "Unknown lease"}
                ) or (
                    response.status_code == 409
                    and error == {"detail": "Lease is no longer active"}
                ):
                    print(
                        "Glitnir assignment expired. Discarding late result.",
                        file=sys.stderr,
                    )
                    return False
            response.raise_for_status()
            return True
        except httpx.TransportError:
            if attempt == 2:
                raise
            time.sleep(attempt + 1)
    return False


def _benchmark(runs: int) -> int:
    """Measure complete local headless checks with a fixed, public theorem."""
    source = "theorem addingZero (n : Nat) : n + 0 = n := by rfl\n"
    check = {"mode": "file"}
    binding = digest(json.dumps(check, separators=(",", ":")))
    elapsed = []
    environment = None
    for _ in range(runs):
        start = time.perf_counter_ns()
        receipt = evaluate_headless(source, check, binding)
        elapsed.append(round((time.perf_counter_ns() - start) / 1_000_000, 2))
        if receipt.verdict != "checked" or not receipt.environment_sha256:
            print(
                "Benchmark failed. Check your Glitnir and Lean installation.",
                file=sys.stderr,
            )
            return 1
        if environment and receipt.environment_sha256 != environment:
            print("Verification environment changed between runs.", file=sys.stderr)
            return 1
        environment = receipt.environment_sha256
    print(
        json.dumps(
            {
                "toolchain": TOOLCHAIN,
                "environment_sha256": environment,
                "source_sha256": digest(source),
                "elapsed_ms": elapsed,
            }
        )
    )
    return 0


def client_main(
    *,
    background_key: str | None = None,
    ready: Callable[[], None] | None = None,
    stopping: Callable[[], bool] | None = None,
) -> int:
    """Launch the standalone client without server administration commands."""
    parser = argparse.ArgumentParser(prog="gimle-worker")
    commands = parser.add_subparsers(dest="command", required=True)
    benchmark = commands.add_parser(
        "benchmark", help="Time repeated local checks without connecting to Gimle"
    )
    benchmark.add_argument("--runs", type=int, choices=range(2, 6), default=3)
    run = commands.add_parser("run")
    run.add_argument("--once", action="store_true")
    run.add_argument(
        "--project",
        action="append",
        default=[],
        metavar="NAME=ROOT",
        help="Offer checks in a trusted, prepared Lake checkout",
    )
    run.add_argument(
        "--prompt-key", action="store_true", help="Read a worker key without echoing it"
    )
    args = parser.parse_args()
    if args.command == "benchmark":
        return _benchmark(args.runs)
    try:
        projects = project_roots(args.project)
    except (OSError, ValueError) as error:
        parser.error(str(error))
    if not _supports_headless():
        parser.error("Install a Glitnir wheel with glitnir.headless/v1 support")
    from .cli import api_origin

    try:
        origin = api_origin()
    except ValueError as error:
        parser.error(str(error))
    key = background_key or os.getenv("GIMLE_WORKER_KEY")
    if args.prompt_key:
        try:
            with warnings.catch_warnings():
                warnings.simplefilter("error", getpass.GetPassWarning)
                key = getpass.getpass("Gimle worker key: ").strip()
        except (getpass.GetPassWarning, EOFError):
            parser.error("Open a terminal to enter the worker key securely")
    elif not key:
        from .services import saved_worker

        key = saved_worker(origin, "glitnir")
    if not key:
        parser.error("Run gimle login, use --prompt-key or set GIMLE_WORKER_KEY")

    try:
        with httpx.Client(
            base_url=origin,
            headers=worker_headers(key),
            timeout=15,
        ) as client:
            print(
                "Waiting for Glitnir checks. In Setup, select Refresh connections to see this worker.",
                file=sys.stderr,
            )
            if ready:
                ready()

            def attempt(lease: str) -> bool:
                """Poll once with the configured local tools."""
                return run_once(client, projects, lease=lease)

            return poll("Glitnir", attempt, once=args.once, stopping=stopping)
    except KeyboardInterrupt:
        return 130
    except (httpx.HTTPError, ValueError) as error:
        print(f"Worker transport failed ({type(error).__name__}).", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(client_main())
