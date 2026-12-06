"""Peripheral adapter facade — re-exports from focused adapter modules.

Implementations live in dedicated modules:
  - _adapter_base: shared child-process contract (marker, interpreter, errors)
  - adapter_dpf: offline DPF probe of a CFF case/data pair
  - adapter_workbench: headless Workbench status probe
  - adapter_plot: XY plot rendering with matplotlib Agg
  - adapter_viz: offline figure rendering via project viz worker

This module re-exports every public symbol so existing imports from
``peripheral_adapters`` continue to work unchanged.
"""
from ._adapter_base import (
    DPF_INTERPRETER_ENV,
    PLOT_INTERPRETER_ENV,
    RESULT_MARKER,
    ScriptRun,
    VIZ_INTERPRETER_ENV,
    VIZ_WORKER_ENV,
    WORKBENCH_INTERPRETER_ENV,
    parse_child_result,
    resolve_interpreter,
    run_child_script,
    run_script,
    viz_worker_path,
)
from .adapter_dpf import dpf_probe_results_tool
from .adapter_workbench import workbench_status_tool
from .adapter_plot import render_xy_plot_tool
from .adapter_viz import render_case_figure_tool

__all__ = [
    "DPF_INTERPRETER_ENV",
    "PLOT_INTERPRETER_ENV",
    "RESULT_MARKER",
    "ScriptRun",
    "VIZ_INTERPRETER_ENV",
    "VIZ_WORKER_ENV",
    "WORKBENCH_INTERPRETER_ENV",
    "dpf_probe_results_tool",
    "parse_child_result",
    "render_case_figure_tool",
    "render_xy_plot_tool",
    "resolve_interpreter",
    "run_child_script",
    "run_script",
    "viz_worker_path",
    "workbench_status_tool",
]
