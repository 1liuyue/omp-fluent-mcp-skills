"""Offline post-processing, streaming readers, and evidence report builders."""
from .cff_reader import (
    extract_wall_yplus_stats,
    load_cff_fields,
    read_cff_face_field_merged,
    read_cff_face_field_slices,
    read_cff_sv_y,
    reconstruct_cff_cell_centroids,
)
from .report import build_offline_report, check_report_sync
from .streaming import IncrementalTranscriptReader, finite_stats, sample_vector_rows
from .trn_parser import parse_fluent_trn, parse_transient_trn

__all__ = [
    "IncrementalTranscriptReader",
    "build_offline_report",
    "check_report_sync",
    "extract_wall_yplus_stats",
    "finite_stats",
    "load_cff_fields",
    "parse_fluent_trn",
    "parse_transient_trn",
    "read_cff_face_field_merged",
    "read_cff_face_field_slices",
    "read_cff_sv_y",
    "reconstruct_cff_cell_centroids",
    "sample_vector_rows",
]
