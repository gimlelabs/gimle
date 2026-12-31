"""Command-line client for the Gimle API."""

import argparse
import json
import os
import shutil
import subprocess
import sys
from importlib import metadata
from pathlib import Path
from urllib.parse import urlsplit
from uuid import UUID, uuid4

import httpx

from . import investigation_cli, services
from .library import export_library, watch_library
from .protocol import TOOLCHAIN, manifest_digest, prepared_project


def whoami(client: httpx.Client, key: str) -> dict[str, str]:
    """Fetch the account associated with a Gimle key."""
    response = client.get("/v1/me", headers={"Authorization": "Bearer " + key})
    response.raise_for_status()
    result = response.json()
    if not isinstance(result, dict) or not all(
        isinstance(result.get(field), str) for field in ("id", "login")
    ):
        raise ValueError("Invalid identity response")
    return result


def api_origin() -> str:
    """Validate the origin before sending credentials."""
    origin = os.getenv("GIMLE_API_URL")
    if not origin:
        raise ValueError("Set GIMLE_API_URL explicitly before connecting to Gimle.")
    try:
        url = urlsplit(origin)
        _ = url.port
    except ValueError:
        raise ValueError("Invalid GIMLE_API_URL") from None
    if (
        not url.hostname
        or url.username
        or url.password
        or url.path not in ("", "/")
        or url.query
        or url.fragment
        or not (
            url.scheme == "https"
            or url.scheme == "http"
            and url.hostname in {"127.0.0.1", "localhost", "::1"}
        )
    ):
        raise ValueError(
            "GIMLE_API_URL must be an HTTPS origin or loopback HTTP origin."
        )
    return origin


def doctor() -> int:
    """Inspect local prerequisites without invoking agents or making requests."""
    try:
        origin = api_origin() if os.getenv("GIMLE_API_URL") else "unset"
    except ValueError:
        print("Invalid GIMLE_API_URL. Use HTTPS or loopback HTTP.", file=sys.stderr)
        return 2
    print(f"API address: {origin}")
    if not os.getenv("GIMLE_API_URL"):
        print("For hosted Gimle, set GIMLE_API_URL=https://api.gimlelabs.com")
    print(
        "Environment API key: "
        + (
            "configured"
            if os.getenv("GIMLE_API_KEY")
            else "unset (OS store not checked)"
        )
    )
    for package in ("gimle-worker", "glitnir"):
        try:
            version = metadata.version(package)
        except metadata.PackageNotFoundError:
            version = "not installed in this environment"
        print(f"{package.capitalize()}: {version}")
    print(f"Required Lean toolchain: {TOOLCHAIN}")
    for label, program in (
        ("Lean", "lean"),
        ("Lake", "lake"),
        ("Codex", "codex"),
        ("Claude Code", "claude"),
    ):
        print(f"{label}: " + ("found" if shutil.which(program) else "not on PATH"))
    print("Local inventory only. Run gimle whoami to test API access.")
    return 0


def open_notebook(output: Path) -> None:
    """Open only the exported Lean file, without passing Gimle credentials."""
    code = shutil.which("code")
    if code:
        try:
            subprocess.run(
                [code, "--new-window", str(output.resolve() / "GimleResult.lean")],
                check=True,
                env={k: v for k, v in os.environ.items() if not k.startswith("GIMLE_")},
            )
            return
        except (OSError, subprocess.CalledProcessError) as error:
            raise ValueError(
                f"Notebook exported to {output}, but VS Code could not open it."
            ) from error
    raise ValueError(
        f"Notebook exported to {output}. Install the VS Code 'code' command to open it automatically."
    )


