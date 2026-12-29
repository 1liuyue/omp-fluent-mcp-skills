"""Read neutral CAD metadata first. Isolate the optional native reader from MCP stdio."""
from __future__ import annotations

from importlib.util import find_spec
import json
import math
from pathlib import Path
import shutil
import subprocess
import sys
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from .synthesizer import TopologyManifest


def _occ(path, unit):
    import gmsh

    gmsh.initialize(readConfigFiles=False, interruptible=False)
    try:
        gmsh.option.setNumber("General.Terminal", 0)
        gmsh.option.setString("Geometry.OCCTargetUnit", unit.upper())
        model = gmsh.model
        model.occ.importShapes(str(path))
        model.occ.synchronize()
        faces = model.getEntities(2)
        solids = model.getEntities(3)
        if not faces:
            raise ValueError("no_cad_faces")
        bounds = list(model.getBoundingBox(-1, -1))
        shared = {}
        normals = []
        for _, tag in faces:
            owners, _ = model.getAdjacencies(2, tag)
            if len(owners) > 1:
                shared[f"face:{tag}"] = [f"volume:{owner}" for owner in owners]
            try:
                low, high = model.getParametrizationBounds(2, tag)
                normal = model.getNormal(tag, (low + high) / 2)
                if len(normal) == 3 and all(map(math.isfinite, normal)) and any(normal):
                    normals.append(normal)
            except Exception:
                # Some trimmed surfaces have no evaluable midpoint.
                continue
        stats = dict(sampled_faces=len(normals))
        if normals:
            stats["mean_abs_components"] = [sum(map(abs, axis)) / len(normals) for axis in zip(*normals)]
        return dict(kernel_used="gmsh.model.occ", dimension=3 if solids else None,
                    bbox_raw=dict(min=bounds[:3], max=bounds[3:],
                                  extent=[b - a for a, b in zip(bounds[:3], bounds[3:])]),
                    entities=dict(volumes=len(solids), faces=len(faces)),
                    interfaces=list(shared), connectivity=shared, normal_stats=stats)
    finally:
        gmsh.finalize()


def _geometry(path, unit):
    from omp_platform.security import build_minimal_env

    try:
        child = subprocess.run(
            [sys.executable, "-I", str(Path(__file__).resolve()), str(path.resolve()), unit],
            env=build_minimal_env(), stdin=subprocess.DEVNULL, capture_output=True, check=True, timeout=30,
        )
        return json.loads(child.stdout.splitlines()[-1])
    except (OSError, subprocess.SubprocessError, ValueError, IndexError):
        return {}


def introspect_cad(input_path, *, declared_unit=None) -> TopologyManifest:
    from omp_platform.geometry.iges_audit import audit_iges_file
    from omp_platform.geometry.step_audit import audit_step_file
    from omp_platform.store import sha256_file
    from .synthesizer import TopologyManifest, input_reference

    path = Path(input_path)
    ext = path.suffix.lower()
    optional = {name: find_spec(name) is not None for name in ("OCC", "OCP", "FreeCAD")}
    optional["FreeCAD"] |= shutil.which("FreeCADCmd") is not None
    if declared_unit not in (None, "unknown", "m", "mm", "in"):
        raise ValueError("invalid_declared_unit")
    if ext in {".step", ".stp"}:
        audit = audit_step_file(path)
        entities = audit["entities"]
        kernel = "python-step"
    elif ext in {".iges", ".igs"}:
        audit = audit_iges_file(path)
        records = audit.get("records", {})
        entities = {"directory_entries": records["D"] // 2} if records else {}
        kernel = "python-iges"
    elif ext in {".fmd", ".scdoc", ".scdocx", ".dsco", ".sldprt", ".prt", ".catpart", ".x_t"}:
        missing = ["cad_native_kernel_required", "dimension", "bbox_raw", "regions"]
        if declared_unit in (None, "unknown"):
            missing.append("coord_unit")
        return TopologyManifest(source_kind="cad", rel_path=input_reference(path), sha256=sha256_file(path),
                                kernel_used="metadata", coord_unit=declared_unit or "unknown",
                                optional_kernels=optional, missing_facts=missing)
    else:
        raise ValueError("unsupported_cad_format")

    detected = audit["length_unit"]
    if detected == "inch":
        detected = "in"
    unit = declared_unit or (detected if detected != "mixed" else "unknown")
    hazards = list(audit.get("pitfalls", []))
    if audit["reason"] != "ok":
        hazards.append(audit["reason"])
    if audit["reason"] == "expected_ascii_iges_records":
        with path.open("rb") as stream:
            if any(not line.isascii() for line in stream):
                hazards.append("non_ascii_characters_detected")
    if unit != detected and "unknown" not in (unit, detected):
        hazards.append("cad_unit_conflict")
        unit = "unknown"
    geometry = {}
    if audit["reason"] == "ok" and unit in {"m", "mm", "in", "cm", "ft"}:
        geometry = _geometry(path, unit)
        if sha256_file(path) != audit["sha256"]:
            raise ValueError("input_changed_during_discovery")
    entities.update(geometry.pop("entities", {}))
    geometry.setdefault("kernel_used", kernel)
    missing = ["regions", "boundaries"]
    for key in ("dimension", "bbox_raw", "normal_stats"):
        if not geometry.get(key):
            missing.append(key)
    if unit == "unknown":
        missing.append("coord_unit")
    return TopologyManifest(source_kind="cad", rel_path=input_reference(path), sha256=audit["sha256"],
                            coord_unit=unit, detected_unit=detected, entities=entities, hazards=hazards,
                            optional_kernels=optional, missing_facts=missing, **geometry)


if __name__ == "__main__":
    print(json.dumps(_occ(sys.argv[1], sys.argv[2]), allow_nan=False))
