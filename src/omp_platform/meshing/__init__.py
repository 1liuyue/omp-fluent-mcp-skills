"""Read-only HDF5 mesh audit, MeshProfile quality gates, and 3 orthogonal meshing methods."""
from .h5_audit import (
    MESH_PROFILES,
    MeshProfile,
    audit_mesh_h5,
    evaluate_mesh_quality,
)
from .quality import measured_mesh_quality
from .methods import (
    MESHING_METHODS,
    MeshingMethodSpec,
    select_meshing_method,
    validate_mesh_unit_config,
)
from .intent_compiler import (
    MeshError,
    mesh_digest,
    MeshCompilePlan,
    preflight_native_ops,
    dispatch_native_ops,
    compile_mesh_intent,
    verify_post_meshing_readback,
)
from .gmsh_general import (
    Loop,
    Shell,
    GeneralMesh,
    generate_mesh,
)
from .adaptive_refine import (
    StopReason,
    RefinementError,
    YPlusTarget,
    GradientTarget,
    WallUpdate,
    LocalControl,
    RefinementPlan,
    Handoff,
    plan_adaptive_refinement,
    verify_refined_mesh_handoff,
)

__all__ = [
    "GeneralMesh",
    "GradientTarget",
    "Handoff",
    "LocalControl",
    "Loop",
    "MESHING_METHODS",
    "MESH_PROFILES",
    "MeshCompilePlan",
    "MeshError",
    "MeshProfile",
    "MeshingMethodSpec",
    "RefinementError",
    "RefinementPlan",
    "Shell",
    "StopReason",
    "WallUpdate",
    "YPlusTarget",
    "audit_mesh_h5",
    "compile_mesh_intent",
    "dispatch_native_ops",
    "evaluate_mesh_quality",
    "generate_mesh",
    "measured_mesh_quality",
    "mesh_digest",
    "plan_adaptive_refinement",
    "preflight_native_ops",
    "select_meshing_method",
    "validate_mesh_unit_config",
    "verify_post_meshing_readback",
    "verify_refined_mesh_handoff",
]
