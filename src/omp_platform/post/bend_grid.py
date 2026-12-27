"""Three-level verification for a rectangular bend. A mesh alone has no flow GCI."""
import math
from pathlib import Path

import numpy as np

from ..meshing.bend_audit import audit_bend
from ..physics.scales import compute_gci
from ..tx.case_spec_ir import is_finite_number
from ..verdicts import Verdict
from .network_grid import frozen_sst_mesh


def _inventory(check, audit, grid):
    native = check["native_check"]
    inv = native.get("inventory")
    cores = check.get("requested_cores")
    if not inv or type(cores) is not int or cores < 1:
        raise ValueError("missing_bend_inventory")
    bounds = np.asarray(inv["bounds_m"])
    if (bounds.shape != (2,3) or not np.allclose(bounds, audit["bounds_m"], rtol=2.e-6, atol=1.e-13)
            or not is_finite_number(inv["total_volume_m3"])
            or not math.isclose(inv["total_volume_m3"], audit["volume_m3"], rel_tol=2.e-6)
            or not math.isclose(native["minimum_volume"], audit["minimum_volume_m3"], rel_tol=2.e-6)):
        raise ValueError("native_bend_scale_or_volume")
    kinds = {"passage":"fluid", "interior":"interior", "feed":"velocity-inlet",
             "discharge":"pressure-outlet", "walls":"wall"}
    if set(inv["cells"]) != {"passage"} or set(inv["faces"]) != set(kinds)-{"passage"}:
        raise ValueError("unexpected_native_zones")
    for name, row in {**inv["cells"], **inv["faces"]}.items():
        expected = grid["cell_count"] if name == "passage" else grid["faces"][name]
        parts = row["partitions"]
        if (row["kind"] != kinds[name] or type(row["count"]) is not int or row["count"] != expected
                or len(parts) != cores or any(type(n) is not int or n < 0 for n in parts)
                or sum(parts) != expected or (name == "passage" and min(parts) == 0)):
            raise ValueError("native_zone_or_partition_mismatch")
    return inv


def _level_with_grid(run, native):
    run, anchor, mesh, grid, digest, check, settings = frozen_sst_mesh(run, Path(native))
    if "bend" not in grid or {"geometry", "taps_m"} & grid.keys():
        raise ValueError("expected_rectangular_bend")
    audit = audit_bend(mesh, grid)
    inv = _inventory(check, audit, grid)
    continuous = grid["continuous_volume_m3"]
    level = (settings, grid["bend"]), dict(
        run_id=run.name, mesh_sha256=check["mesh_sha256"], native_sha256=digest,
        snapshot_sha256=anchor["snapshot_file_sha256"], quality=check["metrics"],
        inventory=inv, cells=grid["cell_count"], growth=grid["growth"],
        counts=[*grid["axial_cells"],grid["radial_cells"],grid["span_cells"]],
        first_heights_m=[grid["radial_height_m"],grid["span_height_m"]],
        continuous_volume_m3=continuous, volume_relative_error=abs(audit["volume_m3"]/continuous-1),
        **audit)
    return level, grid


def bend_level(run, native):
    return _level_with_grid(run, native)[0]


def bend_grid_study(runs, native):
    return verified_bend_grids(runs, native)[0]


def verified_bend_grids(runs, native):
    if len(runs) != 3 or len(native) != 3:
        raise ValueError("expected_three_bend_grids_and_receipts")
    pairs = [_level_with_grid(run, receipt) for run, receipt in zip(runs, native, strict=True)]
    levels = [level for level, _ in pairs]
    if any(key != levels[0][0] for key, _ in levels):
        raise ValueError("incompatible_bend_geometry_or_physics")
    rows = [row for _,row in levels]
    ratios = []
    for a,b in zip(rows,rows[1:]):
        ratio = a["h_m"]/b["h_m"]
        if (not ratio >= 1.3 or not b["volume_relative_error"] < a["volume_relative_error"]
                or not all(math.isclose(y/x, ratio, rel_tol=.02)
                           for x,y in zip(a["counts"],b["counts"], strict=True))
                or not all(x>y for x,y in zip(a["first_heights_m"],b["first_heights_m"], strict=True))):
            raise ValueError("insufficient_systematic_refinement")
        ratios.append(ratio)
    report = dict(scope="mesh_preflight_only", levels=rows, ratios=ratios,
                geometry_volume_gci=compute_gci(*(r["volume_m3"] for r in rows), ratios[1], ratios[0]),
                flow_gci=None, grid_independence=Verdict.UNKNOWN.value, physical_verdict=Verdict.UNKNOWN.value)
    return report, pairs
