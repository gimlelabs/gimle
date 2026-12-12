"""Plan closed proof obligations from a study and its verified history."""

import json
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


def plan(
    client: httpx.Client,
    headers: dict[str, str],
    study: UUID,
    limit: int,
    submit: bool,
    reviewed: Path | None = None,
    retry_failed: bool = False,
    proof_order: str | None = None,
) -> dict:
    """Preview or dispatch one graph. Repeated calls return the bound graph."""
    if proof_order is not None and proof_order not in ("codex-first", "claude-first"):
        raise ValueError("Invalid proof agent order")
    path = f"/v1/odin/research/{study}"
    record = client.get(path, headers=headers).raise_for_status().json()
    if record.get("graph"):
        if proof_order and any(
            node.get("proof_order") != proof_order
            for node in record["graph"]
            if not node.get("reuse_run")
        ):
            raise ValueError(
                "This round already has a plan with a different proof order."
            )
        return {"graph": record["graph"]}
    objective = record["plan"].get("objective")
    if not objective or "reusable" not in record:
        raise ValueError(
            "Planning requires a formal objective and a compatible Gimle API."
        )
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
        return (
            client.post(path + "/graph", headers=headers, json=raw)
            .raise_for_status()
            .json()
        )
    if (retry_failed or proof_order) and limit > 4:
        raise ValueError(
            "Recovery allows up to four new goals. Set --max-nodes to 4 or fewer."
        )
    if objective in offers:
        data = {"nodes": [{"theorem": "objective", "proposition": objective}]}
    else:
        task = {
            "problem": record["problem"],
            "objective": objective,
            "verified": list(offers),
            "max_nodes": limit,
        }
        response = odin_runner.suggest(
            odin_runner.codex_command(planning=True), {"planning": task}, codex=True
        )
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
    if not submit:
        return graph
    return (
        client.post(path + "/graph", headers=headers, json=graph)
        .raise_for_status()
        .json()
    )
