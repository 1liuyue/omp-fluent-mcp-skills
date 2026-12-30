"""Live SP0 Tier 1 micro-probe. A single solve_spec Saga owns both Fluent sessions."""
from collections import defaultdict
from copy import deepcopy
from dataclasses import asdict
from itertools import product
import json
from pathlib import Path
import re
import tempfile
from threading import Event
import time

import numpy as np

from omp_platform.ir import compile_case_graph
from omp_platform.jobs.supervision import check_budget, workstation_slot
from omp_platform.meshing.gmsh_volume import write_fluent
from omp_platform.project.manager import register_input_file
from omp_platform.spec_identity import canonical_digest
from omp_platform.store import RunStore, sha256_file
from omp_platform.store._external import external_scope
from omp_platform.tx import freeze_spec_snapshot

from . import adapter
from .micro_qualify import (QualificationCache, QualificationError, QualificationRequest,
                            RunStoreQualificationSink, Status, _identity, _targets, qualify)
from .micro_templates import TemplateKind, extract_topology_signature, select_template


def _write_block(mesh, spec, path):
    """Hex faces point into the first owner, as in gmsh_volume.volume_block."""
    mesh.validate()
    block, = mesh.blocks
    region, = spec["topology"]["regions"].values()
    zones = {v["kind"]: v["zone"] for v in spec["expanded_boundaries"].values()}
    if (len(spec["expanded_boundaries"]) != 3 or set(zones) != {"velocity-inlet", "pressure-outlet", "wall"}
            or any(not re.fullmatch("[a-zA-Z][a-zA-Z0-9_-]*", z) or z == "interior"
                   for z in [region["zone"], *zones.values()])):
        raise QualificationError("MQ_ZONE_LAYOUT", Status.UNSUPPORTED)
    axes = block.coordinates()
    grid = np.arange(1, 1+mesh.cell_count).reshape(block.shape)
    nodes = np.arange(1, 1+np.prod([len(a) for a in axes])).reshape(tuple(map(len, axes)))
    faces = defaultdict(list)
    for axis in range(3):
        u, v = (axis+1) % 3, (axis+2) % 3
        shape = list(block.shape)
        shape[axis] += 1
        for index in np.ndindex(*shape):
            i = index[axis]
            prev = list(index)
            prev[axis] -= 1
            low = grid[tuple(prev)] if i else 0
            high = grid[index] if i < block.shape[axis] else 0
            ring = []
            for a, b in ((0, 0), (1, 0), (1, 1), (0, 1)):
                pt = list(index)
                pt[u] += a
                pt[v] += b
                ring.append(nodes[tuple(pt)])
            if high and low:
                faces["interior"].append((ring, high, low))
            else:
                kind = "wall" if axis else "velocity-inlet" if high else "pressure-outlet"
                faces[zones[kind]].append((ring if high else ring[::-1], high or low, 0))
    xyz = np.array(list(product(*axes)))
    write_fluent(path, [(region["zone"], "fluid", xyz, [4]*mesh.cell_count)], faces,
                 {"interior": "interior", **{z: k for k, z in zones.items()}})


class _LiveProbe:
    def __init__(self, root, raw, slot, budget):
        self.root, self.raw, self.slot = root, raw, slot
        self.budget, self.started = budget, time.monotonic()
        self.evidence = dict(directory=str(root))
        self.backend = None
        self.cancelled = Event()

    def check(self):
        if self.cancelled.is_set():
            raise QualificationError("MQ_TIMEOUT", Status.TIMEOUT)
        check_budget(self.root, self.budget, time.monotonic()-self.started)

    def start(self, session_id, mesh):
        from ..backends.pyfluent_backend import PyFluentBackend
        from ..profile import _profile_payload

        path = self.root / "probe.msh"
        graph = compile_case_graph(self.raw)
        _write_block(mesh, graph["spec"], path)
        project = self.root / "probe"
        entry = register_input_file(project, path)
        raw = deepcopy(self.raw)
        raw["source"] = dict(kind="mesh", dimension=3, coord_unit="m",
                             rel_path=entry["rel_path"], sha256=entry["sha256"])
        raw.pop("mesh_intent", None)
        # SP0 can otherwise stop at iteration one on a regular channel.
        raw["execution"]["stages"] = [dict(iterations=3, residual_targets={"x-velocity": 1e-12})]
        self.store = RunStore(project / "runs" / session_id)
        self.store.init_run(run_id=session_id, decision="micro")
        source = project / "project.json"
        source.write_text(json.dumps(raw, allow_nan=False), encoding="utf-8")
        snapshot = freeze_spec_snapshot(source, self.store.run_dir,
                                        input_manifest_sha256=sha256_file(project / "inputs/input_manifest.json"))
        self.settings = _settings(snapshot["spec"])
        self.backend = PyFluentBackend(processor_count=1, work_dir=self.store.run_dir)
        with external_scope(self.slot, None, recheck=self.check):
            self.backend.connect()
        if self.cancelled.is_set():
            self.cleanup(session_id)
            raise QualificationError("MQ_TIMEOUT", Status.TIMEOUT)
        observed = self.backend.execution_identity()
        self.evidence.update(identity=observed, cells=mesh.cell_count)
        build = observed["build_id"]
        return _profile_payload(build_id=build)["host_fingerprint"], build, 0

    def configure(self, session_id, request):
        # The adapter verifies each phase inside the transaction. Expose its separate
        # receipts to the probe protocol without replaying any external writes.
        channel = adapter.Fluent242Adapter(self.backend, self.store)
        patch = {"solve_spec": True}
        with external_scope(self.slot, None, recheck=self.check):
            preview = channel.transaction(patch)
            result = channel.transaction(patch, preview_sha256=preview["preview_sha256"],
                                         idempotency_key="solve_spec")
        if result["status"] != "committed":
            raise QualificationError("MQ_SAGA_FAILED")
        self.evidence["result"] = self.result = result["readback"]
        if self.result["simulated"] or not self.result["setup_verified"]:
            raise QualificationError("MQ_NOT_EXERCISED")
        return dict(tier1=self.settings, tier2=[], udf=[])

    def _observed(self, evidence):
        from .tier2_apply import _same
        actual = evidence["tier1_readback"]
        if not _same(self.settings, actual):
            raise QualificationError("MQ_READBACK_MISMATCH")
        # Settings serializes some integral floats as integers. Normalize only
        # after exact type-aware equality, retaining raw observations in evidence.
        values = {k: float(v) if type(self.settings[k]) is float else v for k, v in actual.items()}
        return dict(tier1=values, tier2=[], udf=[])

    def readback(self, session_id):
        return self._observed(self.result["methods"])

    def solve(self, session_id, steps):
        stage, = self.result["stages"]
        return stage["completed"]

    def cold_reload(self, session_id):
        cold = self.result["reload_receipt"]
        if not (cold["prior_exited"] and cold["finite_ok"] and cold["reloaded"]):
            raise QualificationError("MQ_COLD_RELOAD_MISMATCH")
        return self._observed(cold)

    def cleanup(self, session_id):
        self.cancelled.set()
        if self.backend and self.backend.connected:
            self.evidence["exit"] = exit_result = self.backend.disconnect()
            if exit_result.get("exited") is not True:
                raise QualificationError("MQ_CLEANUP_FAILED")


