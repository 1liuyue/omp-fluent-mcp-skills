"""Outputs and figure manifest evidence checkers."""
from __future__ import annotations

from collections.abc import Callable
from typing import Any

from gate_table import INSPECTION_METHODS, OUTPUT_KINDS
from .numbers import _is_int, _is_number
from .reference_crosscheck import reproduce_receipt


FIGURE_KINDS = frozenset({"contour", "vector", "mesh", "stack", "xy", "composite", "animation"})


class OutputsCheck:
    """Validate outputs.json entries, figure metadata, inspection records, and receipts."""

    def __init__(
        self,
        *,
        add: Callable[[str, str, str], None],
        read_json: Callable[[str], Any],
        need_keys: Callable[[dict[str, Any], tuple[str, ...], str], None],
        need_str: Callable[..., str | None],
        need_bool: Callable[[dict[str, Any], str, str], bool | None],
        need_utc: Callable[[dict[str, Any], str, str], Any],
        strings: Callable[[Any, str, str], list[str]],
        relative_file: Callable[[Any, str, str], Any],
        check_source_ref: Callable[[Any, str, str], None],
    ) -> None:
        self.add = add
        self._read_json = read_json
        self._need_keys = need_keys
        self._need_str = need_str
        self._need_bool = need_bool
        self._need_utc = need_utc
        self._strings = strings
        self._relative_file = relative_file
        self._check_source_ref = check_source_ref

    def validate(
        self,
        *,
        contract_revision: int | None,
        metric_ids: set[str],
    ) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
        data = self._read_json("outputs.json")
        if not isinstance(data, dict):
            return [], []
        self._need_keys(data, ("contract_revision", "outputs", "figures"), "outputs.json")
        revision = data.get("contract_revision")
        if _is_int(revision) and contract_revision is not None and revision != contract_revision:
            self.add(
                "contract.revision",
                "outputs.json",
                f"contract_revision {revision} != run.json {contract_revision}",
            )
        outputs = data.get("outputs")
        if not isinstance(outputs, list):
            self.add("schema.type", "outputs.json", "'outputs' must be a list")
            outputs = []
        valid_outputs = [entry for entry in outputs if isinstance(entry, dict)]
        for index, entry in enumerate(outputs):
            item = f"outputs.json.outputs[{index}]"
            if not isinstance(entry, dict):
                self.add("schema.type", item, "output must be an object")
                continue
            self._need_keys(
                entry,
                ("path", "producer", "sources", "kind", "metric_ids", "units", "inspected"),
                item,
            )
            self._relative_file(entry.get("path"), item, "output path")
            self._need_str(entry, "producer", item)
            for raw in self._strings(entry.get("sources"), item, "sources"):
                self._check_source_ref(raw, item, "output source")
            kind = entry.get("kind")
            if kind == "figure":
                self.add(
                    "output.figure-kind",
                    item,
                    "a figure is registered in the outputs.json figures block, "
                    "not as outputs[].kind",
                )
            elif kind not in OUTPUT_KINDS:
                self.add("schema.enum", item, f"kind must be one of {sorted(OUTPUT_KINDS)}")
            for metric_id in self._strings(entry.get("metric_ids"), item, "metric_ids"):
                if metric_id not in metric_ids:
                    self.add("output.dangling", item, f"unknown metric id {metric_id!r}")
            self._need_str(entry, "units", item, allow_empty=True)
            if "script_value" in entry or "receipt_value" in entry:
                self._check_script_receipt(entry, item)
            if self._need_bool(entry, "inspected", item):
                self._check_inspection(entry.get("inspection"), item, "output")

        figures = data.get("figures")
        if not isinstance(figures, list):
            self.add("schema.type", "outputs.json", "'figures' must be a list")
            figures = []
        valid_figures = [entry for entry in figures if isinstance(entry, dict)]
        for index, entry in enumerate(figures):
            item = f"outputs.json.figures[{index}]"
            if not isinstance(entry, dict):
                self.add("schema.type", item, "figure must be an object")
                continue
            self._need_keys(
                entry,
                (
                    "path",
                    "renderer",
                    "variable",
                    "selection",
                    "time_or_set",
                    "location",
                    "view",
                    "range",
                    "clipping",
                    "units",
                    "source_data",
                    "inspected",
                    "inspection",
                    "receipt",
                ),
                item,
            )
            self._relative_file(entry.get("path"), item, "figure path")
            for key in (
                "renderer",
                "variable",
                "selection",
                "time_or_set",
                "location",
                "view",
                "units",
            ):
                self._need_str(entry, key, item, allow_empty=(key == "units"))
            self._check_range(entry.get("range"), item)
            self._check_clipping(entry.get("clipping"), item)
            self._check_source_ref(entry.get("source_data"), item, "figure source_data")
            if self._need_bool(entry, "inspected", item):
                self._check_inspection(entry.get("inspection"), item, "figure")
            self._check_receipt(entry.get("receipt"), item)
            if entry.get("kind") is not None and entry["kind"] not in FIGURE_KINDS:
                self.add("figure.kind", item, f"kind must be one of {sorted(FIGURE_KINDS)}")
            if entry.get("render_receipt") is not None:
                self._relative_file(entry["render_receipt"], item, "render_receipt")

        return valid_outputs, valid_figures

    def _check_script_receipt(self, entry: dict[str, Any], item: str) -> None:
        units = entry.get("units") if isinstance(entry.get("units"), str) else ""
        try:
            reproduced = reproduce_receipt(
                entry.get("script_value"), entry.get("receipt_value"), units=units,
            )
        except ValueError as exc:
            self.add("output.receipt-mismatch", item, str(exc))
            return
        if not reproduced["matched"]:
            self.add(
                "output.receipt-mismatch",
                item,
                "script value does not reproduce the tool receipt and cannot be a usable output",
            )

    def _check_inspection(self, value: Any, location: str, label: str) -> None:
        if not isinstance(value, dict):
            self.add("inspection.missing", location, f"{label} marked inspected needs an inspection record")
            return
        method = value.get("method")
        if method not in INSPECTION_METHODS:
            self.add(
                "inspection.method",
                location,
                f"inspection.method must be one of {sorted(INSPECTION_METHODS)}",
            )
        if method == "receipt-only":
            self.add(
                "inspection.semantic",
                location,
                "receipt-only cannot satisfy a semantic inspection",
            )
        self._need_str(value, "by", f"{location}.inspection")
        self._need_utc(value, "utc", f"{location}.inspection")

    def _check_range(self, value: Any, location: str) -> None:
        if isinstance(value, dict):
            if not _is_number(value.get("min")) or not _is_number(value.get("max")):
                self.add("figure.range", location, "range needs finite min and max")
        elif not isinstance(value, str) or not value.strip():
            self.add("figure.range", location, "range must be a non-empty string or {min,max}")

    def _check_clipping(self, value: Any, location: str) -> None:
        if isinstance(value, dict):
            if not value:
                self.add("figure.clipping", location, "clipping object is empty")
        elif not isinstance(value, str) or not value.strip():
            self.add("figure.clipping", location, "clipping must be declared")

    def _check_receipt(self, value: Any, location: str) -> None:
        if value is None:
            return
        if not isinstance(value, dict):
            self.add("figure.receipt", location, "receipt must be an object or null")
            return
        for key in ("width", "height", "bytes"):
            if key in value and (not _is_int(value[key]) or value[key] < 0):
                self.add("figure.receipt", location, f"receipt.{key} must be a non-negative integer")
        fraction = value.get("non_blank_fraction")
        if fraction is not None and (
            not _is_number(fraction) or not 0.0 <= float(fraction) <= 1.0
        ):
            self.add("figure.receipt", location, "non_blank_fraction must be between 0 and 1")
        for key in ("x_limits", "y_limits"):
            limits = value.get(key)
            if limits is not None and (
                not isinstance(limits, list)
                or len(limits) != 2
                or not all(_is_number(item) for item in limits)
            ):
                self.add("figure.receipt", location, f"{key} must be two finite numbers")
        if value.get("status") not in (None, "ok"):
            self.add("figure.receipt", location, "a failed tool response cannot support a figure")
        distribution = value.get("distribution")
        if distribution is not None and not isinstance(distribution, dict):
            self.add("figure.receipt", location, "distribution must be an object when present")
            return  # older published receipts predate this metric: UNTESTED, not zero
