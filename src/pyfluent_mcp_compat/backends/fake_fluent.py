"""Deterministic offline fake Fluent backend with programmable fault injection for M0/CI."""
from __future__ import annotations

import copy
import json
from pathlib import Path
from typing import Any

from omp_platform.store import sha256_file
from omp_platform.tx.case_spec_ir import CompiledTransactionPlan


class FakeFluentBackend:
    """In-memory Fluent solver stand-in supporting checkpoints, save/reload, and fault injection."""

    def __init__(
        self,
        *,
        initial_state: dict[str, Any] | None = None,
        fail_apply: bool = False,
        fail_readback: bool = False,
        fail_rollback: bool = False,
    ) -> None:
        self.connected = False
        self.state: dict[str, Any] = copy.deepcopy(
            initial_state
            if initial_state is not None
            else {"velocity_m_s": 1.0, "turbulence_model": "sst-k-omega", "iterations": 0}
        )
        self._checkpoints: dict[str, dict[str, Any]] = {}
        self.fail_apply = fail_apply
        self.fail_readback = fail_readback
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

    def disconnect(self) -> dict[str, Any]:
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

    def source_checkpoint(self, label: str) -> str:
        return self.checkpoint(label)

    def solve_plan(self, plan: CompiledTransactionPlan, authorize_step: Any) -> None:
        raise ValueError('A simulated backend cannot produce a verified steady-flow solution')

    def apply_plan(self, plan: CompiledTransactionPlan) -> None:
        if not self.connected:
            raise RuntimeError("not connected")
        if self.fail_apply:
            raise RuntimeError("injected apply failure")
        op = plan.ops[0]
        if op.op_type in {"load_mesh", "load_case", "load_case_data"}:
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
            self.state = {"source_sha256": sha256_file(path), "cell_zones": sorted(cells),
                          "boundary_zones": zones, "source_kind": op.op_type.removeprefix("load_")}
            if op.op_type == 'load_case_data':
                from omp_platform.post.cff_pair import validate_pair
                data = path.with_name(path.name[:-7] + '.dat.h5')
                validate_pair(path, data, {**plan.spec_ir.extras, 'fluid': plan.spec_ir.extras['material_spec']})
                self.state.update(data_sha256=sha256_file(data), solution_available=True)
        elif op.op_type == "set_relaxation":
            self.state[op.params["name"]] = op.params["value"]
        else:
            self.state.update(plan.normalized_patch)

    def readback(self, keys: list[str]) -> dict[str, Any]:
        if not self.connected:
            raise RuntimeError("not connected")
        if self.fail_readback:
            return {k: "__corrupted__" for k in keys}
        return {k: self.state.get(k) for k in keys}

    def rollback(self, checkpoint_ref: str) -> dict[str, Any]:
        if self.fail_rollback:
            raise RuntimeError("injected rollback failure")
        if checkpoint_ref not in self._checkpoints:
            return {"verified": False, "error": f"missing checkpoint {checkpoint_ref}"}
        self.state = copy.deepcopy(self._checkpoints[checkpoint_ref])
        return {"verified": True, "checkpoint_ref": checkpoint_ref}

    def save_case_data(self, final_dir: Path) -> tuple[Path, Path]:
        if not self.connected:
            raise RuntimeError("not connected")
        final_dir.mkdir(parents=True, exist_ok=True)
        cas = final_dir / "final.cas.h5"
        dat = final_dir / "final.dat.h5"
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

    def initialize(self, method: str = "hybrid") -> dict[str, Any]:
        if not self.connected:
            raise RuntimeError("not connected")
        self.state["initialized"] = str(method).strip().lower()
        self.state["solution_available"] = True
        return {"initialized": True, "method": self.state["initialized"]}

    def interrupt(self) -> dict[str, Any]:
        if not self.connected:
            raise RuntimeError("not connected")
        self.state["interrupted"] = True
        return {"interrupted": True}

    def reload_case_data(self, cas_path: Path, dat_path: Path) -> dict[str, Any]:
        if not self.connected:
            raise RuntimeError("not connected")
        cas_doc = json.loads(cas_path.read_text(encoding="utf-8"))
        dat_doc = json.loads(dat_path.read_text(encoding="utf-8"))
        self.state = copy.deepcopy(cas_doc["state"])
        self.state["solution_available"] = True
        return {"reloaded": True, "fields": dat_doc["fields"], "finite_ok": True}
