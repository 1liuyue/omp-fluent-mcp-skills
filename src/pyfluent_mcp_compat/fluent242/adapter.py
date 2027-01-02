"""Single v4 CaseGraph execution path inside the existing checkpointed Saga."""
from __future__ import annotations

from contextlib import contextmanager
from copy import deepcopy
from dataclasses import dataclass
import json
import math
import re
from pathlib import Path
from tempfile import mkdtemp
from types import MappingProxyType

from omp_platform.ir import compile_case_graph
from omp_platform.post.conservation import audit_v4_conservation
from omp_platform.post.postop import reference_difference, temporal_observation
from omp_platform.security import resolve_confined_path
from omp_platform.store import RunStore, RunStoreError, sha256_file
from omp_platform.tx.binding import BindingError, ExecutionBinding, PREVIEW_VERSION
from omp_platform.tx.ir_types import CompiledTransactionPlan, PatchOp
from omp_platform.tx.saga import SagaExecutor
from omp_platform.verdicts import MECHANICAL_MAX_VERDICT

from .api_tree import current_tree, validate_ops
from .tier2_apply import apply_tier2_with_guards, verify_tier2_cold_reload

from ..backends.shared_boundaries import setting_node as _setting


def _apply_residual_criteria(sol, criteria, guard):
    for name, criterion in criteria.items():
        eq = sol.monitor.residual.equations[name]
        _setting(eq.monitor, True, guard, f'{name}.monitor')
        _setting(eq.check_convergence, True, guard, f'{name}.check_convergence')
        _setting(eq.absolute_criteria, criterion, guard, name)


@contextmanager
def iteration_transcript(session, output: Path, *, guard):
    """Close the solver-owned file before reading the last row of a batch."""
    # Only the new iteration window, without connection details or launch banner.
    if output.exists():
        raise ValueError('Refusing to overwrite existing transcript')
    guard()
    session.settings.file.start_transcript(file_name=str(output))
    try:
        yield
    finally:
        guard.check_owner()
        session.settings.file.stop_transcript()


def report_values(reports, names):
    values = {}
    for row in reports.compute(report_defs=names):
        for name, value in row.items():
            if name in values:
                raise ValueError('duplicate_surface_sample:' + name)
            values[name] = value
    return values



def periodic_modes(threads):
    """Read SP0's persisted periodic type on both sides of pre-existing pairs."""
    modes = {}
    for text in threads:
        for block in re.split(r"(?m)^\s*\(39\s+", text)[1:]:
            match = re.match(r'\((\d+)\s+periodic\s+("[^"\r\n]+"|[^\s()"]+)\s+1\)', block)
            if not match:
                continue
            key = int(match[1])
            flags = re.findall(r"\(angular\?\s+\.\s+(#[tf])\)", block)
            if key in modes or len(flags) != 1:
                raise ValueError("ambiguous_periodic_mode")
            modes[key] = (match[2].strip('"'), "rotational" if flags[0] == "#t" else "translational")
    return modes


def empty_nci_walls(faces):
    """SP0 lists non-overlapping walls even for fully covered interface sides.

    A real uncovered patch has its own CFF face zone. Preserve every such
    zone, including those with only a single face.
    """
    return {name + "-non-overlapping" for name, row in faces.items()
            if row["zoneType"] == 24} - faces.keys()


def inventory(spec):
    top = spec["topology"]
    zones = {r["zone"]: r["kind"] for r in top["regions"].values()}
    zones.update({b["zone"]: b["kind"] for b in spec["expanded_boundaries"].values()})
    for face in top["interfaces"].values():
        zones.update(dict.fromkeys(face["zones"], "interface"))
    for pair in top["periodic_pairs"].values():
        zones[pair["zone"]] = "periodic"
        zones[pair["shadow_zone"]] = "periodic-shadow"
    return zones


def frozen_graph(store):
    anchor = store.verify_spec_snapshot_integrity()
    if not anchor["ok"] or not anchor.get("spec_sha256") or not store.get_kv("spec_snapshot_sha256"):
        raise BindingError("invalid_spec_snapshot")
    spec = anchor["spec"]
    if not isinstance(spec, dict) or spec.get("schema_version") != 4:
        raise BindingError("invalid_spec_snapshot")
    raw = deepcopy(spec)
    point = raw.pop("study_point", None)
    if point:
        from omp_platform.studies.study import validate_binding
        validate_binding(store, point)
    for stage in raw.get("execution", {}).get("stages", []):
        monitor = stage.get("monitor")
        if monitor:
            monitor.pop("policy_version")
            sources = monitor.pop("residual_sources")
            if any(v != "explicit" for v in sources.values()):
                monitor["residual_limits"] = {}
    expanded = raw.pop("expanded_boundaries")
    connectivity = None
    # A shared template cannot encode distinct per-zone owners. Only replay
    # measured bindings after anchor verification. Older expansions without
    # these roles retain their inventory-only compilation.
    if any(role.startswith("@default:") and "region" in bc
           and "region" not in raw.get("boundary_defaults", {}).get(bc["kind"], {})
           for role, bc in expanded.items()):
        regions = raw["topology"]["regions"]
        connectivity = {}
        for bc in expanded.values():
            if "region" in bc:
                if bc["region"] not in regions:
                    raise BindingError("inconsistent_frozen_graph")
                connectivity[bc["zone"]] = [regions[bc["region"]]["zone"]]
    raw.pop("resolved_entity_groups")
    raw["source"].pop("integral_scale", None)
    graph = compile_case_graph(raw, discovered_zones=inventory(spec), connectivity=connectivity)
    if point:
        graph["spec"]["study_point"] = point
    if graph["spec"] != spec:
        raise BindingError("inconsistent_frozen_graph")
    graph["spec_sha256"] = anchor["spec_sha256"]
    return graph


def verify_graph_inputs(store, spec):
    root = store.run_dir
    if root.parent.name == "runs":
        root = root.parent.parent
    paths = {}

    def visit(value):
        if isinstance(value, list):
            for child in value:
                visit(child)
        if isinstance(value, dict):
            for prefix in ("", "data_"):
                if prefix + "rel_path" in value and prefix + "sha256" in value:
                    rel = value[prefix + "rel_path"]
                    path = resolve_confined_path(rel, [root], must_exist=True)
                    if not path.is_relative_to(root / "inputs") or sha256_file(path) != value[prefix + "sha256"]:
                        raise BindingError("source_integrity_mismatch")
                    paths[rel] = path
            for child in value.values():
                visit(child)

    visit(spec)
    return paths


@dataclass(frozen=True)
class _GraphIntent:
    limits: MappingProxyType
    schema_version: int = 4
    execution: str = "case_graph"


