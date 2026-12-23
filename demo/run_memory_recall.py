"""Offline MCP protocol replay for two independent projects. No solver operations."""
from __future__ import annotations

import asyncio
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from mcp.client import Client

from omp_platform.project import init_project, register_input_file
from omp_platform.store import RunStore
from pyfluent_mcp_compat.server import OmpMcpServer, build_mcp_app


# Natural decisions corresponding to the five parts of the general prompt guide.
MODULES = (
    ("A", "duct", "mesh", "选网格，控制近壁分辨率"),
    ("B", "duct", "post", "比较皮托管与多声道超声波的测量误差，按等面积布点"),
    ("C", "tracer", "solve", "比较注入方案的混合程度"),
    ("D", "tracer", "post", "考察施密特数和浓度加权对取样误差的影响"),
    ("E", "tracer", "deliver", "无实测时的可信度、论文图平滑与同色标"),
)

PARAPHRASES = (
    ("duct", "L2", "贴着管壁的第一排格子应该多高", "yplus-wall-treatment"),
    ("duct", "L2", "小格子歪得厉害，能不能用", "mesh-quality-standards"),
    ("duct", "L3", "越算数值跳得越厉害", "divergence-recovery-matrix"),
    ("duct", "L4", "沿圆截面在哪里插探头", "equal-area-traverse-method"),
    ("duct", "L4", "沿多条声束如何合成读数", "ultrasonic-quadrature-weights"),
    ("tracer", "L4", "下游不同位置的标记气体是否混匀", "tracer-gas-dilution-method"),
    ("tracer", "L5", "怎样让几张图的颜色深浅能直接比较", "postprocessing-averaging"),
    ("tracer", "L3", "iteration blew up", "divergence-recovery-matrix"),
)


def prepare(root: Path, slug: str, *, tracer: bool) -> Path:
    """Only metadata is consumed. Never present the fixture as a usable mesh."""
    project = Path(init_project(root, slug)["project_dir"])
    placeholder = root / "offline.msh"
    if not placeholder.exists():
        placeholder.write_text("Metadata fixture only. Not a Fluent mesh.", encoding="utf-8")
    registered = register_input_file(project, placeholder, category="geometry")
    flow = dict(turbulence_intensity=.05, viscosity_ratio=10.)
    ports = dict(inlet=dict(kind="velocity-inlet", zone="inlet", velocity_m_s=2., **flow),
                 outlet=dict(kind="pressure-outlet", zone="outlet", **flow,
                             gauge_pressure=dict(value=0., unit="Pa", origin="fixture", confirmed=True)),
                 wall=dict(kind="wall", zone="wall"))
    physics = dict(time_mode="steady", solver="pressure-based", turbulence="sst-k-omega",
                   energy=False, operating_pressure_pa=101325.)
    fluid = dict(name="air", density_kg_m3=1.2, viscosity_pa_s=1.8e-5)
    acceptance = dict(mass_balance_rel_tol=.001)
    if tracer:
        fluid = dict(name="mixture", species=["marker", "carrier"], density_law="volume-weighted-mixing-law",
                     viscosity_pa_s=1.8e-5, diffusivity_m2_s=1.e-5)
        ports["injector"] = dict(kind="velocity-inlet", zone="injector", velocity_m_s=.1, **flow)
        for key in ("inlet", "injector", "outlet"):
            fraction = 1. if key == "injector" else 0.
            ports[key]["mass_fractions"] = dict(marker=fraction, carrier=1.-fraction)
        physics["turbulent_schmidt"] = .7
        acceptance["species_balance_rel_tol"] = .001
    spec = dict(
        schema_version=2, project_slug=slug, title="烟道内示踪气体稀释法与混合评价" if tracer else "烟囱内烟气流场预调查",
        source=dict(kind="mesh", dimension=3, coord_unit="m", rel_path=registered["rel_path"],
                    sha256=registered["sha256"]),
        physics=physics, materials={"fluid": fluid}, regions={"interior": "fluid"}, boundaries=ports,
        characteristic_length=dict(value=1., unit="m", origin="fixture", confirmed=True),
        resources=dict(max_cores=1, max_ram_gb=2.), acceptance=acceptance, confirmed=True,
        origin="offline memory test", solution=dict(initialization="hybrid", stages=[dict(iterations=1)]),
        figures=["geometry_locator_sections", "boundary_layer_yplus_panel"])
    (project / "project.json").write_text(json.dumps(spec, ensure_ascii=False), encoding="utf-8")
    return project