def _settings(spec):
    return {adapter.setting_name(path): value for path, value in adapter.tier1_settings(spec)}


def micro_qualify(raw, cache, *, live=False, root=None, store=None, license_receipt=None):
    from ..profile import _profile_payload

    cache = Path(cache)
    if cache.is_file() and cache.stat().st_nlink != 1:
        raise QualificationError("MQ_CACHE_UNSAFE")
    graph = compile_case_graph(raw)
    spec = graph["spec"]
    signature = extract_topology_signature(spec)
    template = select_template(signature)
    info = dict(template=template.kind, topology_sha256=signature.topology_sha256, cache=str(cache))
    if (template.kind != TemplateKind.SINGLE or graph["mutation_tier"] != "tier1_only"
            or spec["physics"]["flow"]["time_mode"] != "steady" or not spec.get("execution")
            or spec["execution"]["steady_pressure"]):
        return dict(info, status=Status.UNSUPPORTED, cache_hit=False), not live

    def for_build(build):
        host = _profile_payload(build_id=build)["host_fingerprint"]
        return QualificationRequest(
            spec, host, build, 0, canonical_digest(dict(plan=graph["plan"])),
            canonical_digest(dict(adapter=sha256_file(Path(adapter.__file__)), probe=sha256_file(Path(__file__)))),
            _settings(spec))

    if not live:
        matches = []
        if cache.exists():
            reader = QualificationCache(cache.parent, _profile_payload()["host_fingerprint"],
                                        cache_file=cache, read_only=True)
            for build in reader.builds():
                request = for_build(build)
                identity = _identity(request, template, signature, _targets(request))
                receipt = reader.lookup(identity, False)
                if receipt:
                    matches.append(receipt)
        return dict(info, status="matched", cache_hit=bool(matches), matching_builds=[
            item["fluent_build"] for item in matches], receipt=matches[0] if len(matches) == 1 else None), True

    if license_receipt is None:
        from ..license_probe import check_license
        license_receipt = check_license()
    if (license_receipt.get("status") != "PROBE_PASS" or not license_receipt.get("build_id")
            or license_receipt.get("exited") is not True or license_receipt.get("product_version") != "24.2.0"):
        return dict(info, status=Status.UNAVAILABLE, error_code="license_probe_failed"), False
    request = for_build(license_receipt["build_id"])
    info["cache_key"] = canonical_digest(_identity(request, template, signature, _targets(request)))
    root = root or Path(tempfile.mkdtemp(prefix="omp-micro-"))
    limits = spec["resources"]
    budget = dict(max_wall_seconds=min(600., limits["wall_time_s"]), max_ram_gb=limits["memory_gb"])
    with workstation_slot(reserve_cores=1, reserve_ram_gb=budget["max_ram_gb"]) as slot:
        executor = _LiveProbe(root, raw, slot, budget)
        result = qualify(request, executor, cache_file=cache, timeout_s=budget["max_wall_seconds"],
                         sink=RunStoreQualificationSink(store) if store else None)
    return dict(info, **asdict(result), evidence=executor.evidence), result.status == Status.API_QUALIFIED
