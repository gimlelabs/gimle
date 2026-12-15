"""Plan closed proof obligations from a study and its verified history."""

import json
import sys
import time
from graphlib import CycleError, TopologicalSorter
from pathlib import Path
from uuid import UUID

import httpx
from pydantic import BaseModel, ConfigDict, Field

from . import odin_runner


class Goal(BaseModel):
    """The subset of a graph node that a model may propose."""

    model_config = ConfigDict(extra="forbid")
    theorem: str = Field(pattern=r"^[a-zA-Z][a-zA-Z0-9_]{0,79}$")
    proposition: str = Field(
        min_length=1, max_length=1500, pattern=r"^[^\r\n\x00]*[^\s\x00][^\r\n\x00]*$"
    )
    depends_on: list[str] = Field(default_factory=list, max_length=7)


class Proposal(BaseModel):
    """A bounded list, with no fields for agent-controlled run identifiers."""

    model_config = ConfigDict(extra="forbid")
    nodes: list[Goal] = Field(min_length=1, max_length=8)


def validate_graph(
    data: dict,
    objective: str,
    limit: int,
    offers: dict[str, str],
    retry_failed: bool = False,
    proof_order: str | None = None,
) -> dict:
    """Require one sink matching the objective and bind exact verified leaves."""
    nodes = Proposal.model_validate(data).nodes
    edges = {n.theorem: n.depends_on for n in nodes}
    deps = {name for names in edges.values() for name in names}
    sinks = set(edges) - deps
    if (
        len(edges) != len(nodes)
        or len(nodes) > limit
        or not deps <= edges.keys()
        or len(sinks) != 1
        or len({n.proposition for n in nodes}) != len(nodes)
        or any(
            len(set(n.depends_on)) != len(n.depends_on)
            or (n.theorem in sinks and n.proposition != objective)
            for n in nodes
        )
    ):
        raise ValueError("Invalid proof plan")
    try:
        TopologicalSorter(edges).prepare()
    except CycleError as error:
        raise ValueError("Circular proof plan") from error
    result = []
    for node in nodes:
        goal = node.model_dump()
        if node.proposition in offers:
            if node.depends_on:
                raise ValueError("A verified goal must be a leaf")
            goal["reuse_run"] = str(UUID(offers[node.proposition]))
        elif proof_order:
            goal.update(max_attempts=2, proof_order=proof_order)
        elif retry_failed:
            goal["max_attempts"] = 2
        result.append(goal)
    if sum(g.get("max_attempts", 1) for g in result if "reuse_run" not in g) > 8:
        raise ValueError("Too many proof attempts")
    return {"nodes": result}


def _adaptive_order(history: list[dict]) -> str:
    """Count verified paired goals, crediting a successful retry to the second agent."""
    wins = {"codex-first": 0, "claude-first": 0}
    for node in history:
        order = node.get("proof_order")
        if (
            node.get("status") != "verified"
            or node.get("reuse_run")
            or order not in wins
        ):
            continue
        if node.get("previous_run"):
            order = "claude-first" if order == "codex-first" else "codex-first"
        wins[order] += 1
    return (
        "claude-first" if wins["claude-first"] > wins["codex-first"] else "codex-first"
    )


def _check_budget(nodes: list[dict], maximum: int) -> None:
    """Reserve retries up front and exclude already verified dependencies."""
    needed = sum(n.get("max_attempts", 1) for n in nodes if not n.get("reuse_run"))
    if needed > maximum:
        raise ValueError(
            f"Plan requires {needed} proof attempts, exceeding the budget of {maximum}."
        )


def _generate(
    problem: str,
    objective: str,
    offers: dict[str, str],
    limit: int,
    max_attempts: int,
    retry_failed: bool,
    proof_order: str | None,
    feedback: dict | None,
    metrics: dict | None = None,
) -> dict:
    """Build the same checked graph for a local preview or a leased planner."""
    if objective in offers:
        data = {"nodes": [{"theorem": "objective", "proposition": objective}]}
    else:
        if not max_attempts:
            raise ValueError("Study proof budget exhausted. No planning call was made.")
        slots = max_attempts // (2 if retry_failed or proof_order else 1)
        if not slots:
            raise ValueError(
                "The proof budget must cover two attempts for a new goal with recovery."
            )
        task = {
            "problem": problem,
            "objective": objective,
            "verified": list(offers),
            "max_nodes": limit,
            "max_new_goals": min(slots, limit),
        }
        if feedback:
            task["previous_round"] = feedback
        response = odin_runner.suggest(
            odin_runner.codex_command(planning=True),
            {
                "planning": task,
                **({"report_usage": True} if metrics is not None else {}),
            },
            codex=True,
        )
        if metrics is not None and "usage" in response:
            metrics["usage"] = response["usage"]
        try:
            data = json.loads(response["proof"])
        except (KeyError, ValueError, RecursionError) as error:
            raise ValueError("Codex did not return a proof plan.") from error
    try:
        graph = validate_graph(
            data, objective, limit, offers, retry_failed, proof_order
        )
    except ValueError as error:
        raise ValueError("Invalid proof plan. Nothing was submitted.") from error
    _check_budget(graph["nodes"], max_attempts)
    return graph