class Fluent242Adapter:
    """Wrap an owned connected backend. The public transaction consumes only anchored IR."""

    def __init__(self, backend, store: RunStore, *, api_tree=None):
        self.backend = backend
        self.store = store
        self.backend_status = backend.backend_status
        self.backend_name = backend.backend_name
        self.simulated = self.backend_status == "simulated"
        self.tree = api_tree
        self.worker = None
        self.receipt = {}

    @property
    def connected(self):
        return self.backend.connected

    def execution_identity(self):
        return self.backend.execution_identity()

    def transaction(self, patch, *, preview_sha256=None, idempotency_key=None, progress_lease=None,
                    worker=None, job_probe=None):
        from ..profile import PROFILES_ROOT, _profile_payload

        store = self.store
        self.worker = worker
        self.graph = frozen_graph(store)
        spec = self.spec = self.graph["spec"]
        source = spec["source"]
        load = patch == {"load_source": True}
        if (not load and patch != {"solve_spec": True}) or next(iter(patch.values())) is not True:
            raise BindingError("unsupported_route")
        selected = None
        original = spec
        warm = None
        if original.get("study_point", {}).get("parent_id"):
            from omp_platform.studies.study import warm_source
            warm = warm_source(store, original)
            parent_path, parent_source = warm
            source = dict(parent_source, rel_path=str(parent_path))
            if source["kind"] == "case_data":
                source["data_rel_path"] = str(parent_path.with_name("final.dat.h5"))
            self.spec = spec = dict(original, source=source)
        elif spec.get("mesh_intent") and spec.get("execution"):
            from omp_platform.meshing.binding import verified_mesh_receipt
            selected = verified_mesh_receipt(store, original)
            mesh, receipt = selected
            source = dict(source, kind="case", sha256=receipt["mesh_sha256"], coord_unit="m")
            self.spec = spec = dict(original, source=source)
        if not spec["confirmed"] or spec.get("udf_extensions") or source["kind"] == "cad" or (spec.get("mesh_intent") and not selected and not warm):
            raise BindingError("unsupported_or_unconfirmed_graph")
        if self.simulated and not self.connected and preview_sha256 is not None:
            raise BindingError("live_solver_required")
        if not self.connected and (preview_sha256 is not None or (not self.simulated and not job_probe)):
            raise BindingError("not_connected")
        if not warm and source["kind"] == "case_data" and store.run_dir.parent.name == "runs":
            from omp_platform.post.cff_pair import validate_pair
            try:
                validate_pair(store.run_dir.parent.parent / source["rel_path"],
                              store.run_dir.parent.parent / source["data_rel_path"], spec)
            except (OSError, ValueError, KeyError) as exc:
                raise BindingError("restart_mismatch", str(exc)) from exc
        limits = spec["resources"]
        if self.connected and self.backend.dimension != source["dimension"]:
            raise BindingError("session_config_mismatch")
        def bound_paths():
            paths = verify_graph_inputs(store, original)
            if warm:
                if warm_source(store, original) != warm or sha256_file(parent_path) != source["sha256"]:
                    raise BindingError("stale_preview")
                paths[source["rel_path"]] = parent_path
                if source["kind"] == "case_data":
                    paths[source["data_rel_path"]] = parent_path.with_name("final.dat.h5")
            return paths

        self.paths = bound_paths()
        if selected:
            self.paths[source["rel_path"]] = mesh
        if self.simulated:
            check_files = None
        else:
            from omp_platform.jobs.supervision import verify_launch_inputs
            check_files = verify_launch_inputs(store, store.verify_spec_snapshot_integrity())
        context = dict(preview_version=PREVIEW_VERSION, required_actions=["solve"],
                       inputs_sha256=store.verify_spec_snapshot_integrity().get("input_manifest_sha256"),
                       mutation_tier=self.graph["mutation_tier"])
        if selected:
            context.update(mesh_tx=receipt["tx_id"], mesh_sha256=source["sha256"])

        if load:
            from omp_platform.jobs.supervision import resource_limits
            budget = MappingProxyType(resource_limits(spec))
            plan = CompiledTransactionPlan(_GraphIntent(budget), patch,
                                           [PatchOp("load_" + source["kind"], 0, source)],
                                           dict(source_sha256=source["sha256"]),
                                           dict(overall_verdict=MECHANICAL_MAX_VERDICT.value), {})
        else:
            if not self.simulated:
                physics = spec["physics"]
                if physics["multiphase"]["model"] == "vof":
                    validate_native_vof(spec)
                if physics["multiphase"]["model"] not in ("off", "vof") or physics["dpm"]["enabled"]:
                    raise BindingError("advanced_physics_unavailable")
                if physics["species"].get("chemkin_ref"):
                    raise BindingError("chemkin_import_unavailable")
            if not spec.get("execution"):
                raise BindingError("missing_execution")
            stages = spec["execution"]["stages"]
            for index, stage in enumerate(stages, 1):
                transient = spec["physics"]["flow"]["time_mode"] == "transient" and not (
                    index == 1 and spec["execution"]["steady_pressure"])
                if any((key in stage) != transient for key in ("steps", "time_step_s")):
                    raise BindingError("invalid_stage")
            from omp_platform.tx import compile_transaction_plan
            plan = compile_transaction_plan(spec, patch, registered_source=str(self.paths[source["rel_path"]]))

        def verified_profile():
            from omp_platform.tx.binding import bind_profile
            return bind_profile(store, self.backend, job_probe, lambda: None, spec, plan, False)

        if not load:
            from omp_platform.tx.permissions import required_solve_actions, stage_qualifications
            context["required_stage_qualifications"] = stage_qualifications(spec)
            context["required_actions"] = required_solve_actions(spec, delivery=bool(job_probe))
        if self.simulated:
            self.host_fingerprint = self.backend.host_fingerprint
        elif job_probe:
            profile = verified_profile()
            self.host_fingerprint = _profile_payload(build_id=profile["capabilities"]["build_id"])["host_fingerprint"]
            context.update(profile)
            if "qualification_grant" in profile and "qualify" not in context["required_actions"]:
                context["required_actions"].append("qualify")
        else:
            identity = self.execution_identity()
            if identity["cores"] > limits["cores"] or identity["product_version"] != "24.2.0":
                raise BindingError("session_config_mismatch")
            self.host_fingerprint = _profile_payload(build_id=identity["build_id"])["host_fingerprint"]
            context.update(session={k: identity[k] for k in ("dimension", "cores", "mode")},
                           capabilities=identity)
        context["host_fingerprint"] = self.host_fingerprint
        if spec["native_settings_ops"]:
            try:
                self.tree = current_tree(self.tree or PROFILES_ROOT / self.host_fingerprint / "api_tree.v2.json")
                if self.tree.host_fingerprint != self.host_fingerprint or not self.tree._lock_digest:
                    raise ValueError("api_tree_required_for_tier2")
                validate_ops(spec["native_settings_ops"], self.tree)
            except (ValueError, OSError) as error:
                raise BindingError("api_tree_required_for_tier2", str(error)) from error
            context.update(tree_sha256=self.tree._digest, profile_sha256=self.tree._lock_digest,
                           required_actions=sorted(set(context["required_actions"]) | {"solve", "qualify"}))
        digest = store.get_kv("spec_snapshot_sha256")
        anchor_path = resolve_confined_path("input/spec-snapshot.json", [store.run_dir], must_exist=True)

        def recheck():
            if check_files:
                check_files()
            paths = bound_paths()
            if selected:
                if verified_mesh_receipt(store, original) != selected:
                    raise BindingError("stale_preview")
                paths[source["rel_path"]] = mesh
            if sha256_file(anchor_path) != digest or paths != self.paths:
                raise BindingError("stale_preview")
            if spec["native_settings_ops"]:
                current_tree(self.tree)

        def owns(ledger, backend, layer, candidate):
            return ledger is store and backend is self and layer == "solve" and candidate is binding

        def verify():
            recheck()
            if job_probe and not self.simulated and verified_profile() != profile:
                raise BindingError("stale_preview")
            if store.get_kv("spec_snapshot_sha256") != digest:
                raise BindingError("stale_preview")

        self.binding = binding = ExecutionBinding(plan, json.dumps(context), recheck, verify, owns)
        executor = SagaExecutor(store, self, binding=binding, progress_lease=progress_lease)
        if preview_sha256 is None:
            return executor.dry_run(layer="solve", plan=plan)
        if not idempotency_key:
            raise BindingError("missing_idempotency_key")
        return executor.execute(layer="solve", plan=plan, preview_sha256=preview_sha256,
                                idempotency_key=idempotency_key, worker=worker)

    def source_checkpoint(self, label, *, check):
        if not self.simulated:
            root = self.store.run_dir
            if self.backend._ensure_work_dir().resolve() != resolve_confined_path("_fluent_cwd", [root]):
                raise ValueError("session_directory_mismatch")
        return self.backend.source_checkpoint(label, check=check)

    def checkpoint(self, label):
        return self.backend.checkpoint(label)

    def rollback(self, checkpoint_ref, *, check):
        return self.backend.rollback(checkpoint_ref, check=check)

    def readback(self, keys):
        if not self.connected:
            raise ValueError("missing_live_session")
        if set(keys) <= {"urf_pressure", "urf_momentum", "solution_available"}:
            return self.backend.readback(keys)
        return deepcopy(self.receipt)

    def apply_plan(self, plan, check):
        check()
        if plan.normalized_patch.keys() == {"recovery"}:
            return self.backend.apply_plan(plan, check)
        self.store.set_v4_metadata(ir_schema_version=4, mutation_tier=self.graph["mutation_tier"],
                                   host_fingerprint=self.host_fingerprint)
        self.driver = self.backend if self.simulated else _Native(self.backend, self.host_fingerprint)
        source = self.spec["source"]
        self.receipt = self.driver.load_graph(self.spec, self.paths, check)
        if source["kind"] == "case_data":
            data_digest = sha256_file(self.paths[source["data_rel_path"]])
            if data_digest != source["data_sha256"]:
                raise BindingError("source_integrity_mismatch")
            self.receipt["data_sha256"] = data_digest
        self.receipt["boundary_zones"] = {
            bc["zone"]: self.receipt["zones"][bc["zone"]] for bc in self.spec["expanded_boundaries"].values()
        }
        if self.receipt["zones"] != inventory(self.spec):
            raise ValueError(f"zone_inventory_mismatch:{self.receipt['zones'].items() ^ inventory(self.spec).items()}")
        factor = {"m": 1., "mm": .001, "in": .0254}[source["coord_unit"]]
        for key in ("bbox_raw", "bbox_m"):
            lo, hi = self.receipt[key]
            if len(lo) != source["dimension"] or any(not math.isfinite(v) for v in lo + hi) or any(
                    a >= b for a, b in zip(lo, hi, strict=True)):
                raise ValueError("invalid_bbox")
        for raw, scaled in zip(self.receipt["bbox_raw"], self.receipt["bbox_m"], strict=True):
            if any(not math.isclose(a * factor, b, rel_tol=2e-6) for a, b in zip(raw, scaled, strict=True)):
                raise ValueError("coordinate_scale_readback_mismatch")
        self.receipt.update(source_sha256=sha256_file(self.paths[source["rel_path"]]),
                            coord_unit=source["coord_unit"], mutation_tier=self.graph["mutation_tier"],
                            host_fingerprint=self.host_fingerprint, simulated=self.simulated)


    def solve_plan(self, plan, control):
        if not self.simulated and control.host.get("build_id") != self.execution_identity()["build_id"]:
            raise ValueError("Fluent build or health changed")
        self.apply_plan(plan, control)
        driver = self.driver
        spec = self.spec
        if not self.simulated and self.worker:
            worker = self.worker
            driver.publish = lambda row: self.store.heartbeat(worker, observation=row)
        settings = driver.settings_for(spec)
        if spec["execution"]["steady_pressure"]:
            if spec["native_settings_ops"] or spec["source"]["kind"] == "case_data":
                raise ValueError("unsupported_staged_transition")
            initial = deepcopy(spec)
            initial["physics"]["flow"]["time_mode"] = "steady"
            for role, ref in spec["execution"]["steady_pressure"].items():
                initial["expanded_boundaries"][role]["values"]["gauge_pressure_pa"] = ref
            settings = driver.settings_for(initial)
        resume = control.resume
        if resume is not None:
            control()
            restored = self.rollback(resume["resume_ref"], check=control)
            if (restored.get("verified") is not True
                    or restored.get("checkpoint_ref") != resume["resume_ref"]):
                raise ValueError("unverified_segment_restore")
            control()
            if driver.zones() != inventory(spec):
                raise ValueError("restored_zone_inventory_mismatch")
            evidence = deepcopy(resume["methods"])
            _verify(driver, settings)
            if spec["native_settings_ops"]:
                current_tree(self.tree)
                verify_tier2_cold_reload(driver, evidence)
            control.restored()
        elif spec["native_settings_ops"]:
            evidence = apply_tier2_with_guards(_TierChannel(driver), settings, spec["native_settings_ops"], self.tree,
                                               store=self.store)
        else:
            driver.apply_tier1(settings)
            evidence = dict(tier1_readback=_verify(driver, settings))
        if resume is None and spec["source"]["kind"] != "case_data":
            initialized = self.backend.initialize(method=spec["execution"]["initialization"], check=control)
            if initialized.get("initialized") is not True:
                raise ValueError("initialization_failed")
            if not self.simulated and spec["physics"]["multiphase"]["model"] == "vof":
                driver.patch_layer(self.receipt["bbox_m"], control)
        stages = deepcopy(resume["stages"]) if resume is not None else []
        start = resume["stage"] if resume is not None else 0
        if start != len(stages) or not 0 <= start < len(spec["execution"]["stages"]):
            raise ValueError("invalid_resume_stage")
        for index in range(start, len(spec["execution"]["stages"])):
            stage = spec["execution"]["stages"][index]
            control.configure(index)
            if index == 1 and spec["execution"]["steady_pressure"]:
                settings = driver.settings_for(spec)
                driver.apply_tier1(settings)
                evidence["transient_readback"] = _verify(driver, settings)
            if stage.get("monitor"):
                from ..backends.monitored import monitored_stage
                from omp_platform.jobs.convergence import monitor_settings
                if self.simulated:
                    raise ValueError("measured_monitor_requires_solver")
                setup = monitor_settings(spec, index)
                _apply_residual_criteria(driver.session.settings.solution, setup["residual_criteria"], control)
                control.configured(index, evidence, stages)
                stages.append(monitored_stage(driver.session, setup, index, control, evidence, stages,
                                              driver=driver, verify=lambda: _verify(driver, settings)))
            else:
                stages.append(driver.advance(stage, control))
        for stage in stages:
            for sample in stage.get("samples", []):
                sample["audit"] = audit_v4_conservation(self.graph, sample["balances"])
                if sample["audit"]["overall_verdict"] != MECHANICAL_MAX_VERDICT.value:
                    raise ValueError("transient_balance_failed:" + str(sample))
        directory = control.final_directory()
        control()
        cas, dat = self.backend.save_case_data(directory)
        hashes = dict(cas_sha256=sha256_file(cas), dat_sha256=sha256_file(dat))
        control()
        cold = driver.reopen(cas, dat, control)
        if not all(cold.get(k) is True for k in ("reloaded", "finite_ok")):
            raise ValueError("cold_reload_unverified")
        if spec["native_settings_ops"]:
            current_tree(self.tree)
            cold.update(verify_tier2_cold_reload(driver, evidence))
        else:
            cold.update(tier1_readback=_verify(driver, settings))
        if not self.simulated and spec["physics"]["multiphase"]["model"] == "vof":
            cold["phase_inventory"] = driver.phase_inventory(control)
            driver.vof_balances = phase_balances(stages, cold["phase_inventory"])
        observations, balances = driver.sample(self.graph, control)
        if spec["execution"]["stages"][-1].get("monitor"):
            from ..backends.monitored import monitor_fluxes
            self.receipt["monitor_fluxes"] = monitor_fluxes(
                driver, setup, balances, setup["extra_reports"], control)
            evidence["measurements"] = observations
        if any(observations.get(name) is None for name in spec["observations"]):
            raise ValueError("missing_observation")
        self.receipt.update(**hashes, setup_verified=True, stages_verified=len(stages),
                            stages=stages, methods=evidence, reload_receipt=cold,
                            finite_ok=True, reloaded=True, final_verified=True,
                            observations=observations, fluxes=balances,
                            conservation=audit_v4_conservation(self.graph, balances))
        return self.receipt


