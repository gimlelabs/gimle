"""Portable, owner-requested snapshots of one Odin Research proof graph."""

from graphlib import TopologicalSorter
from html import escape
from importlib.resources import files
from uuid import UUID


def _label(node: dict) -> str:
    """Describe the scheduler outcome without certifying the original receipt."""
    state = node["status"]
    name = {
        "verified": "Verified",
        "checking": "Checking proof",
        "running": "Proving",
        "no_verified_proof": "No verified proof",
        "waiting": "Waiting",
        "retry_ready": "Ready to retry",
    }.get(state, state.replace("_", " ").capitalize())
    tone = (
        "good"
        if state == "verified"
        else "active"
        if state in {"running", "checking", "queued", "ready", "retry_ready"}
        else "muted"
    )
    return f'<span class="state {tone}">{escape(name)}</span>'


def _detail(
    node: dict, number: int, parents: list[int], children: list[int], names: list[str]
) -> str:
    """Keep the text equivalent of every edge accessible without SVG."""

    def links(indices: list[int]) -> str:
        return (
            " ".join(f'<a href="#goal-{i}">{escape(names[i])}</a>' for i in indices)
            or "None"
        )

    runs = ""
    for field, label in (
        ("run", "Reused run" if node.get("reuse_run") else "Run"),
        ("previous_run", "First attempt"),
    ):
        if node.get(field):
            runs += f"<dt>{label}</dt><dd><code>{UUID(node[field])}</code></dd>"
    return f"""<article id="goal-{number}">
<h3 tabindex="-1">{escape(node["theorem"])}</h3>{_label(node)}
<pre>{escape(node["proposition"])}</pre>
<dl><dt>Requires</dt><dd>{links(parents)}</dd>
<dt>Used by</dt><dd>{links(children)}</dd>{runs}</dl></article>"""


def render_report(study: dict) -> str:
    """Render a bounded DAG from an allowlist of public-facing fields."""
    nodes = study["graph"]
    names = [node["theorem"] for node in nodes]
    if len(names) > 8 or len(set(names)) != len(names):
        raise ValueError("Expected at most eight distinct proof goals.")
    parents = [[names.index(name) for name in node["depends_on"]] for node in nodes]
    levels = {}
    for i in TopologicalSorter(dict(enumerate(parents))).static_order():
        level = 1 + max((levels[p] for p in parents[i]), default=-1)
        levels[i] = level
    objective = study["plan"].get("objective")
    outcome = (
        ("Objective verified" if study["solved"] else "Objective open")
        if objective
        else "No formal objective"
    )
    layers = []
    details = []
    for level in sorted(set(levels.values())):
        cards = []
        for i, node in enumerate(nodes):
            if levels[i] != level:
                continue
            children = [j for j, edges in enumerate(parents) if i in edges]
            tags = []
            if objective and node["proposition"] == objective:
                tags.append("Objective")
            if node.get("reuse_run"):
                tags.append("Reused")
            if node.get("previous_run"):
                tags.append("Retry")
            refs = " ".join(map(str, parents[i]))
            cards.append(f"""<a class="node" id="card-{i}" data-level="{level}" href="#goal-{i}" data-id="{i}" data-parents="{refs}">
<small>{" · ".join(tags) or f"Goal {i + 1:02}"}</small>
<strong>{escape(names[i])}</strong>{_label(node)}</a>""")
            details.append(_detail(node, i, parents[i], children, names))
        layers.append('<div class="layer">' + "".join(cards) + "</div>")
    total = len(nodes)
    checked = sum(n["status"] == "verified" for n in nodes)
    title = escape(objective) if objective else "Exploratory study"
    summary = f"""<header><div class="brand">Gimle <span>/</span> Odin Research</div>
<small>Round {int(study["round"])} · Study {UUID(study["id"])}</small></header>
<h1>Proof dependencies<span>.</span></h1>
<section class="overview"><div><b>{outcome}</b><pre>{title}</pre></div>
<div class="count"><strong>{checked} / {total}</strong> graph goals verified</div></section>"""
    content = "<p>No proof graph was scheduled for this round.</p>"
    if nodes:
        matches = [i for i, n in enumerate(nodes) if n["proposition"] == objective]
        start = max(
            matches,
            key=lambda i: nodes[i]["status"] == "verified",
            default=len(nodes) - 1,
        )
        gutter = (
            " gutter"
            if any(
                levels[i] - levels[p] > 1
                for i, edges in enumerate(parents)
                for p in edges
            )
            else ""
        )
        content = f"""<p>Select a goal to trace its prerequisites. Arrows point from each lemma to the goals that use it. <span hidden>Scroll sideways for more goals.</span></p>
<main data-start="{start}"><div class="scroll"><div class="map{gutter}"><svg aria-hidden="true"></svg>{"".join(layers)}</div></div>
<section class="detail" aria-live="polite"><h2>Goal details</h2>{"".join(details)}<a hidden id="return">Back to selected goal</a></section></main>"""
    template = files("gimle_client").joinpath("report.html").read_text(encoding="utf-8")
    return template.replace("<!-- report -->", summary + content)