def _decompose(snapshot: dict, metrics: dict) -> dict:
    """Let Codex assign one closed Lean proposition per prover."""
    response = odin_runner.suggest(
        odin_runner.codex_command(planning=True),
        {"planning": snapshot, "report_usage": True},
        codex=True,
    )
    if "usage" in response:
        metrics["usage"] = response["usage"]
    reply = json.loads(response["proof"])
    if "children" in reply:
        parts = reply["children"]
        focused = "focus_teams" in snapshot
        if teams := snapshot.get("focus_teams") or snapshot.get("split_teams"):
            count = 1 if focused else 2
            if (
                len(teams) != 2
                or set(reply) != {"children"}
                or snapshot["usage"]["remaining"] < 3 + count * 2
                or not isinstance(parts, dict)
                or len(parts) != count
                or not set(parts).issubset(teams)
                or any(
                    not isinstance(pair, list) or len(pair) != 2
                    for pair in parts.values()
                )
            ):
                raise ValueError("Invalid parallel decomposition")
            pairs = {
                team: [
                    Goal(theorem="part", proposition=g).proposition.strip()
                    for g in pair
                ]
                for team, pair in parts.items()
            }
            goals = {g for pair in pairs.values() for g in pair}
            used = {item["proposition"] for item in snapshot["outcomes"].values()}
            used.add(snapshot["plan"]["objective"].strip())
            if len(goals) != count * 2 or goals & used:
                raise ValueError("Expected distinct new goals")
            return {
                "notes": f"Split team {next(iter(parts))}’s assignment and retry the other directly."
                if focused
                else "Split both stalled assignments into independent pairs.",
                "children": pairs,
                **metrics,
            }
        refinement = snapshot.get("refinement", {})
        if (
            not snapshot.get("split_team")
            or not isinstance(refinement, dict)
            or snapshot["usage"]["remaining"] < max(4, refinement.get("attempts", 4))
            or set(reply) != {"children"}
            or not isinstance(parts, list)
            or len(parts) != 2
        ):
            raise ValueError("Unexpected refinement")
        children = [
            Goal(theorem="part", proposition=part).proposition.strip() for part in parts
        ]
        used = {item["proposition"] for item in snapshot["outcomes"].values()}
        used.add(snapshot["plan"]["objective"].strip())
        used.update(refinement.get("existing", []))
        if len(set(children)) != 2 or used.intersection(children):
            raise ValueError("Expected distinct new goals")
        return {
            "notes": "Split the stalled assignment into two lemmas.",
            "children": children,
            **metrics,
        }
    goals = reply["assignments"]
    if not isinstance(goals, dict) or set(goals) != set(snapshot["provers"]):
        raise ValueError("Missing or extra prover assignment")
    assignments = {
        team: Goal(theorem=team, proposition=prop).proposition.strip()
        for team, prop in goals.items()
    }
    if (
        len(set(assignments.values())) != len(assignments)
        or snapshot["plan"]["objective"].strip() in assignments.values()
        or not snapshot["locked"].items() <= assignments.items()
    ):
        raise ValueError("Invalid replacement assignment")
    return {"notes": "Team assignments ready.", "assignments": assignments, **metrics}


def planning_report(snapshot: dict) -> dict:
    """Turn a scoped assignment into a graph without using an owner API key."""
    metrics: dict = {}
    try:
        remaining = snapshot["usage"]["remaining"]
        if type(remaining) is not int or remaining <= 0:
            raise ValueError("Missing proof budget")
        if "provers" in snapshot:
            return _decompose(snapshot, metrics)
        offers = {item["proposition"]: item["run"] for item in snapshot["reusable"]}
        previous = snapshot.get("previous_round")
        feedback = None
        if previous:
            feedback = {"goals": _outcomes(previous["goals"])}
            if "comparison" in previous:
                feedback["comparison"] = previous["comparison"]
        graph = _generate(
            snapshot["problem"],
            snapshot["plan"]["objective"],
            offers,
            4,
            min(remaining, 4),
            False,
            None,
            feedback,
            metrics,
        )
    except (ValueError, KeyError, TypeError, OSError, RecursionError):
        return {
            "notes": "Codex could not prepare a valid plan.",
            "failed": True,
            **metrics,
        }
    return {"notes": "Proof plan submitted.", "graph": graph, **metrics}