def _verify(driver, settings):
    actual = {k: driver.read(k) for k in settings}
    if isinstance(driver, _Native):
        components = driver.spec["physics"]["species"]["components"]
        if components:
            from ..backends.shared_physics import _mixture_species_names
            setup = driver.session.settings.setup
            mixture = setup.materials.mixture[setup.models.species.model.material.get_state()]
            if _mixture_species_names(mixture) != components:
                raise ValueError("mixture_species_order_mismatch")
    from .tier2_apply import _same
    if not _same(settings, actual):
        raise ValueError("tier1_readback_mismatch:" + ",".join(k for k in settings if not _same(settings[k], actual[k])))
    return actual



class _TierChannel:
    """Tier 2 checkpoint compensation never replaces the outer Saga's source rollback."""

    def __init__(self, driver):
        self.host_fingerprint = driver.host_fingerprint
        self.apply_tier1 = driver.apply_tier1
        self.read = driver.read
        self.write = driver.write
        self.rollback = driver.rollback_graph


class _Native:
    publish = None

    def __init__(self, backend, host):
        self.backend = backend
        self.host_fingerprint = host

    @property
    def session(self):
        return self.backend._require_session()

    def load_graph(self, spec, paths, check):
        from ..backends.meshing import capture_mesh_check, native_bounds
        from omp_platform.post.cff_pair import validate_pair

        self.spec, self.paths, self.check = spec, paths, check
        self.series = {}
        self.planes = {}
        src = spec["source"]
        path = paths[src["rel_path"]]
        dimension = src["dimension"]
        if src["kind"] == "case_data":
            validate_pair(path, paths[src["data_rel_path"]], inspect_regions=True)
        check()
        getattr(self.session.settings.file, "read_" + src["kind"])(file_name=str(path))
        if src["kind"] == "case_data" and self.session.application_runtime.is_solution_data_available() is not True:
            raise ValueError("missing_restart_data")
        self.directory = Path(self.backend._ensure_work_dir())

        self.directory = Path(mkdtemp(dir=self.directory))

        def bounds(label):
            check()
            transcript = self.directory / (label + ".trn")
            capture_mesh_check(self.session, transcript)
            return native_bounds(transcript.read_text(encoding="ascii", errors="replace"), dimension).tolist()

        raw = bounds("before")
        if src["coord_unit"] != "m":
            check()
            scale = {"mm": .001, "in": .0254}[src["coord_unit"]]
            self.session.settings.mesh.scale(**{a + "_scale": scale for a in "xyz"[:dimension]})
        scaled = bounds("after")
        for bc in spec["expanded_boundaries"].values():
            if bc.get("convert_from_kind") == "symmetry":
                group = self.session.settings.setup.boundary_conditions
                zone = bc["zone"]
                if zone not in group.symmetry.get_object_names():
                    raise ValueError("expected_symmetry")
                prior = set(group.axis.get_object_names())
                check()
                group.set_zone_type(zone_list=[zone], new_type="axis")
                added, = set(group.axis.get_object_names()) - prior
                if added != zone:
                    check()
                    group.axis[added].rename(zone)
        top = spec["topology"]
        self.contacts = {}
        self.empty_walls = set()
        self.periodic = {}
        if top["interfaces"] or top["periodic_pairs"] or len(top["regions"]) > 1:
            if top["mesh_interfaces_mode"] == "explicit" and src["kind"] == "mesh":
                for role, face in top["interfaces"].items():
                    if face["conformal"]:
                        continue
                    a, b = face["zones"]
                    check()
                    self.session.settings.setup.mesh_interfaces.create_manually(
                        name=role, zone_list_1=[a], zone_list_2=[b])
            self.check_topology("loaded")
        return dict(bbox_raw=raw, bbox_m=scaled, zones=self.zones(), contacts=self.contacts,
                    periodic=self.periodic.copy())

    def check_topology(self, label):
        import h5py
        from omp_platform.post.connectivity import zone_table, zone_ranges, nci_zones
        from omp_platform.post.contact import Contact, resolve_contacts

        top = self.spec["topology"]
        path = self.directory / (label + ".cas.h5")
        self.check()
        self.session.settings.file.write_case(file_name=str(path))
        with h5py.File(path, "r") as case:
            mesh = case["meshes/1"]
            cells = zone_table(mesh, "cells", ("id", "zoneType"))
            faces = zone_table(mesh, "faces", ("id", "zoneType", "c0", "c1", "shadowZoneId"))
            self.empty_walls = empty_nci_walls(faces)
            ids = {role: cells[r["zone"]]["id"] for role, r in top["regions"].items()}
            by_id = {row["id"]: name for name, row in faces.items()}
            spans = zone_ranges(mesh)
            contacts = []
            prepaired = {}
            self.internal = set()
            if top["periodic_pairs"]:
                modes = periodic_modes(case["settings/Thread Variables"].asstr()[:])
            for pair in top["periodic_pairs"].values():
                a, b = pair["zone"], pair["shadow_zone"]
                if b not in faces:
                    b = a + "-shadow"
                left, right = faces[a], faces[b]
                if (left["shadowZoneId"] != right["id"] or right["shadowZoneId"] != left["id"]
                        or {left["zoneType"], right["zoneType"]} != {8, 12}
                        or left["c0"] != right["c0"] or left["c0"] not in ids.values()):
                    raise ValueError("invalid_periodic_shadow")
                for name in (a, b):
                    # CFF may normalize a shadow's mesh name but retain its thread label.
                    thread, mode = modes[faces[name]["id"]]
                    aliases = {a} if name == a else {b, pair["shadow_zone"], a + "-shadow"}
                    if thread not in aliases or mode != pair["kind"]:
                        raise ValueError("periodic_type_mismatch:" + name)
                    self.periodic[name] = mode
            for role, face in top["interfaces"].items():
                a, *other = face["zones"]
                owner, peer = (ids[k] for k in face["regions"])
                if face["kind"] == "thermal-contact":
                    b = other[0] if other else by_id[faces[a]["shadowZoneId"]]
                    if not face["conformal"] and top["mesh_interfaces_mode"] == "prepaired-nci":
                        from omp_platform.post.connectivity import check_contact_pair
                        check_contact_pair(faces, a, b, owner, peer, nonconformal=True)
                        if spans[a][0].stop - spans[a][0].start != spans[b][0].stop - spans[b][0].start:
                            raise ValueError("contact_face_count_mismatch")
                        prepaired[role] = dict(a=a, b=b, connection="nonconformal")
                        continue
                    contacts.append(Contact(role, a, b, owner, peer,
                                            "conformal" if face["conformal"] else "nonconformal"))
                elif face["conformal"]:
                    if faces[a]["zoneType"] != 2 or {faces[a]["c0"], faces[a]["c1"]} != {owner, peer}:
                        raise ValueError("invalid_continuity")
                elif not nci_zones(mesh, spans) or any(
                        faces[z]["zoneType"] != 24 or faces[z]["c0"] != i
                        for z, i in zip(face["zones"], (owner, peer), strict=True)):
                    raise ValueError("invalid_nci")
            previous = self.contacts
            self.contacts, _ = resolve_contacts(mesh, faces, spans, contacts,
                self.spec["source"].get("reference_depth_m", 1.), expected={k: v for k, v in previous.items() if k not in prepaired} or None,
                allow_extra_nci=top["mesh_interfaces_mode"] == "prepaired-nci")
            self.contacts.update(prepaired)
            if previous and previous != self.contacts:
                raise ValueError("contact_reload_mismatch")
            self.internal = {c[side] for c in self.contacts.values() for side in ("a", "b")}
            for bc in self.spec["expanded_boundaries"].values():
                if bc.get("region") and faces[bc["zone"]]["c0"] != ids[bc["region"]]:
                    raise ValueError("boundary_owner_mismatch")

    def zones(self):
        setup = self.session.settings.setup
        zones = {}
        for kind in ("fluid", "solid"):
            zones.update(dict.fromkeys(getattr(setup.cell_zone_conditions, kind).get_object_names(), kind))
        for kind in ("wall", "axis", "symmetry", "velocity-inlet", "mass-flow-inlet", "pressure-inlet",
                     "pressure-outlet", "pressure-far-field", "outflow", "fan", "porous-jump"):
            group = getattr(setup.boundary_conditions, kind.replace("-", "_"))
            if group.is_active():
                zones.update(dict.fromkeys(group.get_object_names(), kind))
        for name in getattr(self, "internal", ()):
            zones.pop(name, None)
        for name in self.empty_walls:
            if zones.get(name) == "wall":
                del zones[name]
        top = self.spec["topology"]
        for face in top["interfaces"].values():
            zones.update(dict.fromkeys(face["zones"], "interface"))
        for pair in top["periodic_pairs"].values():
            zones[pair["zone"]] = "periodic"
            zones[pair["shadow_zone"]] = "periodic-shadow"
        return zones

    def settings_for(self, spec):
        self.addresses = {}
        result = {}
        from itertools import chain
        for address, value in chain(tier1_settings(spec), contact_settings(spec, self.contacts)):
            key = setting_name(address)
            if key in result and result[key] != value:
                raise ValueError("conflicting_tier1_values:" + key)
            result[key] = value
            self.addresses[key] = address
        if spec["physics"]["flow"]["solver"] == "none":
            self.addresses["solution.controls.equations"] = ("solution", "controls", "equations")
            result["solution.controls.equations"] = {"temperature": True}
        return result

    def _node(self, path, create=False):
        node = self.session.settings
        for token in self.addresses.get(path, path.split(".")):
            if isinstance(token, tuple):
                name, = token
                if name not in node.get_object_names():
                    if not create:
                        return None
                    self.check()
                    node.create(name)
                node = node[name]
            else:
                node = getattr(node, token)
                if not create and not node.is_active():
                    return None
        return node

    def read(self, path):
        if path == "setup.models.multiphase.surface_tension":
            import h5py
            from secrets import token_hex
            self.check()
            snapshot = self.directory / (token_hex(8)+".cas.h5")
            self.session.settings.file.write_case(file_name=str(snapshot))
            with h5py.File(snapshot, "r") as case:
                return read_csf(case["settings/Rampant Variables"].asstr()[0])
        if path in self.addresses and path.startswith("solution.controls.under_relaxation."):
            key = self.addresses[path][-1]
            return self.session.settings.solution.controls.under_relaxation.get_state()[key]
        node = self._node(path)
        if node is None:
            if path not in self.addresses:
                raise ValueError("inactive_native_setting")
            return {"active": False}
        state = node.get_state()
        if (path in self.addresses and path.endswith((".porous_zone.viscous_resistance",
                                                      ".porous_zone.inertial_resistance"))
                and self.spec["source"]["dimension"] == 2 and isinstance(state, list) and len(state) == 3
                and state[2] == {"option": "value", "value": 0.} and type(state[2]["value"]) in (float, int)):
            return state[:2]
        if path in self.addresses and path.endswith(".turbulence_specification"):
            for token in ("hydraulic", "viscosity"):
                if "intensity" in state.lower() and token in state.lower():
                    return token
        if path == "solution.methods.discretization_scheme" and path in self.addresses:
            keys = self.spec["execution"]["discretization"]
            if not keys.keys() <= state.keys():
                raise ValueError("unavailable_discretization_field")
            return {k: state[k] for k in keys}
        if path == "solution.controls.equations" and path in self.addresses and "temperature" in state:
            return {k: v for k, v in state.items() if v or k == "temperature"}
        return state

    def write(self, path, value):
        self.check()
        if path == "setup.models.multiphase.surface_tension":
            menu = self.session.tui.define.phases.set_domain_properties.interaction_domain.forces.surface_tension
            menu.sfc_tension_coeff("yes", "constant", value)
            self.check()
            menu.sfc_modeling("yes")
            return
        if self.spec["source"]["kind"] == "case_data" and path in self.addresses:
            transitions = self.spec["source"].get("allowed_transitions", [])
            if path == "setup.general.solver.time":
                allowed = "steady_to_transient" in transitions and value.startswith("unsteady")
            elif path.startswith(("setup.boundary_conditions.", "setup.named_expressions.")):
                allowed = "bc_expression_update" in transitions and isinstance(value, str)
            else:
                allowed = "model_upgrade" in transitions
            if not allowed:
                raise ValueError("undeclared_restart_transition:" + path)
        if path in self.addresses and path.startswith("solution.controls.under_relaxation."):
            key = self.addresses[path][-1]
            group = self.session.settings.solution.controls.under_relaxation
            if key not in group.get_state():
                raise ValueError("inactive_relaxation_key:" + key)
            group.set_state({key: value})
            return
        node = self._node(path, create=True)
        if path == "solution.controls.equations" and path in self.addresses:
            value = {k: k == "temperature" for k in node.get_state()}
            if "temperature" not in value:
                raise ValueError("missing_temperature_equation")
        if path in self.addresses and path.endswith(".turbulence_specification"):
            value, = [v for v in node.allowed_values() if "intensity" in v.lower() and value in v.lower()]
        if path in self.addresses and ".sources.terms." in path and node.get_size() != len(value):
            node.resize(size=len(value))
            self.check()
        node.set_state(value)

    def apply_tier1(self, frozen):
        for rel_path, path in self.paths.items():
            if rel_path.lower().endswith(".prof"):
                self.check()
                self.session.settings.file.read_profile(file_name=str(path))
        for mat in self.spec["materials"].values():
            for law in mat["properties"].values():
                if law["kind"] == "fluent-database" and mat["kind"] != "mixture":
                    group = getattr(self.session.settings.setup.materials, mat["kind"])
                    if law["name"] not in group.get_object_names():
                        self.check()
                        self.session.settings.setup.materials.database.copy_by_name(
                            type=mat["kind"], name=law["name"])
                    if law["name"] not in group.get_object_names():
                        raise ValueError("database_material_unverified")
        for key, value in frozen.items():
            try:
                if self.read(key) != value:
                    self.write(key, value)
            except Exception as exc:
                raise ValueError(f"tier1_setting_failed:{key}:{type(exc).__name__}") from exc

        if self.spec["physics"]["thermal"]["viscous_heating"]:
            from ..backends.shared_physics import energy_options
            energy_options(self.session.settings.setup.models, guard=self.check)

    def rollback_graph(self):
        # Reload the measured input checkpoint. The outer Saga separately restores
        # the session which preceded source import (including an empty session).
        self.load_graph(self.spec, self.paths, self.check)
        return True

    def patch_layer(self, bounds, control):
        layer = self.spec["physics"]["multiphase"]["layer"]
        axis = "xyz".index(layer["axis"])
        lo, hi = bounds
        if not lo[axis] < layer["level_m"] < hi[axis]:
            raise ValueError("vof_level_outside_domain")
        import numpy as np
        zones = [r["zone"] for r in self.spec["topology"]["regions"].values()]
        fields = self.session.fields.solution_variable_data
        control()
        centers = fields.get_data("SV_CENTROID", zones)
        if any(not np.isfinite(centers[z]).all() for z in zones):
            raise ValueError("invalid_centroids")
        values = {z: (centers[z].reshape(-1, 3)[:, axis] < layer["level_m"]).astype(np.float64)
                  for z in zones}
        for domain, data in (("phase-2", values), ("phase-1", {z: 1-a for z, a in values.items()})):
            control()
            fields.set_data("SV_VOF", data, domain)
            control()
            actual = fields.get_data("SV_VOF", zones, domain)
            if not all(np.array_equal(actual[z], data[z]) for z in zones):
                raise ValueError("phase_patch_mismatch")

    def phase_inventory(self, control):
        import numpy as np
        zones = [r["zone"] for r in self.spec["topology"]["regions"].values()]
        fields = self.session.fields.solution_variable_data
        control()
        volumes = fields.get_data("SV_VOLUME", zones)
        fractions = [fields.get_data("SV_VOF", zones, d) for d in ("phase-1", "phase-2")]
        v = np.concatenate([volumes[z] for z in zones])
        alpha = np.asarray([np.concatenate([a[z] for z in zones]) for a in fractions])
        if (not v.size or not np.isfinite(v).all() or v.min() <= 0 or alpha.shape != (2, v.size)
                or not np.isfinite(alpha).all() or alpha.min() < -1e-9 or alpha.max() > 1+1e-9
                or np.max(np.abs(alpha.sum(axis=0)-1)) > 1e-8):
            raise ValueError("invalid_vof_field")
        names = self.spec["physics"]["multiphase"]["phases"]
        mass = {k: float(a @ v)*self.spec["materials"][k]["properties"]["density"]["value"]
                for k, a in zip(names, alpha, strict=True)}
        return dict(time_s=self.session.rp_vars("flow-time"), cells=int(v.size), volume_m3=float(v.sum()),
                    mass_kg=mass, minimum=float(alpha[1].min()), maximum=float(alpha[1].max()))

    def advance(self, stage, control):
        from omp_platform.post.trn_parser import stage_result
        from secrets import token_hex

        calc = self.session.settings.solution.run_calculation
        control()
        if stage.get("residual_targets"):
            from ..backends.shared_boundaries import setting_node

            # Imported cases may disable all convergence checks. Activate the
            # criterion before touching its dependent equation selectors.
            solution = self.session.settings.solution
            criterion = solution.monitor.residual.options.criterion_type
            if criterion.get_state() == "none":
                setting_node(criterion, "absolute", control, "residual criterion")
            _apply_residual_criteria(solution, stage["residual_targets"], control)
        if "steps" in stage:
            dt, count = stage["time_step_s"], stage["steps"]
            before = self.session.rp_vars("flow-time")
            node = calc.transient_controls.time_step_size
            node.set_state(dt)
            if node.get_state() != dt:
                raise ValueError("time_step_mismatch")
            control()
            temporal = {k: v for k, v in self.spec["observations"].items() if v.get("temporal") or "monitor_tol" in v}
            if self.spec["physics"]["multiphase"]["model"] == "vof":
                trace = [self.phase_inventory(control)]
                if before == 0 and (trace[0]["minimum"] > 1e-8 or trace[0]["maximum"] < 1-1e-8):
                    raise ValueError("layer_not_initialized")
                for _ in range(count):
                    control()
                    calc.dual_time_iterate(time_step_count=1, max_iter_per_step=stage["iterations"])
                    trace.append(self.phase_inventory(control))
                    if not math.isclose(trace[-1]["time_s"]-trace[-2]["time_s"], dt, rel_tol=1e-7):
                        raise ValueError("vof_time_step_mismatch")
                return dict(mode="transient", steps=count, flow_time_s=trace[-1]["time_s"], phase_inventory=trace)
            if self.spec["execution"]["transient_order"] == 1:
                return self.first_order_steps(stage, temporal, control, before)
            regions = self.spec["topology"]["regions"].values()
            sliding = any(r.get("motion", {}).get("kind") == "sliding" for r in regions)
            trace = []
            if sliding:
                from ..backends.transient_runner import _inventory
                locations = dict(regions=[r["zone"] for r in regions if r["kind"] == "fluid"],
                                 physics=dict(energy=False))
                trace.append(dict(time_s=before, inventory=_inventory(self.session, locations, cross_check=True)))
            for _ in range(count if temporal or sliding else 1):
                control()
                calc.dual_time_iterate(time_step_count=1 if temporal or sliding else count,
                                       max_iter_per_step=stage["iterations"])
                if sliding:
                    control()
                    trace.append(dict(time_s=self.session.rp_vars("flow-time"),
                                      inventory=_inventory(self.session, locations, cross_check=True),
                                      mass=self.boundary_rates(control)["mass"]))
                for name, obs in temporal.items():
                    self.series.setdefault(name, []).append(dict(time_s=self.session.rp_vars("flow-time"),
                                                                 value=self.observe(obs, control)))
            after = self.session.rp_vars("flow-time")
            if not math.isclose(after - before, dt * count, rel_tol=1e-7):
                raise ValueError("elapsed_time_mismatch")
            result = dict(mode="transient", steps=count, flow_time_s=after)
            if sliding:
                result["sliding_inventory"] = trace
            return result

        def iterate(count):
            log = self.directory / (token_hex(6) + ".trn")
            with iteration_transcript(self.session, log, guard=control):
                control()
                calc.iterate(iter_count=count)
            return stage_result(log, count)

        total = stage["iterations"]
        chunk = stage.get("batch_iterations") or min(total, 100)
        if chunk >= total:
            return iterate(total)

        from omp_platform.convergence.criteria import residual_plan
        from omp_platform.convergence.diagnostics import TrendWindow

        trend = TrendWindow({"window": 3})
        batches, pathology = [], {}
        remaining = total
        while remaining:
            row = iterate(min(chunk, remaining))
            if batches and row["initial_iteration"] != batches[-1]["last"]["iter"]:
                raise ValueError("discontinuous_batch_history")
            remaining -= row["completed"]
            for name, warning in row["pathology"].items():
                merged = pathology.setdefault(name, dict(warning, count=0))
                merged["count"] += warning["count"]
            last = row["last"]
            values = last["values"]
            if batches and values.keys() != batches[-1]["last"]["values"].keys():
                raise ValueError("inconsistent_batch_residuals")
            limits, _ = residual_plan(values, stage.get("residual_targets", {}), [])
            ratios = {key: value / limits[key] for key, value in values.items()}
            converged = row["stop"] == "converged"
            row.update(iteration=last["iter"], residuals=values, residual_ratio=max(ratios.values()),
                       decision="converged" if converged else "continue",
                       reasons=[] if remaining or converged else ["iteration_limit"],
                       diagnosis=trend.observe(last["iter"], ratios, {}))
            batches.append(row)
            if self.publish:
                self.publish(dict(row, tx_id=control.tx_id))
            if converged:
                break
        return dict(completed=total - remaining, initial_iteration=batches[0]["initial_iteration"],
                    last=row["last"], stop=row["stop"], pathology=pathology, batches=batches)

    def first_order_steps(self, stage, temporal, control, start):
        from secrets import token_hex
        from ..backends.transient_runner import _inventory
        from omp_platform.post.trn_parser import parse_transient_trn
        from omp_platform.convergence.criteria import validate_step_residuals

        flow = self.spec["topology"]["regions"].values()
        if any(r["kind"] != "fluid" or r.get("motion") for r in flow):
            raise ValueError("fixed_fluid_inventory_required")
        settings = dict(regions=[r["zone"] for r in flow],
                        physics=dict(energy=self.spec["physics"]["thermal"]["enabled"]))
        dt, maximum = stage["time_step_s"], stage["iterations"]
        calc = self.session.settings.solution.run_calculation
        initial = previous = _inventory(self.session, settings)
        last = None
        samples = []
        for i in range(stage["steps"]):
            control()
            log = self.directory / (token_hex(6) + ".trn")
            with iteration_transcript(self.session, log, guard=control):
                control()
                calc.dual_time_iterate(time_step_count=1, max_iter_per_step=maximum)
            parsed = parse_transient_trn(log, max_iter_per_step=maximum, previous_residuals=last)
            if (parsed["fatal_signals"] or parsed["divergence_flags"] or parsed["iteration_evidence_errors"]
                    or parsed["non_finite_row_count"] or not parsed["all_steps_converged"]):
                raise ValueError("invalid_transient_step:" + str(i + 1))
            step, = parsed["steps"]
            last = parsed["last_coupled_residuals"]
            validate_step_residuals(step, stage["residual_targets"])
            now = self.session.rp_vars("flow-time")
            if (not math.isclose(now, start + dt * (i + 1), rel_tol=1e-9)
                    or not math.isclose(step["flow_time_s"], now, rel_tol=1e-5)):
                raise ValueError("elapsed_time_mismatch")
            current = _inventory(self.session, settings)
            self.storage = {}
            for clause, field in (("mass", "mass_kg"), ("energy", "energy_j")):
                if clause == "mass" or settings["physics"]["energy"]:
                    self.storage[clause] = (current[field] - previous[field]) / dt
            previous = current
            for name, obs in temporal.items():
                self.series.setdefault(name, []).append(dict(time_s=now, value=self.observe(obs, control)))
            balances = self.boundary_rates(control)
            samples.append(dict(time_s=now, inventory=current, balances=balances, iterations=step["inner_iterations"]))
        return dict(mode="transient", steps=len(samples), flow_time_s=now, initial_inventory=initial, samples=samples,
                    completed=sum(s["iterations"] for s in samples))

    def reopen(self, cas, dat, control):
        from omp_platform.post.cff_pair import validate_pair

        pair = validate_pair(cas, dat, inspect_regions=True)
        identity = self.backend.execution_identity()
        old = self.session
        control()
        exit_result = self.backend.close_session(wait=30)
        if exit_result["exited"] is not True:
            raise ValueError("solver_exit_unverified")
        control()
        from omp_platform.store._external import cold_reload_scope
        with cold_reload_scope(control.current_tx()):
            self.backend.connect()
        if self.session is old or self.backend.execution_identity() != identity:
            raise ValueError("cold_session_mismatch")
        control()
        self.session.settings.file.read_case_data(file_name=str(cas))
        if self.spec["physics"]["thermal"]["viscous_heating"]:
            from ..backends.shared_physics import energy_options
            energy_options(self.session.settings.setup.models, guard=None)
        if hasattr(self, "internal"):
            self.check_topology("reopened")
        if self.session.application_runtime.is_solution_data_available() is not True or self.zones() != inventory(self.spec):
            raise ValueError("cold_solution_unverified")
        return dict(reloaded=True, finite_ok=True, pair=pair, prior_exited=exit_result["exited"],
                    periodic=self.periodic.copy())

    def report(self, group, kind, zones, control, field=None):
        from secrets import token_hex
        reports = self.session.settings.solution.report_definitions
        collection = getattr(reports, group)
        name = "omp_" + token_hex(6)
        control()
        node = collection.create(name)
        try:
            node.report_type.set_state(kind)
            if field:
                node.field.set_state(field)
            attr = {"surface": "surface_names", "flux": "boundaries", "volume": "cell_zones"}[group]
            getattr(node, attr).set_state(zones)
            if kind == "volume-integral" and (node.report_type.get_state() != kind
                    or node.field.get_state() != field or node.cell_zones.get_state() != zones):
                raise ValueError("volume_integral_readback_mismatch")
            control()
            values = report_values(reports, [name])
            return report_scalar(values, name, kind, self.spec["sources"])
        finally:
            control.check_owner()
            collection.delete(name)

    def source_rates(self, clause, control):
        volumes, rates = {}, {}
        for role, source in self.spec["sources"].items():
            if source["kind"] != clause:
                continue
            region = source["region"]
            zone = self.spec["topology"]["regions"][region]["zone"]
            value = source["value"]
            if isinstance(value, dict) and value.get("kind") == "expression":
                try:
                    # SP0 registers named expressions as fields in the expr: namespace.
                    rate = self.report("volume", "volume-integral", [zone], control, "expr:" + value["name"])
                    if type(rate) not in (float, int) or not math.isfinite(rate):
                        raise ValueError("invalid_expression_integral")
                except RunStoreError:
                    raise
                except (ValueError, KeyError, AttributeError, RuntimeError) as exc:
                    raise ValueError("expression_source_integration_unsupported:" + role) from exc
                rates[role] = rate
            else:
                if region not in volumes:
                    volumes[region] = self.report("volume", "volume-zonevol", [zone], control)
                rates.update(integrated_sources({role: source}, clause, volumes))
        return rates

    def boundary_rates(self, control):
        spec = self.spec
        balances = {}
        for clause in ("mass", "energy"):
            if (clause == "energy" and not spec["physics"]["thermal"]["enabled"]
                    or clause == "mass" and spec["physics"]["flow"]["solver"] == "none"):
                continue
            rates = {}
            for role, bc in spec["expanded_boundaries"].items():
                if bc["kind"] in ("axis", "symmetry", "fan", "porous-jump"):
                    continue
                if clause == "mass" and bc["kind"] == "wall":
                    continue
                group, kind = ("surface", "surface-massflowrate") if clause == "mass" else ("flux", "flux-heattransfer")
                rates[role] = self.report(group, kind, [bc["zone"]], control)
            balances[clause] = dict(fluxes=rates)
            if sources := self.source_rates(clause, control):
                balances[clause]["sources"] = sources
            elif clause == "mass" and not rates and spec["physics"]["flow"]["time_mode"] != "transient":
                balances[clause]["closed_domain"] = True
            if hasattr(self, "storage"):
                balances[clause]["storage"] = self.storage[clause]
                balances[clause + "-storage"] = deepcopy(balances[clause])
        return balances

    def sample(self, graph, control):
        spec = graph["spec"]
        balances, observations = self.boundary_rates(control), {}
        if hasattr(self, "vof_balances"):
            balances.update(self.vof_balances)
        chemistry = spec["physics"]["species"]
        if not chemistry["components"] and any(s["kind"] == "species" for s in spec["sources"].values()):
            raise ValueError("species_source_requires_components")
        if chemistry["components"]:
            component_rates = {}
            for role, rate in balances["mass"]["fluxes"].items():
                zone = spec["expanded_boundaries"][role]["zone"]
                y = {name: self.report("surface", "surface-massavg", [zone], control, name)
                     for name in chemistry["components"]}
                if min(y.values()) < 0 or max(y.values()) > 1 or abs(math.fsum(y.values()) - 1.) > 1e-6:
                    raise ValueError("invalid_species_readback")
                component_rates[role] = {name: rate * fraction for name, fraction in y.items()}
            balances["species_fluxes"] = component_rates
            species_rates = self.source_rates("species", control)
            if "element-balance" in graph["conservation_clauses"]:
                composition = chemistry["element_mass_fractions"]
                balances["element-balance"] = {
                    element: dict(fluxes={role: math.fsum(values[name] * fraction[element]
                                                          for name, fraction in composition.items() if element in fraction)
                                          for role, values in component_rates.items()})
                    for element in sorted({atom for fractions in composition.values() for atom in fractions})
                }
            else:
                balances["species-mass"] = {
                    name: dict(fluxes={role: values[name] for role, values in component_rates.items()})
                    for name in chemistry["components"]
                }
            for role, rate in species_rates.items():
                component = spec["sources"][role]["species"]
                if "element-balance" in graph["conservation_clauses"]:
                    for element, row in balances["element-balance"].items():
                        fraction = composition[component].get(element, 0.)
                        row.setdefault("sources", {})[role] = rate * fraction
                else:
                    balances["species-mass"][component].setdefault("sources", {})[role] = rate
        if self.contacts:
            balances["interface-heat-balance"] = {
                role: {side: self.report("flux", "flux-heattransfer", [pair[side]], control) for side in ("a", "b")}
                for role, pair in self.contacts.items()}
        for op in graph["plan"]:
            if not op.startswith("observe:"):
                continue
            name = op.removeprefix("observe:")
            obs = spec["observations"][name]
            value = self.observe(obs, control)
            if name in self.series:
                value = temporal_observation(obs, self.series[name], value)
            observations[name] = value
        return observations, balances

    def observe(self, obs, control):
        spec = self.spec
        target = obs["target"]
        if "reference_target" in obs:
            base = {k: v for k, v in obs.items() if k != "reference_target"}
            a = self.observe(base, control)
            b = self.observe(dict(base, target=obs["reference_target"]), control)
            return reference_difference(a, b)
        if target["kind"] == "plane":
            from secrets import token_hex
            from ..backends.shared_boundaries import choice_node, setting_node

            axes = [i for i, v in enumerate(target["normal"]) if v != 0]
            index = axes[0] if len(axes) == 1 else None
            origin = target["origin_m"]
            normal = [v / math.hypot(*target["normal"]) for v in target["normal"]]
            key = (index, origin[index]) if index is not None else (tuple(origin), tuple(normal))
            planes = self.session.settings.results.surfaces.plane_surface
            if key not in self.planes:
                control()
                name = "omp_plane_" + token_hex(6)
                planes.create(name)
                self.planes[key] = name
                guard = control
            else:
                guard = None
            plane = planes[self.planes[key]]
            if index is None:
                choice_node(plane.method, "point-and-normal", guard, "plane.method")
                setting_node(plane.point, origin, guard, "plane.point")
                setting_node(plane.normal, normal, guard, "plane.normal")
            else:
                choice_node(plane.method, ("yz-plane", "zx-plane", "xy-plane")[index], guard, "plane.method")
                setting_node(getattr(plane, "xyz"[index]), origin[index], guard, "plane.position")
            zones = [self.planes[key]]
        role = target.get("role")
        volume = target["kind"] == "region"
        if volume:
            zones = [spec["topology"]["regions"][role]["zone"]]
        elif target["kind"] == "entity_group":
            zones = spec["resolved_entity_groups"][role]["resolved_zones"]
        elif target["kind"] == "interface":
            zones = ([self.contacts[role][side] for side in ("a", "b")] if role in self.contacts else
                     spec["topology"]["interfaces"][role]["zones"])
        elif target["kind"] == "boundary":
            zones = [spec["expanded_boundaries"][role]["zone"]]
        elif target["kind"] != "plane":
            raise ValueError("unsupported_observation_target")
        if obs["reduction"] in ("force-coefficient", "moment-coefficient"):
            from secrets import token_hex
            from ..backends.measurements import configure_force_measurement, compute_reports

            moment = obs["reduction"] == "moment-coefficient"
            quantity = "moment_coefficient" if moment else obs["field"]["name"]
            if not moment and quantity not in ("drag_coefficient", "lift_coefficient"):
                quantity = "drag_coefficient"
            dim = spec["source"]["dimension"]
            direction = [v / math.hypot(*obs["direction"]) for v in obs["direction"]]
            if not moment and any(direction[dim:]):
                raise ValueError("out_of_plane_force")

            def force(selected):
                name = "omp_force_" + token_hex(6)
                entry = dict(quantity=quantity, zones=selected, force_vector=direction[:dim])
                if moment:
                    entry.update(moment_center_m=obs["moment_center_m"], moment_axis=direction)
                meta = configure_force_measurement(self.session, name, entry, guard=control)
                try:
                    control()
                    return compute_reports(self.session, [name])[name] * spec["source"].get("integral_scale", 1.)
                finally:
                    control.check_owner()
                    getattr(self.session.settings.solution.report_definitions, meta["group"]).delete(name)

            return {z: force([z]) for z in zones} if obs["per_zone"] else force(zones)
        group = "volume" if volume else "surface"
        reduction = obs["reduction"]
        kind = {"area-average": "areaavg", "volume-average": "average", "mass-average": "massavg",
                "min": "min" if volume else "facetmin", "max": "max" if volume else "facetmax",
                "integral": "integral", "flux": "massflowrate"}[reduction]
        field = obs["field"]["name"]
        field = {"pressure_pa": "pressure", "temperature_k": "temperature",
                 "velocity_magnitude_m_s": "velocity-magnitude", "y_plus": "y-plus",
                 "wall_shear_pa": "wall-shear", "turbulent_kinetic_energy_m2_s2": "turb-kinetic-energy",
                 "density_kg_m3": "density"}.get(field, field)
        measure = group + "-" + kind
        if reduction == "integral" and field in ("mass_flow_kg_s", "heat_rate_w"):
            measure = "surface-massflowrate"
            reduction = "flux"
        if reduction == "flux":
            if field in ("heat", "heat-rate", "heat_rate_w"):
                group, measure = "flux", "flux-heattransfer"
            elif field not in ("mass", "mass-flow-rate", "mass_flow_kg_s"):
                raise ValueError("unsupported_flux_field")
            field = None

        def sample(selected):
            value = self.report(group, measure, selected, control, field)
            if reduction in ("flux", "integral"):
                value *= spec["source"].get("integral_scale", 1.)
            return value

        return {z: sample([z]) for z in zones} if obs["per_zone"] else sample(zones)


