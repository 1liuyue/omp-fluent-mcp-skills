"""Test-local 2D planar slice fixtures derived from the migrated PyFluent CHT (02) and Catalytic (05) demos."""
from __future__ import annotations

import json
from pathlib import Path

from omp_platform.meshing.planar import prepare_planar
from omp_platform.project import register_input_file


def _quantity(value: float, unit: str) -> dict:
    return dict(value=value, unit=unit, origin="PyFluent demo 2D slice reference", confirmed=True)


def _metric(scope: str, role: str, field: str, reduction: str, tol: float, **kwargs) -> dict:
    return dict(scope=scope, role=role, field=field, reduction=reduction, absolute_tol=tol, relative_tol=0.0, **kwargs)


def planar_slice_inputs(key: str):
    """Return (regional_spec, planar_mesh_recipe, expected_reference) for 2D UDF/source/study tests."""
    drag = key == "drag"
    if key not in ("quad", "tri", "drag"):
        raise ValueError(key)
    raw = dict(
        schema_version=3,
        execution="regional_solve",
        confirmed=True,
        origin="Unit-depth validation derived from PyFluent CHT & Catalytic demos",
        resources=dict(max_cores=1, max_ram_gb=2.0, max_wall_seconds=900, min_free_disk_gb=1.0),
        acceptance=dict(energy_balance_abs_tol_w=1.0e-4),
        characteristic_length=_quantity(0.004, "m"),
        solution=dict(
            initialization="hybrid" if drag else "standard",
            residual_criteria={"energy": 1.0e-10},
            stages=[
                dict(
                    iterations=600,
                    monitor=dict(batch_iterations=10, min_span_iterations=50, window=2, consecutive=3),
                )
            ],
        ),
    )
    cfg = dict(
        topology="tri" if key == "tri" else "quad",
        max_size_m=0.0005,
        max_cells=20000,
        tolerance=0.005,
        min_sicn=0.1,
    )
    ref = dict(
        areas_m2={},
        volumes_m3={},
        streams={},
        duty_w={},
        source_w={},
        ordered_duty=[],
        abs_tol_w=0.0001,
        rel_tol=0.005,
        outlet_tol_k=0.001,
    )
    if drag:
        # 2D porous-drag plug slice aligned with PyFluent 05-catalytic-converter momentum sink validation.
        cfg.update(
            regions={"stream": dict(add=[dict(box_m=[0, 0, 0.04, 0.004])])},
            selectors={
                "feed": [dict(box_m=[0, 0, 0, 0.004])],
                "exit": [dict(box_m=[0.04, 0, 0.04, 0.004])],
                "slip": [dict(box_m=[0, 0, 0.04, 0]), dict(box_m=[0, 0.004, 0.04, 0.004])],
            },
            sources=dict(drag_kg_m3_s={"stream": 10000.0}),
        )
        raw["acceptance"]["mass_balance_rel_tol"] = 0.001
        raw.update(
            physics=dict(
                solver="pressure-based",
                time_mode="steady",
                turbulence="laminar",
                energy=True,
                operating_pressure_pa=101325.0,
            ),
            mesh_profile="laminar-channel",
            materials={
                "liquid": dict(
                    kind="fluid",
                    name="liquid",
                    density_kg_m3=1000.0,
                    viscosity_pa_s=0.001,
                    thermal_conductivity_w_m_k=0.6,
                    specific_heat_j_kg_k=4000.0,
                )
            },
            regions={"stream": dict(kind="fluid", zone="stream", material="liquid")},
            boundaries={
                "feed": dict(region="stream", zone="feed", kind="velocity-inlet", velocity_m_s=0.05, temperature_k=300.0),
                "exit": dict(
                    region="stream",
                    zone="exit",
                    kind="pressure-outlet",
                    gauge_pressure=_quantity(0.0, "Pa"),
                    temperature_k=300.0,
                ),
                "slip": dict(region="stream", zone="slip", kind="symmetry"),
            },
            metrics={
                "dp": _metric("boundary", "feed", "pressure_pa", "area_average", 0.001, reference_role="exit"),
                "out": _metric("boundary", "exit", "temperature_k", "mass_weighted_average", 0.001),
            },
        )
        ref.update(
            volumes_m3={"stream": 0.00016},
            source_w={"stream": 0.0},
            pressure_drop_pa={"stream": 20.0},
            streams={"stream": dict(mass_kg_s=0.2, capacity_w_k=800.0, inlet_k=300.0)},
        )
    else:
        # 2D solid-solid contact slice aligned with PyFluent 02-conjugate-heat-transfer tube-fin junction.
        cfg.update(
            regions={
                "hot": dict(add=[dict(box_m=[0, 0, 0.01, 0.004])]),
                "base": dict(add=[dict(box_m=[0, 0.004, 0.01, 0.008])]),
            },
            selectors={"sink": [dict(box_m=[0, 0.008, 0.01, 0.008])]},
            remaining_walls={"hot": "shell", "base": "sides"},
            refinements=[dict(box_m=[0, 0.003, 0.01, 0.005], size_m=0.00025)],
        )
        if key == "quad":
            cfg["sources"] = dict(energy_regions=["hot"])
        raw.update(
            physics=dict(solver="conduction", time_mode="steady", energy=True),
            materials={
                "metal": dict(
                    kind="solid",
                    name="metal",
                    thermal_conductivity_w_m_k=10.0,
                    density_kg_m3=2700.0,
                    specific_heat_j_kg_k=900.0,
                )
            },
            regions={r: dict(kind="solid", zone=r + "-cells", material="metal") for r in ("hot", "base")},
            interfaces={
                "joint": dict(
                    region_a="hot",
                    region_b="base",
                    kind="thermal-contact",
                    connection="nonconformal",
                    zone="joint-a",
                    shadow_zone="joint-b",
                    contact_resistance_m2_k_w=0.002,
                )
            },
            sources={"heater": dict(kind="energy", region="hot", power_density_w_m3=25000.0)},
            boundaries={
                "shell": dict(kind="wall", region="hot", zone="shell", heat_flux_w_m2=0.0),
                "sides": dict(kind="wall", region="base", zone="sides", heat_flux_w_m2=0.0),
                "sink": dict(kind="wall", region="base", zone="sink", temperature_k=300.0),
            },
            metrics={
                "duty": _metric("interface", "joint", "heat_rate_w", "integral", 1.0e-5),
                "peak": _metric("region", "hot", "temperature_k", "max", 0.001),
            },
        )
        ref.update(
            volumes_m3={"hot": 0.00004, "base": 0.00004},
            source_w={"hot": 1.0, "base": 0.0},
            areas_m2={"joint": 0.01},
            duty_w={"joint": 1.0},
        )
    return raw, cfg, ref


def build_planar_project(root: Path, key: str, prompt: Path):
    raw, cfg, ref = planar_slice_inputs(key)
    intent, recipe, expected = [root / (key + "-" + s + ".json") for s in ("physics", "grid", "expected")]
    for path, data in zip((intent, recipe, expected), (raw, cfg, ref), strict=True):
        with path.open("x", encoding="utf-8") as out:
            json.dump(data, out, indent=2, allow_nan=False)
    project = root / ("planar-" + key)
    mesh = prepare_planar(recipe, intent, prompt, project)
    if mesh["status"] != "ok":
        raise ValueError(mesh)
    register_input_file(project, expected, category="reference", target_name="expected.json")
    return project, mesh
