"""Read-only STEP and IGES audits and safe ASCII cleaning helpers."""
from .iges_audit import audit_iges_file
from .step_audit import audit_step_file, clean_step_non_ascii
from .parametric_templates import (
    FreeCADProbe,
    probe_freecad_capability,
    RectangularDuct,
    CircularPipe,
    StepChannel,
    EnclosureWithObstacle,
    ConcentricCHT,
    Dimension,
    Port,
    Region,
    ParametricDomainPlan,
    compile_domain_plan,
    DraftResult,
    generate_geometry_draft,
)
from .dimension_audit import (
    audit_draft_dimensions,
    GeometryHandoff,
    handoff_promoted_geometry_to_mesh_intent,
)

__all__ = [
    "CircularPipe",
    "ConcentricCHT",
    "Dimension",
    "DraftResult",
    "EnclosureWithObstacle",
    "FreeCADProbe",
    "GeometryHandoff",
    "ParametricDomainPlan",
    "Port",
    "RectangularDuct",
    "Region",
    "StepChannel",
    "audit_draft_dimensions",
    "audit_iges_file",
    "audit_step_file",
    "clean_step_non_ascii",
    "compile_domain_plan",
    "generate_geometry_draft",
    "handoff_promoted_geometry_to_mesh_intent",
    "probe_freecad_capability",
]