def setting_name(address):
    return ".".join("[" + json.dumps(t[0]) + "]" if isinstance(t, tuple) else t for t in address)


def read_csf(text):
    flags = re.findall(r"\(sfc-modeling\? \. (#[tf])\)", text)
    if flags == ["#f"]:
        return False
    values = re.findall(r"\(sfc-tension-coeff \(phase-2 phase-1 \(constant \. ([^() ]+)\)\)\)", text)
    if flags != ["#t"] or "(sfc-model-type . 0)" not in text or len(values) != 1:
        raise ValueError("csf_readback_unavailable")
    return float(values[0])


def validate_native_vof(spec):
    """Qualified SP0 subset: binary, closed, fixed-volume, isothermal and source-free."""
    physics = spec["physics"]
    mp = physics["multiphase"]
    if mp["interactions"]:
        pair = mp["interactions"][0]
        if (len(mp["interactions"]) != 1 or pair["kind"] != "csf"
                or [pair["primary"], pair["secondary"]] != mp["phases"]
                or set(pair["parameters"]) != {"coefficient_n_m"} or pair["parameters"]["coefficient_n_m"] <= 0):
            raise BindingError("unsupported_vof_interaction")
    if (not mp.get("layer") or len(mp["phases"]) != 2
            or physics["flow"]["time_mode"] != "transient" or physics["flow"]["solver"] != "pressure-based"
            or physics["thermal"]["enabled"] or physics["species"]["enabled"] or spec["sources"]
            or spec["source"]["kind"] != "mesh" or spec["source"]["dimension"] != 3
            or not spec.get("execution") or spec["execution"].get("steady_pressure") or spec["native_settings_ops"]
            or any(stage.get("monitor") for stage in spec["execution"]["stages"])
            or any(b["kind"] != "wall" for b in spec["expanded_boundaries"].values())
            or any(r["kind"] != "fluid" or r.get("motion") or r.get("porous")
                   or r["material"] != mp["phases"][0] for r in spec["topology"]["regions"].values())
            or any(o.get("temporal") or "monitor_tol" in o for o in spec["observations"].values())
            or any(spec["materials"][m]["properties"].get("density", {}).get("kind") != "constant"
                   for m in mp["phases"])):
        raise BindingError("unsupported_vof_configuration")