def plan(
    client: httpx.Client,
    headers: dict[str, str],
    study: UUID,
    limit: int,
    submit: bool,
    reviewed: Path | None = None,
    retry_failed: bool = False,
    proof_order: str | None = None,
    max_attempts: int = 8,
    *,
    snapshot: dict | None = None,
    feedback: dict | None = None,
) -> dict:
    """Preview or dispatch one graph. Repeated calls return the bound graph."""
    if not 1 <= max_attempts <= 8:
        raise ValueError("Proof attempt budget must be between 1 and 8.")
    if proof_order is not None and proof_order not in (
        "codex-first",
        "claude-first",
        "adaptive",
    ):
        raise ValueError("Invalid proof agent order")
    path = f"/v1/odin/research/{study}"
    record = (
        snapshot
        if snapshot is not None
        else client.get(path, headers=headers).raise_for_status().json()
    )
    if record.get("planning_status") in ("Planning", "Waiting for planner"):
        raise ValueError(
            "A runner plan is pending. Use gimle-odin --codex --research --auto-plan."
        )
    if record.get("graph"):
        _check_budget(record["graph"], max_attempts)
        allowed = (
            ("codex-first", "claude-first")
            if proof_order == "adaptive"
            else (proof_order,)
        )
        if proof_order and any(
            node.get("proof_order") not in allowed
            for node in record["graph"]
            if not node.get("reuse_run")
        ):
            raise ValueError(
                "This round already has a plan with a different proof order."
            )
        return {"graph": record["graph"]}
    if record.get("cancelled") or record.get("timed_out"):
        raise ValueError("This research round is closed. No planning call was made.")
    remaining = record.get("usage", {}).get("remaining")
    if remaining is not None:
        max_attempts = min(max_attempts, remaining)
    objective = record["plan"].get("objective")
    if not objective or "reusable" not in record:
        raise ValueError(
            "Planning requires a formal objective and a compatible Gimle API."
        )
    if proof_order == "adaptive":
        history = []
        if record.get("previous"):
            prior = UUID(record["previous"])
            history = (
                client.get(f"/v1/odin/research/{prior}", headers=headers)
                .raise_for_status()
                .json()["graph"]
            )
        proof_order = _adaptive_order(history)
    offers = {entry["proposition"]: entry["run"] for entry in record["reusable"]}
    if reviewed:
        try:
            raw = json.loads(reviewed.read_text(encoding="utf-8"))
            data = {
                "nodes": [
                    {
                        k: v
                        for k, v in item.items()
                        if k not in {"reuse_run", "max_attempts", "proof_order"}
                    }
                    for item in raw["nodes"]
                ]
            }
            if (
                validate_graph(
                    data, objective, limit, offers, retry_failed, proof_order
                )
                != raw
            ):
                raise ValueError
        except (
            AttributeError,
            KeyError,
            TypeError,
            ValueError,
            RecursionError,
        ) as error:
            raise ValueError(
                "Invalid or outdated preview. Match the preview’s --retry-failed or --proof-order setting or generate a new plan."
            ) from error
        _check_budget(raw["nodes"], max_attempts)
        return (
            client.post(path + "/graph", headers=headers, json=raw)
            .raise_for_status()
            .json()
        )
    graph = _generate(
        record.get("problem", ""),
        objective,
        offers,
        limit,
        max_attempts,
        retry_failed,
        proof_order,
        feedback,
    )
    if not submit:
        return graph
    return (
        client.post(path + "/graph", headers=headers, json=graph)
        .raise_for_status()
        .json()
    )


_FAILURES = {
    "check_interrupted",
    "project_changed",
    "unavailable",
    "no_proof",
    "timed_out",
    "agent_error",
    "candidate_too_large",
    "type mismatch",
    "unknown identifier",
    "unknown constant",
    "unsolved goals",
    "failed to synthesize",
    "timeout",
    "unexpected token",
    "declaration uses 'sorry'",
    "proof rejected",
}