def main() -> int:
    """Inspect identity, submit a proof, or retrieve its job as JSON."""
    parser = argparse.ArgumentParser(prog="gimle")
    commands = parser.add_subparsers(dest="command", required=True)
    services.add_commands(commands)
    investigation_cli.add_commands(commands)
    commands.add_parser("whoami")
    commands.add_parser(
        "doctor", help="List local prerequisites without contacting Gimle"
    )
    checks = commands.add_parser("glitnir").add_subparsers(
        dest="operation", required=True
    )
    for operation in ("check", "file", "candidate"):
        submit = checks.add_parser(operation)
        submit.add_argument("file", type=Path)
        submit.add_argument("--request-id", type=UUID)
        if operation != "check":
            submit.add_argument(
                "--project", metavar="NAME", help="Name configured on a worker"
            )
            submit.add_argument(
                "--project-root",
                type=Path,
                help="Local checkout used to bind the file and manifest",
            )
        if operation == "candidate":
            submit.add_argument("block", type=Path)
            submit.add_argument("--after-line", type=int, required=True)
            submit.add_argument("--theorem", required=True)
    checks.add_parser("get").add_argument("job", type=UUID)
    odin = commands.add_parser("odin").add_subparsers(dest="operation", required=True)
    planner = odin.add_parser("plan", help="Plan a study with local Codex")
    planner.add_argument("study", type=UUID)
    planner.add_argument(
        "--follow-rounds",
        type=int,
        choices=range(1, 21),
        metavar="N",
        help="With --codex --submit, follow up to N automatic rounds (1–20) including this round. Share previous scheduled propositions and statuses. Requires a study proof budget.",
    )
    planner.add_argument(
        "--share-comparison",
        action="store_true",
        help="Also send the previous shared comparison to Codex when following rounds. It can quote private notes.",
    )
    source = planner.add_mutually_exclusive_group(required=True)
    source.add_argument(
        "--submit-file",
        type=Path,
        help="Submit an exact saved preview without invoking Codex",
    )
    source.add_argument(
        "--codex",
        action="store_true",
        help="Allow Codex to read the problem, objective and verified propositions",
    )
    planner.add_argument(
        "--retry-failed",
        action="store_true",
        help="Allow one recovery attempt per new goal (up to four new goals, eight attempts total). Repeat this flag when submitting a saved recovery plan.",
    )
    planner.add_argument(
        "--proof-order",
        choices=("codex-first", "claude-first", "adaptive"),
        help="Allow one retry with the other agent. Adaptive starts with the previous round’s most successful paired prover (ties favor Codex). Claude Code receives the goal, prerequisite statements, optional failure category, file path and saved file through the insertion line. Repeat this option on submission.",
    )
    planner.add_argument(
        "--max-attempts",
        type=int,
        choices=range(1, 9),
        default=8,
        help="Limit total proof attempts for this graph, reserving retries up front. Reused proofs are free.",
    )
    planner.add_argument("--max-nodes", type=int, choices=range(1, 9), default=4)
    planner.add_argument(
        "--submit", action="store_true", help="Queue this generated plan immediately"
    )
    lemma = odin.add_parser(
        "submit", help="Submit a lemma from a prepared Lake checkout"
    )
    research = odin.add_parser(
        "research", help="Investigate a problem in a prepared Lake checkout"
    )
    for command in (lemma, research):
        command.add_argument("file", type=Path)
        command.add_argument("--project", required=True, metavar="NAME")
        command.add_argument("--project-root", required=True, type=Path)
        command.add_argument("--after-line", required=True, type=int)
        command.add_argument("--request-id", type=UUID)
    projects = odin.add_parser(
        "projects", help="List research projects or create a notebook"
    )
    projects.add_argument("--create", metavar="NAME")
    note = odin.add_parser(
        "note", help="Add a project observation shared with future studies"
    )
    note.add_argument("project_id", type=UUID)
    note.add_argument("text")
    note.add_argument(
        "--kind",
        default="note",
        choices=[
            "note",
            "conjecture",
            "counterexample",
            "dead_end",
            "question",
            "reference",
        ],
    )
    memory = odin.add_parser("memory", help="Search research project notebooks")
    memory.add_argument("query", nargs="?", default="")
    memory.add_argument("--research-project", type=UUID)
    memory.add_argument("--offset", type=int, default=0)
    research.add_argument(
        "--research-project",
        type=UUID,
        help="Share recent project notes, matching comparison and checked lemmas with this study",
    )
    research.add_argument("--problem", required=True)
    research.add_argument(
        "--reuse-from",
        type=UUID,
        help="Use shared comparison notes and checked lemmas from a finished round in the same Lean context with --decompose.",
    )
    research.add_argument(
        "--objective", help="Exact single-line Lean goal for stopping early"
    )
    research.add_argument(
        "--strategy",
        action="append",
        help="Repeat once per team in A–D order, up to 400 characters each",
    )
    research.add_argument(
        "--adaptive",
        action="store_true",
        help="Review checked proof excerpts, redirect stalled teams and combine verified team lemmas in later rounds",
    )
    research.add_argument(
        "--role",
        choices=("prover", "observer", "synthesis"),
        action="append",
        help="Repeat per adaptive team in order. At least two provers, at most one synthesis team.",
    )
    research.add_argument(
        "--subgoal",
        action="append",
        metavar="TEAM=PROP",
        help="Assign one Lean proposition per adaptive prover only. Use --rounds 2 for automatic synthesis or continue manually, e.g. --subgoal 'A=1 = 1'",
    )
    research.add_argument(
        "--decompose",
        action="store_true",
        help="Let Codex assign one subgoal per prover and revise unfinished goals. Use --rounds 2 or more for synthesis. Start the runner with --codex --research --auto-plan.",
    )
    research.add_argument("--teams", type=int, default=2, choices=range(2, 5))
    research.add_argument("--exchanges", type=int, default=0, choices=range(5))
    research.add_argument("--lemmas", type=int, default=1, choices=[1, 2])
    research.add_argument(
        "--retry-turns",
        action="store_true",
        help="Retry each interrupted research turn and comparison once with the same agent. May add up to 29 sessions per round.",
    )
    research.add_argument(
        "--max-parallel",
        type=int,
        choices=range(1, 9),
        help="Maximum concurrent Odin jobs per round. Glitnir runs separately.",
    )
    research.add_argument(
        "--round-minutes",
        type=int,
        choices=range(1, 121),
        metavar="1–120",
        help="Stop research if a round exceeds this many minutes, including waiting and verification.",
    )
    research.add_argument(
        "--proof-budget",
        type=int,
        choices=range(1, 321),
        metavar="1–320",
        help="Cap queued proofs including retries across all rounds. Notebook turns continue.",
    )
    research.add_argument(
        "--auto-plan",
        action="store_true",
        help="Ask a planning-enabled Codex runner to plan each automatic round. Requires --objective and --proof-budget.",
    )
    research.add_argument(
        "--share-comparison",
        action="store_true",
        help="Include the previous shared comparison in planning. May quote private notes.",
    )
    research.add_argument(
        "--studies",
        type=int,
        choices=range(1, 6),
        default=1,
        help="Maximum studies sharing the proof budget. Requires --decompose and 2 or more rounds per study, up to 20 rounds total.",
    )
    research.add_argument("--rounds", type=int, default=1, choices=range(1, 21))
    research.add_argument(
        "--mixed",
        action="store_true",
        help="Share the problem, notes and file prefix with Claude Code as well as Codex",
    )
    lemma.add_argument("--theorem", required=True)
    lemma.add_argument("--proposition", required=True)
    lemma.add_argument(
        "--agent",
        action="append",
        metavar="NAME",
        help="Select an agent by name. Repeat to select more than one.",
    )
    lemma.add_argument(
        "--attempt-timeout-seconds",
        type=int,
        help="Override the timeout for each selected agent.",
    )
    odin.add_parser("get").add_argument("job", type=UUID)
    report = odin.add_parser(
        "report", help="Save an offline interactive proof graph for one research round"
    )
    report.add_argument("study", type=UUID)
    report.add_argument(
        "--output", type=Path, required=True, help="New HTML file for the report"
    )
    export = odin.add_parser(
        "export", help="Export a verified study objective as a new Lake project"
    )
    export.add_argument("study", type=UUID)
    export.add_argument(
        "--notebook",
        action="store_true",
        help="Format GimleResult.lean as a Glitnir notebook",
    )
    export.add_argument(
        "--open-vscode",
        action="store_true",
        help="Export a notebook and open GimleResult.lean in VS Code",
    )
    export.add_argument(
        "--include-discussion",
        dest="discussion",
        action="store_true",
        help="Include the original problem and this round's shared comparison in the notebook. Review before sharing.",
    )
    export.add_argument(
        "--output", type=Path, required=True, help="New directory for the project"
    )
    export.add_argument(
        "--project-root",
        type=Path,
        default=Path("."),
        help="Original matching Lake checkout (default: current directory)",
    )
    export.add_argument(
        "--include",
        action="append",
        help="Include a reviewed local Lean source path relative to the project. Repeat for each file.",
    )
    export.add_argument(
        "--vendor",
        action="append",
        help="Copy Lean sources and configuration from a local dependency directory. Repeat for each dependency.",
    )
    library = odin.add_parser(
        "library", help="Export checked Glitnir candidate IDs as Lean modules"
    )
    library.add_argument(
        "checks",
        nargs="+",
        type=UUID,
        help="1–64 distinct Glitnir candidate IDs from attempts[].check_id",
    )
    library.add_argument(
        "--project-root",
        required=True,
        type=Path,
        help="Matching prepared Lake checkout",
    )
    replay = library.add_mutually_exclusive_group()
    replay.add_argument(
        "--watch",
        action="store_true",
        help="Continuously rebuild and verify reviewed dependents on edits. Only use in trusted Lake checkouts.",
    )
    replay.add_argument(
        "--recheck-dependents",
        action="store_true",
        help="Discover and recheck all local Lean files importing this library directly or indirectly. Use trusted projects only.",
    )
    replay.add_argument(
        "--recheck",
        metavar="FILE",
        help="Run Lake and Glitnir on the reviewed library and a project-relative consumer. Use trusted Lean code only.",
    )
    args = parser.parse_args()
    if args.command == "doctor":
        return doctor()
    if args.command in ("login", "logout", "start", "status", "stop"):
        try:
            return services.manage(args, api_origin())
        except httpx.HTTPError:
            print("API login failed. Check the API address and key.", file=sys.stderr)
            return 1
        except (ValueError, OSError) as error:
            print(error, file=sys.stderr)
            return 1
    project = None
    if args.command == "glitnir" and args.operation in {"file", "candidate"}:
        if bool(args.project) != bool(args.project_root):
            parser.error("Use --project and --project-root together")
        if args.project:
            try:
                root = args.project_root.resolve(strict=True)
                project = {
                    "name": args.project,
                    "path": args.file.resolve(strict=True).relative_to(root).as_posix(),
                    "manifest_sha256": manifest_digest(root),
                }
            except (OSError, ValueError) as error:
                parser.error(str(error))
    if args.command == "odin" and args.operation in ("submit", "research"):
        try:
            root = args.project_root.resolve(strict=True)
            path = args.file.resolve(strict=True)
            context = {
                "project": {
                    "name": args.project,
                    "path": path.relative_to(root).as_posix(),
                    "manifest_sha256": prepared_project(root),
                },
                "source": path.read_text(encoding="utf-8"),
                "insert_after_line": args.after_line,
            }
        except (OSError, ValueError) as error:
            parser.error(str(error))
    try:
        origin = api_origin()
        key = os.getenv("GIMLE_API_KEY") or services.credential(origin)
        if not key:
            raise ValueError(
                "Run gimle login or set GIMLE_API_KEY to a key from your Gimle account."
            )
    except ValueError as error:
        print(error, file=sys.stderr)
        return 2
    try:
        with httpx.Client(base_url=origin, timeout=10) as client:
            if args.command == "whoami":
                result = whoami(client, key)
            elif args.command == "investigation":
                try:
                    result = investigation_cli.run(client, key, args)
                except (TypeError, ValueError) as error:
                    print(error, file=sys.stderr)
                    return 2
            elif args.command == "odin":
                headers = {"Authorization": "Bearer " + key}
                if args.operation in {"projects", "note", "memory"}:
                    url = "/v1/odin/projects"
                    if args.operation == "memory":
                        params = {"q": args.query, "offset": args.offset}
                        if args.research_project:
                            params["project"] = str(args.research_project)
                        response = client.post(
                            url + "/memory", headers=headers, json=params
                        )
                    elif args.operation == "note":
                        response = client.post(
                            f"{url}/{args.project_id}/notes",
                            headers=headers,
                            json={"kind": args.kind, "text": args.text},
                        )
                    elif args.create is not None:
                        response = client.post(
                            url, headers=headers, json={"name": args.create}
                        )
                    else:
                        response = client.get(url, headers=headers)
                    response.raise_for_status()
                    print(json.dumps(response.json()))
                    return 0
                if args.operation == "plan":
                    from .planning import follow_rounds, plan

                    if args.share_comparison and not args.follow_rounds:
                        parser.error("--share-comparison requires --follow-rounds")
                    if args.follow_rounds and not (args.codex and args.submit):
                        parser.error("--follow-rounds requires --codex --submit")
                    try:
                        if args.follow_rounds:
                            result = follow_rounds(
                                client,
                                headers,
                                args.study,
                                args.follow_rounds,
                                args.max_nodes,
                                args.retry_failed,
                                args.proof_order,
                                args.max_attempts,
                                args.share_comparison,
                            )
                        else:
                            result = plan(
                                client,
                                headers,
                                args.study,
                                args.max_nodes,
                                args.submit,
                                args.submit_file,
                                args.retry_failed,
                                args.proof_order,
                                args.max_attempts,
                            )
                    except ValueError as error:
                        print(error, file=sys.stderr)
                        return 1
                    print(json.dumps(result))
                    return 0
                if args.operation == "report":
                    from .report import render_report

                    if args.output.suffix.lower() != ".html":
                        print("Choose a new .html file.", file=sys.stderr)
                        return 1
                    response = client.get(
                        f"/v1/odin/research/{args.study}", headers=headers
                    )
                    response.raise_for_status()
                    try:
                        data = response.json()
                        if data["id"] != str(args.study):
                            raise ValueError("Unexpected study")
                        html = render_report(data)
                    except (KeyError, AttributeError, TypeError, ValueError):
                        print(
                            "Invalid research graph. Check the study and API version.",
                            file=sys.stderr,
                        )
                        return 1
                    with open(
                        args.output,
                        "x",
                        encoding="utf-8",
                        opener=lambda path, flags: os.open(path, flags, 0o600),
                    ) as output:
                        output.write(html)
                    print(
                        json.dumps(
                            {
                                "file": str(args.output),
                                "study": str(args.study),
                                "round": data["round"],
                            }
                        )
                    )
                    return 0
                if args.operation == "export":
                    from .publication import export_project

                    try:
                        result = export_project(
                            client,
                            key,
                            args.study,
                            args.project_root,
                            args.output,
                            vendor=args.vendor,
                            include=args.include,
                            notebook=args.notebook or args.open_vscode,
                            discussion=args.discussion,
                        )
                        if args.open_vscode:
                            open_notebook(args.output)
                    except ValueError as error:
                        print(error, file=sys.stderr)
                        return 1
                    print(json.dumps(result))
                    return 0
                if args.operation == "library":
                    try:
                        if args.watch:
                            try:
                                for event in watch_library(
                                    client, key, args.project_root, args.checks
                                ):
                                    print(json.dumps(event), flush=True)
                            except KeyboardInterrupt:
                                return 0
                            return 0
                        result = export_library(
                            client,
                            key,
                            args.project_root,
                            args.checks,
                            recheck=args.recheck,
                            recheck_dependents=args.recheck_dependents,
                        )
                    except ValueError as error:
                        print(error, file=sys.stderr)
                        return 1
                    print(json.dumps(result))
                    return 0
                if args.operation == "get":
                    response = client.get(f"/v1/odin/runs/{args.job}", headers=headers)
                elif args.operation == "research":
                    request_id = args.request_id or uuid4()
                    print(f"Request ID: {request_id}", file=sys.stderr)
                    limits = {
                        name: value
                        for name, value in (
                            ("proof_budget", args.proof_budget),
                            ("max_parallel", args.max_parallel),
                            ("round_minutes", args.round_minutes),
                        )
                        if value is not None
                    }
                    route = "/v1/odin/research"
                    if args.share_comparison and not args.auto_plan:
                        parser.error("--share-comparison requires --auto-plan")
                    if args.auto_plan:
                        if not args.proof_budget or not args.objective:
                            parser.error(
                                "--auto-plan requires --objective and --proof-budget"
                            )
                        limits.update(
                            auto_plan=True, share_comparison=args.share_comparison
                        )
                        route += "/planned"
                    elif args.proof_budget is not None:
                        route += "/budgeted"
                    elif limits:
                        route += "/bounded"
                    if args.strategy:
                        if len(args.strategy) != args.teams:
                            parser.error("Provide --strategy once per team")
                        route = "/v1/odin/research/strategies"
                    if args.adaptive and not args.decompose:
                        if (
                            not args.strategy
                            or not args.objective
                            or not args.proof_budget
                            or args.auto_plan
                        ):
                            parser.error(
                                "--adaptive requires --strategy per team, --objective and --proof-budget, without --auto-plan"
                            )
                        route = "/v1/odin/research/adaptive"
                        limits["adaptive"] = True
                    if args.role:
                        if (
                            not (args.adaptive or args.decompose)
                            or len(args.role) != args.teams
                            or args.role.count("prover") < 2
                            or args.role.count("synthesis") > 1
                        ):
                            parser.error(
                                "Use --adaptive or --decompose and one --role per team with at least two provers and at most one synthesis team"
                            )
                        route = "/v1/odin/research/roles"
                        limits["roles"] = args.role
                    if args.decompose:
                        count = args.role.count("prover") if args.role else args.teams
                        if (
                            args.subgoal
                            or args.auto_plan
                            or not args.objective
                            or (args.proof_budget or 0) <= count
                            or args.lemmas != 1
                        ):
                            parser.error(
                                "Use --decompose with --objective, one proposal per team and an extra attempt for synthesis. Omit --subgoal and --auto-plan."
                            )
                        limits["decompose"] = True
                        route = "/v1/odin/research/decompose"
                    if args.reuse_from:
                        if not args.decompose:
                            parser.error("Use --reuse-from with --decompose")
                        limits["reuse_from"] = str(args.reuse_from)
                        route = "/v1/odin/research/reuse"
                    if args.studies > 1:
                        if (
                            not args.decompose
                            or args.rounds < 2
                            or args.rounds * args.studies > 20
                        ):
                            parser.error(
                                "Campaigns need --decompose and at least two rounds per study, up to 20 total"
                            )
                        limits["studies"] = args.studies
                        route = "/v1/odin/research/campaign"
                    if args.subgoal:
                        provers = {
                            letter
                            for letter, role in zip(
                                "ABCD",
                                args.role or ["prover"] * args.teams,
                                strict=False,
                            )
                            if role == "prover"
                        }
                        goals = {}
                        for assignment in args.subgoal:
                            team, _, prop = assignment.partition("=")
                            prop = prop.strip()
                            if (
                                team not in provers
                                or team in goals
                                or not prop
                                or len(prop) > 1500
                                or any(c in prop for c in "\r\n")
                                or prop in goals.values()
                                or prop == (args.objective or "").strip()
                            ):
                                parser.error(
                                    "Use --subgoal TEAM=PROP with distinct single-line subgoals for each prover"
                                )
                            goals[team] = prop
                        if (
                            not args.adaptive
                            or set(goals) != provers
                            or args.lemmas != 1
                            or args.proof_budget <= len(goals)
                        ):
                            parser.error(
                                "Assign every adaptive prover a subgoal, use --lemmas 1 and allow one extra proof attempt for synthesis"
                            )
                        route = "/v1/odin/research/subgoals"
                        limits["subgoals"] = goals
                    if args.research_project:
                        limits["research_project"] = str(args.research_project)
                        route = "/v1/odin/research/project"
                    response = client.post(
                        route,
                        headers=headers,
                        json={
                            "request_id": str(request_id),
                            **limits,
                            "problem": args.problem,
                            "objective": args.objective,
                            "context": context,
                            "teams": args.teams,
                            **({"strategies": args.strategy} if args.strategy else {}),
                            "exchanges": args.exchanges,
                            "lemmas": args.lemmas,
                            "retry_turns": args.retry_turns,
                            "rounds": args.rounds,
                            "mixed": args.mixed,
                        },
                    )
                else:
                    request_id = args.request_id or uuid4()
                    print(f"Request ID: {request_id}", file=sys.stderr)
                    response = client.post(
                        "/v1/odin/runs",
                        headers=headers,
                        json={
                            "request_id": str(request_id),
                            "theorem": args.theorem,
                            "proposition": args.proposition,
                            "context": context,
                            **(
                                {"agents": args.agent} if args.agent is not None else {}
                            ),
                            **(
                                {
                                    "attempt_timeout_seconds": args.attempt_timeout_seconds
                                }
                                if args.attempt_timeout_seconds is not None
                                else {}
                            ),
                        },
                    )
                result = response.raise_for_status().json()
                if (
                    args.operation == "research"
                    and args.retry_turns
                    and result.get("retry_turns") is not True
                ):
                    print(
                        "Warning: study submitted, but the server did not confirm turn recovery. Check the study in Odin before submitting again.",
                        file=sys.stderr,
                    )
            else:
                headers = {"Authorization": "Bearer " + key}
                if args.operation != "get":
                    source = args.file.read_text(encoding="utf-8")
                    request_id = args.request_id or uuid4()
                    print(f"Request ID: {request_id}", file=sys.stderr)
                    data = {"request_id": str(request_id), "source": source}
                    if args.operation != "check":
                        data["mode"] = args.operation
                    if project:
                        data["project"] = project
                    if args.operation == "candidate":
                        data["candidate"] = {
                            "block": args.block.read_text(encoding="utf-8"),
                            "insert_after_line": args.after_line,
                            "theorem": args.theorem,
                        }
                    response = client.post(
                        "/v1/glitnir/checks",
                        headers=headers,
                        json=data,
                    )
                else:
                    response = client.get(
                        f"/v1/glitnir/checks/{args.job}", headers=headers
                    )
                response.raise_for_status()
                result = response.json()
            print(json.dumps(result))
    except httpx.HTTPStatusError as error:
        if error.response.status_code in {404, 405} and error.request.url.path in {
            "/v1/odin/research/strategies",
            "/v1/odin/research/adaptive",
            "/v1/odin/research/roles",
            "/v1/odin/research/subgoals",
            "/v1/odin/research/decompose",
            "/v1/odin/research/reuse",
            "/v1/odin/research/campaign",
        }:
            print(
                "Team strategies require a newer Gimle API. No study was submitted.",
                file=sys.stderr,
            )
            return 1
        if error.response.status_code in {404, 405} and error.request.url.path in {
            "/v1/odin/research/bounded",
            "/v1/odin/research/planned",
            "/v1/odin/research/budgeted",
        }:
            print(
                "Research limits require a newer Gimle API. No unlimited study was submitted.",
                file=sys.stderr,
            )
            return 1
        print(f"Gimle returned HTTP {error.response.status_code}.", file=sys.stderr)
        if args.command == "odin" and error.response.status_code in {409, 422}:
            detail = error.response.json().get("detail")
            messages = (
                [row["msg"] for row in detail] if isinstance(detail, list) else [detail]
            )
            for message in messages:
                if isinstance(message, str):
                    print(message, file=sys.stderr)
        return 1
    except (ValueError, httpx.InvalidURL):
        print("Invalid API address or identity response.", file=sys.stderr)
        return 1
    except OSError as error:
        print(error, file=sys.stderr)
        return 1
    except httpx.RequestError:
        print("Unable to reach the Gimle API.", file=sys.stderr)
        return 1
    return 0