def phase_balances(stages, cold):
    first = stages[0]["phase_inventory"][0]
    last = stages[-1]["phase_inventory"][-1]
    dt = cold["time_s"]-first["time_s"]
    if (dt <= 0 or cold["time_s"] != last["time_s"] or cold["cells"] != last["cells"] or
            cold["mass_kg"].keys() != last["mass_kg"].keys() or len(cold["mass_kg"]) != 2 or
            not math.isclose(cold["volume_m3"], last["volume_m3"], rel_tol=1e-10) or
            not all(math.isclose(cold["mass_kg"][m], v, rel_tol=1e-9) for m, v in last["mass_kg"].items())):
        raise ValueError("cold_phase_drift")
    rates = {m: (cold["mass_kg"][m]-v)/dt for m, v in first["mass_kg"].items()}
    total = dict(storage=math.fsum(rates.values()), fluxes={})
    return {"mass": total, "mass-storage": total,
            **{"phase-mass:"+m: dict(storage=r, fluxes={}) for m, r in rates.items()}}


def tier1_settings(spec):
    """Only fixed selectors traverse Settings. User names are collection keys."""
    physics = spec["physics"]
    flow = physics["flow"]
    solver = ("setup", "general", "solver")
    models = ("setup", "models")
    operating = ("setup", "general", "operating_conditions")
    if flow["solver"] != "none":
        yield solver + ("type",), flow["solver"]
        yield operating + ("operating_pressure",), flow["operating_pressure_pa"]
        model = physics["turbulence"]
        yield models + ("viscous", "model"), {
            "sst-k-omega": "k-omega", "k-epsilon-realizable": "k-epsilon", "rsm": "reynolds-stress",
            "des": "detached-eddy-simulation", "sbes": "k-omega"
        }.get(model, "large-eddy-simulation" if model.startswith("les-") else model)
        if model.startswith("les-"):
            yield models + ("viscous", "subgrid_scale_model"), {
                "les-wale": "wale", "les-smagorinsky": "smagorinsky-lilly", "les-wmles": "wmles"}[model]
        if model == "sbes":
            yield models + ("viscous", "hybrid_rans_les"), True
            yield models + ("viscous", "sbes_options", "hybrid_model"), "sbes"
        if flow.get("gravity_m_s2"):
            yield operating + ("gravity", "enable"), True
            yield operating + ("gravity", "components"), flow["gravity_m_s2"]
        if model == "sst-k-omega":
            yield models + ("viscous", "k_omega_model"), "sst"
        if model == "k-epsilon-realizable":
            yield models + ("viscous", "k_epsilon_model"), "realizable"
        sp = physics["species"]
        yield models + ("species", "model", "option"), "species-transport" if sp["enabled"] else "off"
        if sp["enabled"] and sp["surface_reactions"]:
            yield models + ("species", "reactions", "enable_wall_surface"), True
        if sp["enabled"] and sp["reactions"] != "off":
            yield models + ("species", "reactions", "enable_volumetric_reactions"), True
            for mat in spec["materials"].values():
                if mat["kind"] == "mixture":
                    for law in mat["properties"].values():
                        if law["kind"] == "fluent-database":
                            yield models + ("species", "model", "material"), law["name"]
            yield models + ("species", "turb_chem_interaction_model"), sp["reactions"]
    execution = spec.get("execution", {})
    unsteady = "unsteady-1st-order" if execution.get("transient_order") == 1 else "unsteady-2nd-order"
    yield solver + ("time",), "steady" if flow["time_mode"] == "steady" else unsteady
    if execution.get("pseudo_time_method") and flow["time_mode"] == "steady":
        yield ("solution", "methods", "p_v_coupling", "flow_scheme"), execution["coupling"]
        yield ("solution", "methods", "pseudo_time_method", "formulation", "coupled_solver"), "off"
    if coupling := spec.get("execution", {}).get("coupling"):
        yield ("solution", "methods", "p_v_coupling", "flow_scheme"), coupling
    src = spec["source"]
    if src["dimension"] == 2:
        yield solver + ("two_dim_space",), src["two_dim_space"]
        if src["two_dim_space"] == "planar":
            yield ("setup", "reference_values", "depth"), src["reference_depth_m"]
    yield models + ("energy", "enabled"), physics["thermal"]["enabled"]

    if physics["radiation"] != "off":
        yield models + ("radiation", "model"), {"do": "discrete-ordinates"}.get(
            physics["radiation"], physics["radiation"])
    for key, value in spec.get("reference_values", {}).items():
        yield ("setup", "reference_values", key.split("_")[0]), value
    for name, expr in spec["named_expressions"].items():
        yield ("setup", "named_expressions", (name,), "definition"), expr["expression"]
    for name, mat in spec["materials"].items():
        if mat["kind"] == "mixture":
            names = {law["name"] for law in mat["properties"].values() if law["kind"] == "fluent-database"}
            if names:
                name, = names
        root = ("setup", "materials", mat["kind"], (name,))
        for key, law in mat["properties"].items():
            if law["kind"] == "fluent-database":
                continue
            prop = {"density": "density", "density_kg_m3": "density", "viscosity": "viscosity",
                    "viscosity_pa_s": "viscosity", "conductivity": "thermal_conductivity",
                    "thermal_conductivity_w_m_k": "thermal_conductivity", "specific_heat_j_kg_k": "specific_heat",
                    "thermal_conductivity": "thermal_conductivity", "specific_heat": "specific_heat",
                    "cp": "specific_heat", "molecular_weight": "molecular_weight"}[key]
            if not physics["thermal"]["enabled"] and prop in ("specific_heat", "thermal_conductivity"):
                continue
            node = root + (prop,)
            kind = law["kind"]
            yield node + ("option",), kind
            if kind == "constant":
                yield node + ("value",), scalar(law["value"], prop)
            elif kind == "expression":
                yield node + ("expression",), law["name"]
            elif kind in ("ideal-gas", "incompressible-ideal-gas"):
                if "molecular_weight_kg_kmol" in law:
                    yield root + ("molecular_weight", "option"), "constant"
                    yield root + ("molecular_weight", "value"), law["molecular_weight_kg_kmol"]
            elif kind == "boussinesq":
                yield node + ("value",), law["reference_density_kg_m3"]
                yield root + ("therm_exp_coeff", "option"), "constant"
                yield root + ("therm_exp_coeff", "value"), law["thermal_expansion_1_k"]
                yield operating + ("operating_temperature",), law["operating_temperature_k"]
            elif kind == "piecewise-linear":
                yield node + ("piecewise_linear", "data_points"), [
                    dict(item=p["temperature_k"], value=p["value"]) for p in law["points"]]
            elif kind == "sutherland":
                sub = node + ("sutherland",)
                yield sub + ("option",), "three-coefficient-method"
                yield sub + ("reference_viscosity",), law["reference_viscosity_pa_s"]
                yield sub + ("reference_temperature",), law["reference_temperature_k"]
                yield sub + ("effective_temperature",), law["sutherland_temperature_k"]
            else:
                raise ValueError("unsupported_property_law:" + kind)
    vof = physics["multiphase"]["model"] == "vof"
    if vof:
        yield models + ("multiphase", "models"), "vof"
        yield models + ("multiphase", "number_of_phases"), 2
        for i, phase in enumerate(physics["multiphase"]["phases"], 1):
            yield models + ("species", "model", "phase_material", (f"phase-{i}",)), phase
        if physics["multiphase"]["interactions"]:
            pair, = physics["multiphase"]["interactions"]
            yield models + ("multiphase", "surface_tension"), pair["parameters"]["coefficient_n_m"]
    for region in spec["topology"]["regions"].values():
        cell = ("setup", "cell_zone_conditions", region["kind"], (region["zone"],))
        material = spec["materials"][region["material"]]
        database = {p["name"] for p in material["properties"].values() if p["kind"] == "fluent-database"}
        if database and (len(database) != 1 or (len(material["properties"]) != 1 and material["kind"] != "mixture")):
            raise ValueError("ambiguous_database_material")
        name = next(iter(database), region["material"])
        if material["kind"] == "mixture":
            yield models + ("species", "model", "material"), name
        if vof:
            continue
        yield cell + ("general", "material"), name
        if porous := region.get("porous"):
            node = cell + ("porous_zone",)
            yield node + ("porous",), True
            if porous["laminar_zone"]:
                yield cell + ("general", "laminar"), True
            for attr, field in (("viscous_resistance", "viscous_resistance_m2"),
                                ("inertial_resistance", "inertial_resistance_m")):
                yield node + (attr,), [dict(option="value", value=scalar(x, attr))
                                       for x in porous[field][:src["dimension"]]]
            axes = porous["principal_axes"]
            for index, axis in enumerate(axes[:2], 1):
                yield node + (f"direction_{index}_vector",), axis
            if len(axes) == 3:
                a, b, c = axes
                if any(not math.isclose(a[i-2]*b[i-1]-a[i-1]*b[i-2], c[i], abs_tol=1e-8) for i in range(3)):
                    raise ValueError("inconsistent_porous_axes")
            if porous["thermal_non_equilibrium"]:
                yield node + ("non_equib_thermal",), True
        if motion := region.get("motion"):
            mrf = motion["kind"] == "mrf"
            node = cell + (("reference_frame" if mrf else "mesh_motion"),)
            yield node + (("frame_motion" if mrf else "enable"),), True
            if "angular_speed_rad_s" in motion:
                yield node + ("mrf_omega" if mrf else "mgrid_omega", "value"), motion["angular_speed_rad_s"]
            prefix = "reference_frame_" if mrf else "moving_mesh_"
            for field, suffix in (("axis", "axis_direction"), ("origin_m", "axis_origin"),
                                  ("velocity_m_s", "velocity")):
                if field in motion:
                    vector = motion[field]
                    if mrf or motion["kind"] == "sliding":
                        vector = [dict(option="value", value=x) for x in vector]
                    yield node + (prefix + suffix,), vector
    terms = {}
    for source in spec["sources"].values():
        region = spec["topology"]["regions"][source["region"]]
        cell = ("setup", "cell_zone_conditions", region["kind"], (region["zone"],), "sources")
        yield cell + ("enable",), True
        values = source["value"] if isinstance(source["value"], list) else [source["value"]]
        for axis, value in enumerate(values):
            field = source.get("species", source["kind"])
            if field == "momentum":
                field = "xyz"[axis] + "-momentum"
            unit_field = "species" if source["kind"] == "species" else field
            terms.setdefault(cell + ("terms", (field,)), []).append(dict(option="value", value=scalar(value, unit_field)))
    yield from terms.items()
    relaxation_keys = {"momentum": "mom", "body_force": "body-force", "turb_viscosity": "turb-viscosity",
                       "vof": "mp", "radiation": physics["radiation"]}
    for key, value in (execution.get("under_relaxation") or {}).items():
        native = relaxation_keys.get(key, key.removeprefix("species_"))
        yield ("solution", "controls", "under_relaxation", native), value
    if execution.get("discretization"):
        yield ("solution", "methods", "discretization_scheme"), execution["discretization"]
    for pair in spec["topology"]["periodic_pairs"].values():
        node = ("setup", "boundary_conditions", "periodic", (pair["zone"],), "periodic")
        for field, attr in (("translation_m", "shift_component"), ("angle_deg", "per_angle"),
                            ("axis", "axis_direction"), ("origin_m", "axis_origin")):
            if field in pair:
                yield node + (attr,), pair[field]
    for bc in spec["expanded_boundaries"].values():
        node = ("setup", "boundary_conditions", bc["kind"].replace("-", "_"), (bc["zone"],))
        yield from boundary_settings(node, bc, physics["thermal"]["enabled"])
        if "mass_fractions" in bc:
            fractions = "backflow_species_mass_fraction" if bc["kind"] == "pressure-outlet" else "species_mass_fraction"
            for component in physics["species"]["components"][:-1]:
                yield node + ("species", fractions, (component,), "value"), bc["mass_fractions"][component]