def _outcomes(nodes: list[dict]) -> list[dict]:
    """Forward only scheduled goals, dependency indices and known failure labels."""
    result = []
    for index, node in enumerate(nodes):
        goal = {"proposition": node["proposition"], "status": node["status"]}
        failure = node.get("failure")
        if (
            node["status"] == "no_verified_proof"
            and isinstance(failure, str)
            and failure in _FAILURES
        ):
            goal["failure"] = failure
        requires = node.get("requires")
        if (
            isinstance(requires, list)
            and 0 < len(requires) <= index
            and all(type(i) is int and 0 <= i < index for i in requires)
        ):
            goal["requires"] = requires
        result.append(goal)
    return result


def _round_feedback(record: dict, share: bool) -> dict:
    """Only share scheduled outcomes and explicitly authorized comparison text."""
    result = {"goals": _outcomes(record["graph"])}
    comparison = record["steps"][-1]
    if (
        share
        and comparison["phase"] == "compare"
        and not comparison.get("team")
        and comparison.get("failed") is False
    ):
        result["comparison"] = comparison["notes"]
    return result


def _stop_reason(record: dict) -> str | None:
    """Respect server decisions before spending a planning call or submitting."""
    for flag in ("solved", "cancelled", "timed_out", "paused"):
        if record.get(flag):
            return flag
    if (
        not record["plan"].get("proof_budget")
        or record.get("usage", {}).get("remaining") is None
    ):
        raise ValueError("Set a study-wide --proof-budget before following rounds.")
    if record["usage"]["remaining"] <= 0:
        return "budget exhausted"
    return None


def follow_rounds(
    client: httpx.Client,
    headers: dict[str, str],
    study: UUID,
    rounds: int,
    limit: int,
    retry_failed: bool,
    proof_order: str | None,
    max_attempts: int,
    share: bool = False,
) -> dict:
    """Plan at most once per linked round. Only the server starts new rounds."""
    if not 1 <= rounds <= 20:
        raise ValueError("Follow between 1 and 20 rounds.")
    submitted = []
    previous = None

    def finish(reason: str) -> dict:
        return {"study": str(study), "submitted": submitted, "stop": reason}

    def read() -> dict:
        data = client.get(path, headers=headers).raise_for_status().json()
        if data["id"] != str(study) or not data["plan"].get("objective"):
            raise ValueError("Select a round with a formal objective.")
        if previous and (
            data["previous"] != previous["id"]
            or data["round"] != previous["round"] + 1
            or data["remaining"] != previous["remaining"] - 1
            or data["problem"] != previous["problem"]
            or data["plan"]["objective"] != previous["plan"]["objective"]
        ):
            raise ValueError("The next round does not match the previous study.")
        return data

    for index in range(rounds):
        path = f"/v1/odin/research/{study}"
        record = read()
        if reason := _stop_reason(record):
            return finish(reason)
        comparison = record["steps"][-1]
        if (
            not record["graph"]
            and comparison.get("status") == "Waiting"
            and not record["next"]
        ):
            print(f"Planning round {study}", file=sys.stderr)
            feedback = _round_feedback(previous, share) if previous else None
            graph = plan(
                client,
                headers,
                study,
                limit,
                False,
                retry_failed=retry_failed,
                proof_order=proof_order,
                max_attempts=max_attempts,
                snapshot=record,
                feedback=feedback,
            )
            # Codex may take minutes. Recheck the owner's decisions before dispatch.
            latest = read()
            if reason := _stop_reason(latest):
                return finish(reason)
            if (
                latest["graph"]
                or latest["steps"][-1].get("status") != "Waiting"
                or latest["next"]
            ):
                return finish("round changed")
            _check_budget(graph["nodes"], latest["usage"]["remaining"])
            client.post(path + "/graph", headers=headers, json=graph).raise_for_status()
            submitted.append(str(study))
            print(f"Submitted graph for {study}", file=sys.stderr)
            record = latest
        if index + 1 == rounds:
            return finish("round limit")
        deadline = time.monotonic() + 7200
        waiting = False
        while True:
            if reason := _stop_reason(record):
                return finish(reason)
            if record["remaining"] <= 0:
                return finish("no automatic successor")
            if record["next"]:
                break
            if "status" not in record["steps"][-1]:
                return finish("no automatic successor")
            if time.monotonic() >= deadline:
                return finish("wait limit")
            if not waiting:
                print(f"Waiting for round {study}", file=sys.stderr)
                waiting = True
            time.sleep(15)
            record = read()
        if record["steps"][-1].get("failed") is not False:
            return finish("comparison incomplete")
        previous = record
        study = UUID(record["next"])
    raise AssertionError("Round limit must end the loop")