async def replay(root: Path) -> dict:
    server = OmpMcpServer(backend_mode="fake", allowed_roots=[root])
    results = {}
    async with Client(build_mcp_app(server)) as client:
        async def call(tool, **args):
            result = await client.call_tool(tool, args)
            data = json.loads(result.content[0].text)
            if result.is_error or data.get("status") != "ok":
                raise ValueError((tool, data))
            return data

        for tracer, slug in ((False, "duct"), (True, "tracer")):
            project = prepare(root, slug, tracer=tracer)
            run = project / "runs" / "offline"
            observed = {}
            probe = await call("env_probe")
            if probe["backend_connected"] or probe["tool_count"] != 29:
                raise ValueError("Expected the offline 29-tool surface")
            start = await call("create_run", run_dir=str(run), decision="离线检索演练")
            for number, layer in enumerate(("env", "frame", "mesh", "solve", "post", "deliver")):
                # No manual stage query, aliases or target IDs supplied to the recommender.
                if number < 2:
                    response = (probe, start)[number]
                else:
                    response = await call("set_workflow_phase", run_dir=str(run), layer=layer)
                memory = response["memory"]
                if memory["status"] != "ok" or memory["stage"] != f"L{number}" or not memory["items"]:
                    raise ValueError((slug, layer, memory))
                summaries = memory["items"] + memory.get("convergence", [])
                if any("body" in item for item in summaries):
                    raise ValueError("Summary leaked card body")
                ids = [item["id"] for item in summaries]
                # The explicit read below only checks that the first recommendation can be opened.
                card = await call("memory_query", run_dir=str(run), mode="l2", card_id=ids[0])
                if not card["card"]["body"] or card["card"]["id"] != ids[0]:
                    raise ValueError("Broken recommendation")
                observed[memory["stage"]] = [cid.rsplit("/", 1)[-1] for cid in ids]
            store = RunStore(run)
            if store.list_transactions() or store.get_active_grant() or server.backend.connected:
                raise ValueError("Unexpected solver side effect")
            results[slug] = observed
            symptom = "压力出口回流组分设置报错" if tracer else "negative_cell_volume"
            diagnostic = await call("recovery_diagnose", run_dir=str(run), symptom=symptom)
            hints = diagnostic["memory"]
            results.setdefault("diagnostics", {})[slug] = {
                "action": diagnostic["action"], "next_step": hints["next_step"],
                "cards": [r["id"].rsplit("/", 1)[-1] for r in hints["items"]]}
            if store.get_recovery_state() or store.list_transactions():
                raise ValueError("A read-only diagnosis consumed the recovery budget")

        comparisons = []
        for slug, stage, text, expected in PARAPHRASES:
            item = dict(query=text, stage=stage, expected=expected)
            for ranking in ("lexical", "vector", "hybrid"):
                resp = await call("memory_query", run_dir=str(root / slug / "runs/offline"),
                                  mode="l1", stage=stage, ranking=ranking, query=text, top_k=3)
                ids = [row["id"].rsplit("/", 1)[-1] for row in resp["items"]]
                item[ranking] = ids.index(expected) + 1 if expected in ids else None
            comparisons.append(item)
        results["paraphrases"] = comparisons

        # Additional independent fixtures exercise the five engineering questions.
        results["modules"] = {}
        for module, slug, layer, decision in MODULES:
            run = root / slug / "runs" / f"module-{module.lower()}"
            await call("create_run", run_dir=str(run), decision=decision)
            phase = await call("set_workflow_phase", run_dir=str(run), layer=layer)
            memory = phase["memory"]
            if memory["status"] != "ok" or not memory["items"] or memory["project"] != slug:
                raise ValueError((module, memory))
            results["modules"][module] = dict(
                stage=memory["stage"], decision=decision,
                cards=[row["id"].rsplit("/", 1)[-1] for row in memory["items"]])
            store = RunStore(run)
            if store.list_transactions() or store.get_active_grant() or server.backend.connected:
                raise ValueError("Unexpected solver side effect")
    return results


def run_demo() -> dict:
    base = Path(__file__).resolve().parent / ".runs"
    base.mkdir(exist_ok=True)
    with TemporaryDirectory(dir=base) as tmp:
        root = Path(tmp)
        # Never load the operator's real private cards into a public demo.
        with patch.dict(os.environ, OMP_FLUENT_CONFIG=str(root / "local/config.toml")):
            return asyncio.run(replay(root))


if __name__ == "__main__":
    print(json.dumps(run_demo(), ensure_ascii=False, indent=2))