def report_scalar(values, name, kind, sources):
    # SP0's heat Net includes the entire domain source even for a single wall.
    if kind == "flux-heattransfer" and any(s["kind"] == "energy" for s in sources.values()):
        name += "(without-sources)"
    value = values.get(name)
    if isinstance(value, (list, tuple)):
        value = value[0] if value else None
    if type(value) not in (int, float) or not math.isfinite(value):
        raise ValueError("missing_report_value:" + name)
    return value


def integrated_sources(sources, clause, volumes):
    """Integrate verified uniform SI densities at solver depth. The audit scales once."""
    rates = {}
    for role, source in sources.items():
        if source["kind"] != clause:
            continue
        volume = volumes[source["region"]]
        density = scalar(source["value"], clause)
        if (type(volume) not in (float, int) or volume <= 0 or type(density) not in (float, int)
                or not math.isfinite(volume * density)):
            raise ValueError("invalid_uniform_source:" + role)
        rates[role] = volume * density
    return rates


def scalar(value, field):
    if not isinstance(value, dict):
        return value
    if value.get("kind") == "expression":
        return value["name"]
    si = {"velocity": "m/s", "velocity_components": "m/s", "mass_flow_rate": "kg/s",
          "gauge_pressure": "Pa", "gauge_total_pressure": "Pa", "temperature": "K", "total_temperature": "K",
          "backflow_total_temperature": "K", "heat_flux": "W/m2", "thermal_conductivity": "W/m/K",
          "density": "kg/m3", "viscosity": "Pa*s", "specific_heat": "J/kg/K", "energy": "W/m3",
          "mass": "kg/m3/s", "species": "kg/m3/s", "hydraulic_diameter": "m", "free_stream_temp": "K",
          "heat_transfer_coeff": "W/m2/K", "pressure_jump": "Pa", "molecular_weight": "kg/kmol"}
    unit = si.get(field, "1")
    if value.get("kind") == "sinusoidal":
        angle = f'{math.tau * value["frequency_hz"]}[Hz]*t+({value["phase_rad"]})'
        suffix = "" if unit == "1" else f"*1.0[{unit}]"
        return f'({value["offset"]}+({value["amplitude"]})*sin({angle})){suffix}'
    given = value["unit"]
    if given == unit:
        return value["value"]
    if unit == "K" and given in ("C", "degC"):
        return value["value"] + 273.15
    if (given, unit) in (("kPa", "Pa"), ("mm", "m"), ("g/s", "kg/s")):
        return value["value"] * (1000. if given == "kPa" else .001)
    raise ValueError("unverified_unit:" + field)


