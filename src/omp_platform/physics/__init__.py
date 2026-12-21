"""Fluid-mechanics scaling, wall y+, GCI sensitivity, and field-coverage verification kernels."""
from .scales import (
    audit_yplus,
    compare_field_coverage,
    compute_gci,
    evaluate_velocity_profile_validation,
    operating_scales,
)

__all__ = [
    "audit_yplus",
    "compare_field_coverage",
    "compute_gci",
    "evaluate_velocity_profile_validation",
    "operating_scales",
]
