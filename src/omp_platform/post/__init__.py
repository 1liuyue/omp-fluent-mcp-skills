"""Offline post-processing, streaming readers, and evidence report builders."""
from .cff_reader import (
    extract_wall_yplus_stats,
    load_cff_fields,
    read_cff_face_field_merged,
    read_cff_face_field_slices,
    read_cff_sv_y,
    reconstruct_cff_cell_centroids,
)
from .diff import compare_runs
from .report import build_offline_report, check_report_sync
from .streaming import IncrementalTranscriptReader, finite_stats, sample_vector_rows
from .trn_parser import parse_fluent_trn, parse_transient_trn
from .postop import (
    temporal_observation,
    cross_check_observations,
    PostOp,
    reference_difference,
)
from .frontier_conservation import (
    Tolerance,
    audit_frontier_conservation,
)

__all__ = [
    "IncrementalTranscriptReader",
    "PostOp",
    "Tolerance",
    "audit_frontier_conservation",
    "build_offline_report",
    "check_report_sync",
    "compare_runs",
    "cross_check_observations",
    "extract_wall_yplus_stats",
    "finite_stats",
    "load_cff_fields",
    "parse_fluent_trn",
    "parse_transient_trn",
    "read_cff_face_field_merged",
    "read_cff_face_field_slices",
    "read_cff_sv_y",
    "reconstruct_cff_cell_centroids",
    "reference_difference",
    "sample_vector_rows",
    "temporal_observation",
]
