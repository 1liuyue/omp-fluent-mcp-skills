"""Compile a frozen CaseGraph execution schedule for the Saga preview and readback."""

from .ir_types import PatchOp


def compile_schedule(spec, patch, registered_source):
    from ..jobs.convergence import monitor_settings
    if patch["solve_spec"] is not True or not registered_source or not spec.get("execution"):
        raise ValueError("requires a bound solve source")
    stages = spec["execution"]["stages"]
    ops = [PatchOp("load_" + spec["source"]["kind"], 0, dict(spec["source"], source_path=registered_source))]
    for index, stage in enumerate(stages):
        if stage.get("monitor") or index == 0:
            conditions = {bc["zone"]: dict(bc["values"], kind=bc["kind"], mass_fractions=bc.get("mass_fractions", {}))
                          for bc in spec["expanded_boundaries"].values()}
            setup = monitor_settings(spec, index) if stage.get("monitor") else {"material": {}}
            setup["conditions"] = conditions
            setup["stage_index"] = index
            ops.append(PatchOp("verify_setup" if spec["source"]["kind"] == "case_data" else "configure_flow",
                               len(ops), setup))
        if not index:
            if spec["physics"]["species"]["enabled"]:
                ops.append(PatchOp("verify_species", len(ops), {"species": spec["physics"]["species"]["components"]}))
            ops.append(PatchOp("setup_numerics", len(ops), {"coupling": spec["execution"].get("coupling"),
                                                           "discretization": spec["execution"]["discretization"]}))
        if not index and spec["source"]["kind"] != "case_data":
            ops.append(PatchOp("initialize", len(ops), {"method": spec["execution"]["initialization"]}))
        ops.append(PatchOp("solve_stage", len(ops), stage))
    ops.append(PatchOp("save_verify", len(ops), {}))
    expected = dict(source_sha256=spec["source"]["sha256"], final_verified=True, stages_verified=len(stages),
                    boundary_zones={bc["zone"]: bc["kind"] for bc in spec["expanded_boundaries"].values()})
    if spec["source"]["kind"] == "case_data":
        expected["data_sha256"] = spec["source"]["data_sha256"]
    return ops, expected
