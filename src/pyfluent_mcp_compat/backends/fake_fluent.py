"""Deterministic offline fake Fluent backend with programmable fault injection for M0/CI."""
from __future__ import annotations

import copy
import json
from pathlib import Path
from typing import Any, Callable

from omp_platform.tx.case_spec_ir import CompiledTransactionPlan, is_finite_number, scan_non_finite
from omp_platform.tx.execution import SolveControl
from omp_platform.utils import sha256_file


class FakeFluentBackend:
    """In-memory Fluent solver stand-in supporting checkpoints, save/reload, and fault injection."""

    def __init__(
        self,
        *,
        initial_state: dict[str, Any] | None = None,
        fail_apply: bool = False,
        fail_readback: bool = False,
        tier2_mutates_tier1: bool = False,
        api_tree=None,
        cff_pair: tuple[bytes, bytes] | None = None,
        fail_rollback: bool = False,
    ) -> None:
        self.cff_pair = cff_pair
        self.connected = False
        self._initial_state = (
            copy.deepcopy(initial_state)
            if initial_state is not None
            else {"velocity_m_s": 1.0, "turbulence_model": "sst-k-omega", "iterations": 0}
        )
        self.state: dict[str, Any] = copy.deepcopy(self._initial_state)
        self._checkpoints: dict[str, dict[str, Any]] = {}
        self.fail_apply = fail_apply
        self.fail_readback = fail_readback
        self.tier2_mutates_tier1 = tier2_mutates_tier1
        self.api_tree = api_tree
        self.host_fingerprint = "f" * 64
        self.fail_rollback = fail_rollback

    @property
    def backend_name(self) -> str:
        return "fake-fluent-m0"

    @property
    def backend_status(self) -> str:
        return "simulated"

    def connect(self, *, dimension: int | None = None, processor_count: int | None = None,
                work_dir: Path | None = None) -> dict[str, Any]:
        self.dimension = dimension or 3
        self.connected = True
        return {"connected": True, "backend": "fake-fluent-m0", "version": "24.2-sp0-sim"}

    def execution_identity(self) -> dict[str, Any]:
        raise ValueError('live_solver_unavailable')

    def disconnect(self) -> dict[str, Any]:
        if self.connected:
            self._checkpoints.clear()
            self.state = copy.deepcopy(self._initial_state)
            self.connected = False
        return {"connected": False}

    def read_state(self) -> dict[str, Any]:
        if not self.connected:
            raise RuntimeError("not connected")
        return copy.deepcopy(self.state)

    def checkpoint(self, label: str) -> str:
        if not self.connected:
            raise RuntimeError("not connected")
        ref = f"ckpt-{label}"
        self._checkpoints[ref] = copy.deepcopy(self.state)
        return ref

    def source_checkpoint(self, label: str, *, check: Callable[[], None]) -> str:
        check()
        return self.checkpoint(label)

    def solve_plan(self, plan: CompiledTransactionPlan, control: SolveControl) -> dict:
        raise ValueError('A simulated backend cannot produce a verified steady-flow solution')

    def apply_plan(self, plan: CompiledTransactionPlan, check: Callable[[], None]) -> None:
        if not self.connected:
            raise RuntimeError("not connected")
        if self.fail_apply:
            raise RuntimeError("injected apply failure")
        op = plan.ops[0]
        if op.op_type in {"load_mesh", "load_case", "load_case_data"}:
            if len(plan.ops) != 1:
                raise ValueError('A solution schedule requires solve_plan')
            import h5py

            path = Path(op.params["source_path"])
            with h5py.File(path, "r") as hf:
                mesh = hf["meshes/1"]
                if mesh["nodes/coords/1"].shape[1] != self.dimension:
                    raise ValueError("Mesh dimension mismatch")
                cells = mesh["cells/zoneTopology/name"].asstr()[0].split(";")
                faces = mesh["faces/zoneTopology"]
                names = faces["name"].asstr()[0].split(";")
                kinds = {3: "wall", 5: "pressure-outlet", 7: "symmetry", 10: "velocity-inlet", 20: "mass-flow-inlet"}
                zones = {name: kinds[int(t)] for name, t in zip(names, faces["zoneType"], strict=True) if int(t) != 2}
            state = {"source_sha256": sha256_file(path), "cell_zones": sorted(cells),
                     "boundary_zones": zones, "source_kind": op.op_type.removeprefix("load_")}
            if op.op_type == 'load_case_data':
                from omp_platform.post.cff_pair import validate_pair
                data = path.with_name(path.name[:-7] + '.dat.h5')
                validate_pair(path, data, {**plan.spec_ir.extras, 'fluid': plan.spec_ir.extras['material_spec']})
                state.update(data_sha256=sha256_file(data), solution_available=True)
            check()
            self.state = state
            return
        for op in plan.ops:
            params = op.params
            if op.op_type == "set_relaxation":
                update = {params["name"]: params["value"]}
            elif op.op_type == "setup_energy":
                update = {"energy_enabled": params["enabled"]}
            elif op.op_type == "setup_turbulence":
                update = {"turbulence_model": params["model"]}
            elif op.op_type in {"set_velocity_inlet", "set_mass_flow_inlet", "set_wall_heat_flux"}:
                thermal = op.op_type == "set_wall_heat_flux" and "thermal_boundary" in plan.normalized_patch
                update = {**params, "thermal_boundary" if thermal else "boundary": op.boundary}
            elif op.op_type == "run_iterations":
                update = params
            else:
                raise ValueError(f"Unsupported operation: {op.op_type}")
            check()
            self.state.update(update)

    def readback(self, keys: list[str]) -> dict[str, Any]:
        if not self.connected:
            raise RuntimeError("not connected")
        if self.fail_readback:
            return {k: "__corrupted__" for k in keys}
        return {k: self.state.get(k) for k in keys}

    def rollback(self, checkpoint_ref: str, *, check: Callable[[], None]) -> dict[str, Any]:
        if checkpoint_ref not in self._checkpoints:
            return {"verified": False, "error": f"missing checkpoint {checkpoint_ref}"}
        check()
        if self.fail_rollback:
            raise RuntimeError("injected rollback failure")
        self.state = copy.deepcopy(self._checkpoints[checkpoint_ref])
        return {"verified": True, "checkpoint_ref": checkpoint_ref}

    def save_case_data(self, final_dir: Path) -> tuple[Path, Path]:
        if not self.connected:
            raise RuntimeError("not connected")
        final_dir.mkdir(parents=True, exist_ok=True)
        cas = final_dir / "final.cas.h5"
        dat = final_dir / "final.dat.h5"
        if "graph_settings" in self.state:
            if self.cff_pair is not None:
                # In-memory fixture injection only. Reports remain independent of CFF values.
                import h5py
                cas.write_bytes(self.cff_pair[0])
                dat.write_bytes(self.cff_pair[1])
                with h5py.File(cas, "r+") as case:
                    case.attrs["fake_state"] = json.dumps(self.state, allow_nan=False)
                with h5py.File(dat, "r+") as data:
                    data.attrs["fake_case"] = sha256_file(cas)
                    data.attrs["fake_reports"] = json.dumps(self.graph_fields, allow_nan=False)
                return cas, dat
            cas.write_text(json.dumps(self.state, allow_nan=False), encoding="utf-8")
            dat.write_text(json.dumps(dict(case=sha256_file(cas), fields=self.graph_fields),
                                      allow_nan=False), encoding="utf-8")
            return cas, dat
        cas.write_text(json.dumps({"kind": "fake-cas", "state": self.state}, indent=2) + "\n", encoding="utf-8")
        dat.write_text(
            json.dumps({"kind": "fake-dat", "fields": {"velocity_mean": self.state.get("velocity_m_s")}}, indent=2)
            + "\n",
            encoding="utf-8",
        )
        return cas, dat

    def switch_to_solver(self) -> dict[str, Any]:
        if not self.connected:
            raise RuntimeError("not connected")
        self.state["mode"] = "solver"
        return {"mode": "solver", "switched": True}

    def initialize(self, method: str = "hybrid", *, check: Callable[[], None]) -> dict[str, Any]:
        if not self.connected:
            raise RuntimeError("not connected")
        check()
        self.state["initialized"] = str(method).strip().lower()
        self.state["solution_available"] = True
        return {"initialized": True, "method": self.state["initialized"]}

    def interrupt(self) -> dict[str, Any]:
        if not self.connected:
            raise RuntimeError("not connected")
        self.state["interrupted"] = True
        return {"interrupted": True}

    def reload_case_data(self, cas_path: Path, dat_path: Path, *, check: Callable[[], None]) -> dict[str, Any]:
        if not self.connected:
            raise RuntimeError("not connected")
        cas_doc = json.loads(cas_path.read_text(encoding="utf-8"))
        dat_doc = json.loads(dat_path.read_text(encoding="utf-8"))
        state = cas_doc["state"]
        measured = dat_doc["fields"].get("velocity_mean")
        if (cas_doc.get('kind') != 'fake-cas' or dat_doc.get('kind') != 'fake-dat'
                or not is_finite_number(measured) or not is_finite_number(state.get('velocity_m_s'))
                or measured != state['velocity_m_s'] or scan_non_finite(state)):
            return {"reloaded": False, "finite_ok": False, "error": "invalid_simulated_pair"}
        check()
        self.state = state
        self.state["solution_available"] = True
        return {"reloaded": True, "fields": dat_doc["fields"], "finite_ok": True}

    def load_graph(self, spec, paths, check):
        """Read an independent JSON mesh fixture, including optional recorded samples."""
        check()
        source = spec["source"]
        fixture = json.loads(paths[source["rel_path"]].read_bytes())
        if fixture["kind"] != source["kind"] or fixture["dimension"] != self.dimension:
            raise ValueError("source_mismatch")
        if source["kind"] == "case_data":
            data = json.loads(paths[source["data_rel_path"]].read_bytes())
            if data["case"] != source["sha256"]:
                raise ValueError("restart_pair_mismatch")
            fixture["fields"] = data["fields"]
        self.graph_fields = fixture.get("fields", {})
        self.state = dict(graph_settings=fixture.get("settings", {}), iterations=fixture.get("iterations", 0),
                          flow_time_s=fixture.get("flow_time_s", 0.), zones=fixture["zones"])
        self.graph_checkpoint = copy.deepcopy(self.state)
        self.graph_check = check
        scale = {"m": 1., "mm": .001, "in": .0254}[source["coord_unit"]]
        raw = fixture["bbox_raw"]
        return dict(zones=fixture["zones"], bbox_raw=raw, bbox_m=[[v * scale for v in row] for row in raw])

    def rollback_graph(self):
        if self.fail_rollback:
            return False
        self.state = copy.deepcopy(self.graph_checkpoint)
        return True

    def settings_for(self, spec):
        from ..fluent242.adapter import setting_name, tier1_settings
        settings = {setting_name(key): value for key, value in tier1_settings(spec)}
        settings.update({"topology": spec["topology"], "boundaries": spec["expanded_boundaries"],
                         "physics": spec["physics"], "materials": spec["materials"], "sources": spec["sources"]})
        self.tier1_keys = settings.keys()
        return settings

    def read(self, path):
        if self.fail_readback:
            raise ValueError("injected readback failure")
        if path in self.tier1_keys and path not in self.state["graph_settings"]:
            return {"active": False}
        return copy.deepcopy(self.state["graph_settings"][path])

    def apply_tier1(self, frozen):
        self.graph_check()
        if self.fail_apply:
            raise RuntimeError("injected apply failure")
        self.state["graph_settings"].update(copy.deepcopy(frozen))

    def write(self, path, value):
        self.graph_check()
        self.state["graph_settings"][path] = copy.deepcopy(value)
        if self.tier2_mutates_tier1:
            key = "setup.models.energy.enabled"
            self.state["graph_settings"][key] = not self.read(key)

    def advance(self, stage, control):
        control()
        if "steps" in stage:
            self.state["flow_time_s"] += stage["steps"] * stage["time_step_s"]
            return dict(mode="transient", flow_time_s=self.state["flow_time_s"], steps=stage["steps"],
                        max_iterations_per_step=stage["iterations"])
        initial = self.state["iterations"]
        self.state["iterations"] += stage["iterations"]
        return dict(mode="steady", initial_iteration=initial, iterations=stage["iterations"],
                    final_iteration=self.state["iterations"])

    def reopen(self, cas, dat, control):
        control()
        self.state = {}
        self.graph_fields = {}
        if self.cff_pair is not None:
            import h5py
            with h5py.File(cas, "r") as case, h5py.File(dat, "r") as data:
                if data.attrs["fake_case"] != sha256_file(cas):
                    raise ValueError("simulated_pair_mismatch")
                self.state = json.loads(case.attrs["fake_state"])
                self.graph_fields = json.loads(data.attrs["fake_reports"])
        else:
            data = json.loads(dat.read_bytes())
            if data["case"] != sha256_file(cas):
                raise ValueError("simulated_pair_mismatch")
            self.state = json.loads(cas.read_bytes())
            self.graph_fields = data["fields"]
        if scan_non_finite(self.state) or scan_non_finite(self.graph_fields):
            raise ValueError("invalid_simulated_pair")
        return dict(reloaded=True, finite_ok=True, simulated=True)

    def sample(self, graph, control):
        control()
        samples = self.graph_fields.get("observations", {})
        observations = {k: samples.get(k) for k in graph["spec"]["observations"]}
        from omp_platform.post.postop import temporal_observation
        for name, obs in graph["spec"]["observations"].items():
            if obs.get("temporal") and name in self.graph_fields.get("series", {}):
                observations[name] = temporal_observation(obs, self.graph_fields["series"][name], observations[name])
        return observations, self.graph_fields.get("balances", {})
