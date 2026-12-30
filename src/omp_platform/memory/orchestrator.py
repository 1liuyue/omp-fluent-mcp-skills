"""Select advisory memory from workflow events. This module cannot change solver settings."""
from __future__ import annotations

from .context import MemoryContext
from .retrieval import Query
from .store import MemoryError

STAGES = dict(env="L0", frame="L1", mesh="L2", solve="L3", post="L4", deliver="L5")


def stage_tags(context: MemoryContext, stage: str) -> tuple[list[str], set[str]]:
    spec = context.spec
    physics = spec.get("physics") or {}
    regime = spec.get("regime") or {}
    materials = spec.get("materials") or {}
    ports = spec.get("expanded_boundaries") or spec.get("boundaries") or {}
    if not all(isinstance(part, dict) for part in (physics, regime, materials, ports)):
        raise MemoryError("invalid_memory_scope", "Invalid project context")
    fluid = spec.get("fluid") or next(iter(materials.values()), {})
    if not isinstance(fluid, dict) or not all(isinstance(b, dict) for b in ports.values()):
        raise MemoryError("invalid_memory_scope", "Invalid fluid or boundary context")
    turbulent = (physics["turbulence"] != "laminar" if physics.get("turbulence")
                 else regime.get("turbulent"))
    mixture = bool(physics.get("species", {}).get("enabled"))
    outlet = any(b.get("kind") == "pressure-outlet" for b in ports.values())
    figures = spec.get("figures") or []
    # A study title may name several scenarios. Prefer the actual run's physics.
    excluded = set()
    if spec.get("schema_version") == 4 and fluid and not mixture:
        excluded.update(("species-transport", "solver-species"))
    if ports and not outlet:
        excluded.add("outlet-backflow")
    if turbulent is False:
        excluded.add("yplus")
    tags = {
        "L0": ["contract", "offline"],
        "L1": ["dimensionless", "selector"],
        "L2": ["mesh-handoff", "mesh", "mesh-method"],
        "L3": ["discretization", "convergence"],
        "L4": ["mass-balance", "postprocessing"],
        "L5": ["credibility", "contract"],
    }[stage]
    if stage == "L1" and physics.get("turbulence"):
        tags.append(physics["turbulence"])
    if stage in ("L2", "L4") and turbulent:
        tags.insert(0, "yplus")
    source = spec.get("source") or {}
    if stage == "L3" and isinstance(source, dict) and source.get("kind") in ("mesh", "cad"):
        # Keep the conservation checklist ahead of residual details in the five suggestions.
        tags = ["mesh-handoff", "discretization", "mass-balance", "convergence"]
    if stage == "L3" and mixture and outlet:
        tags.insert(0, "outlet-backflow")
    if stage in ("L1", "L3", "L4") and mixture and (
        physics["species"].get("reactions", "off") == "off" or Query.parse(context.task).medium == "gas"
    ):
        tags.insert(0, "species-transport")
    if stage in ("L3", "L4") and physics.get("thermal", {}).get("enabled", regime.get("energy")):
        tags.insert(0, "energy-balance")
    if stage == "L5" and figures:
        tags.insert(0, "interpolation")
    return tags, excluded


def recommend(context: MemoryContext, stage: str, *, top_k: int = 5) -> dict:
    tags, excluded = stage_tags(context, stage)
    items = context.cards.recall_l1(stage=stage, query=context.task, decision=context.decision, preferred_tags=tags,
                                    excluded_tags=excluded, top_k=top_k)
    result = dict(status="ok", stage=stage, project=context.project, items=items, advisory_only=True)
    if stage in ("L1", "L3", "L4") and (context.spec.get("physics") or context.spec.get("execution")):
        transient = (context.spec.get("physics") or {}).get("flow", {}).get("time_mode") == "transient"
        criteria = "concepts/transient-convergence" if transient else "concepts/residual-convergence-criteria"
        topics = [criteria]
        if stage == "L1":
            topics.append("heuristics/convergence-monitor-selection")
        elif not transient:
            topics.append("heuristics/convergence-stability-window")
        if stage == "L4":
            topics.append("concepts/convergence-and-conservation")
        hits = context.cards.topic_summaries(topics, stage=stage, context=context.task)
        seen = {item["id"] for item in items}
        result["convergence"] = [hit for hit in hits if hit["id"] not in seen][:max(0, top_k)]
    return result