def boundary_settings(node, bc, thermal):
    kind = bc["kind"]
    vector = bc.get("direction") in ("vector-components", "cylindrical-components")
    if kind == "velocity-inlet":
        yield node + ("momentum", "velocity_specification_method"), (
            "Components" if vector else "Magnitude, Normal to Boundary")
    if bc.get("direction") == "cylindrical-components":
        yield node + ("momentum", "coordinate_system"), "Cylindrical"
    if kind == "mass-flow-inlet":
        yield node + ("momentum", "mass_flow_specification"), "Mass Flow Rate"
    if kind == "wall" and thermal:
        modes = {"temperature": "Temperature", "temperature_k": "Temperature",
                 "heat_flux": "Heat Flux", "heat_flux_w_m2": "Heat Flux",
                 "heat_transfer_coefficient_w_m2_k": "Convection"}
        for key in bc["values"]:
            if key in modes:
                yield node + ("thermal", "thermal_condition"), modes[key]
    fields = {
        "velocity_m_s": "velocity", "mass_flow": "mass_flow_rate", "mass_flow_kg_s": "mass_flow_rate",
        "pressure": "gauge_total_pressure" if kind == "pressure-inlet" else "gauge_pressure",
        "gauge_pressure_pa": "gauge_pressure", "total_pressure_pa": "gauge_total_pressure",
        "temperature_k": "temperature", "heat_flux_w_m2": "heat_flux", "mach": "mach_number",
        "heat_transfer_coefficient_w_m2_k": "heat_transfer_coeff", "ambient_temperature_k": "free_stream_temp",
        "flow_rate_fraction": "flowrate_frac", "turbulence_intensity": "turbulent_intensity",
        "viscosity_ratio": "turbulent_viscosity_ratio", "hydraulic_diameter_m": "hydraulic_diameter",
        "permeability_m2": "alpha", "thickness_m": "dm", "inertial_resistance_m": "c2",
        "pressure_jump_pa": "pressure_jump"}
    if "turbulence_intensity" in bc["values"]:
        method = "hydraulic" if "hydraulic_diameter_m" in bc["values"] else "viscosity"
        yield node + ("turbulence", "turbulence_specification"), method
    for key, value in bc["values"].items():
        field = fields.get(key, key)
        if field == "wall_velocity_m_s" and kind == "wall":
            yield node + ("momentum", "wall_motion"), "Moving Wall"
            yield node + ("momentum", "components"), True
            field = "velocity_components"
        if field == "supersonic_initial_gauge_pressure":
            yield node + ("momentum", "supersonic_or_initial_gauge_pressure", "value"), value
            continue
        if field == "velocity" and vector:
            field = "velocity_components"
        if field in ("temperature", "heat_flux", "heat_transfer_coeff", "free_stream_temp"):
            if not thermal:
                raise ValueError("thermal_boundary_disabled")
            if field == "temperature":
                field = {"pressure-outlet": "backflow_total_temperature", "mass-flow-inlet": "total_temperature",
                         "pressure-inlet": "total_temperature"}.get(kind, field)
            path = ("thermal", field, "value")
        elif field in ("velocity", "mass_flow_rate", "gauge_total_pressure", "gauge_pressure", "mach_number"):
            path = ("momentum", field, "value")
        elif field in ("velocity_components", "flow_direction", "flowrate_frac"):
            path = ("momentum", field)
        elif field in ("turbulent_intensity", "turbulent_viscosity_ratio", "hydraulic_diameter"):
            prefix = "backflow_" if kind == "pressure-outlet" else ""
            path = ("turbulence", prefix + field)
        elif field in ("alpha", "dm", "c2"):
            path = ("porous_jump", field)
        elif field == "pressure_jump":
            path = ("pressure_jump_specification", field)
        elif field == "species_mass_fraction":
            path = ("species", field)
        else:
            raise ValueError("unsupported_boundary_value:" + key)
        if isinstance(value, list):
            yield node + path, [dict(option="value", value=scalar(v, field)) for v in value]
        elif isinstance(value, dict) and value.get("kind") == "profile":
            yield node + path[:-1] + ("option",), "profile"
            yield node + path[:-1] + ("profile_name",), Path(value["rel_path"]).stem
            yield node + path[:-1] + ("field_name",), value["field"]
        else:
            yield node + path, scalar(value, field)


def contact_settings(spec, contacts):
    for role, pair in contacts.items():
        face = spec["topology"]["interfaces"][role]
        wall = ("setup", "boundary_conditions", "wall")
        for side in ("a", "b"):
            yield wall + ((pair[side],), "thermal", "thermal_condition"), "Coupled"
        if "contact_resistance_m2_k_w" in face:
            yield wall + ((pair["a"],), "thermal", "contact_resistance", "value"), face["contact_resistance_m2_k_w"]
