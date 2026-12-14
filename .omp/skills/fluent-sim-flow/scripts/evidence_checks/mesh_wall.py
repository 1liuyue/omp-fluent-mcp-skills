"""Mesh and wall-resolution PASS evidence checkers."""
from __future__ import annotations

from collections.abc import Callable
from typing import Any

from .numbers import _is_int, _is_number, _numbers_close


class MeshWallCheck:
    """Validate derived/mesh.json and derived/wall_resolution.json contracts."""

    def __init__(
        self,
        *,
        add: Callable[[str, str, str], None],
        cited_object: Callable[[str, list[str], str, str], dict[str, Any] | None],
    ) -> None:
        self.add = add
        self._cited_object = cited_object

    def check_mesh_pass(self, item: str, evidence: list[str], hint: str) -> None:
        """Require a complete sizing readback. Do not judge the sizes."""
        mesh = self._cited_object(item, evidence, hint, "mesh.record")
        if not isinstance(mesh, dict):
            return
        local_sizing = mesh.get("local_sizing")
        controls = mesh.get("controls")
        if not isinstance(local_sizing, bool):
            self.add("mesh.record", item, "mesh.json local_sizing must be a boolean")
        if not isinstance(controls, list):
            self.add("mesh.record", item, "mesh.json controls must be a list")
            controls = []
        if local_sizing is False and controls:
            self.add("mesh.record", item, "local_sizing false requires controls to be empty")
        if local_sizing is True and not controls:
            self.add("mesh.record", item, "local_sizing true needs at least one read-back control")
        for control in controls:
            name = control.get("name") if isinstance(control, dict) else None
            zones = control.get("zones") if isinstance(control, dict) else None
            size = control.get("size") if isinstance(control, dict) else None
            units = control.get("units") if isinstance(control, dict) else None
            growth = control.get("growth") if isinstance(control, dict) else None
            zones_ok = (
                isinstance(zones, list)
                and bool(zones)
                and all(isinstance(zone, str) and zone.strip() for zone in zones)
            )
            if (
                not isinstance(name, str)
                or not name.strip()
                or not zones_ok
                or not _is_number(size)
                or not isinstance(units, str)
                or not units.strip()
                or not _is_number(growth)
            ):
                self.add(
                    "mesh.control",
                    item,
                    "each control needs a name, faces, finite size, units and growth",
                )
        absent = mesh.get("absent_controls", [])
        if not isinstance(absent, list):
            self.add("mesh.record", item, "absent_controls must be a list when present")
        else:
            for control in absent:
                name = control.get("name") if isinstance(control, dict) else None
                reason = control.get("reason") if isinstance(control, dict) else None
                if (
                    not isinstance(name, str)
                    or not name.strip()
                    or not isinstance(reason, str)
                    or not reason.strip()
                ):
                    self.add(
                        "mesh.absent",
                        item,
                        "each absent control needs a name and a reason",
                    )
        boundary_layer = mesh.get("boundary_layer")
        if boundary_layer is not None:
            layers = boundary_layer.get("layers") if isinstance(boundary_layer, dict) else None
            basis = (
                boundary_layer.get("first_layer_basis")
                if isinstance(boundary_layer, dict)
                else None
            )
            stair = (
                boundary_layer.get("stair_step_locations")
                if isinstance(boundary_layer, dict)
                else None
            )
            if (
                not isinstance(boundary_layer, dict)
                or not _is_int(layers)
                or layers < 1
                or not isinstance(basis, str)
                or not basis.strip()
                or not _is_int(stair)
                or stair < 0
            ):
                self.add(
                    "mesh.boundary-layer",
                    item,
                    "boundary_layer needs a positive layer count, first-layer basis "
                    "and a non-negative stair-step count, or null",
                )
        quality = mesh.get("quality")
        metric = quality.get("metric") if isinstance(quality, dict) else None
        minimum = quality.get("minimum") if isinstance(quality, dict) else None
        source = quality.get("limit_source") if isinstance(quality, dict) else None
        if (
            not isinstance(quality, dict)
            or not isinstance(metric, str)
            or not metric.strip()
            or not _is_number(minimum)
            or not isinstance(source, str)
            or not source.strip()
        ):
            self.add(
                "mesh.quality",
                item,
                "quality needs a metric, a finite minimum and a limit source",
            )

    def check_mesh_preflight(self, item: str, bundle: dict[str, Any]) -> None:
        checks = bundle.get("checks")
        if not isinstance(checks, dict):
            return
        mesh = checks.get("mesh_h5")
        step = checks.get("step_audit")
        cleaned = step.get("cleaned_step") if isinstance(step, dict) else None
        topology_match = cleaned.get("topology_match") if isinstance(cleaned, dict) else None
        if topology_match is None and isinstance(step, dict):
            topology_match = step.get("topology_match")
        if (
            isinstance(mesh, dict) and mesh.get("garbled_names")
        ) or topology_match is False:
            self.add(
                "mesh.preflight-failed",
                item,
                "mesh preflight found garbled zone names or a STEP topology mismatch",
            )

    def check_wall_resolution_pass(self, item: str, evidence: list[str], hint: str) -> None:
        """Require per-zone coverage. Do not judge the y+ range."""
        record = self._cited_object(item, evidence, hint, "wall.record")
        if not isinstance(record, dict):
            return
        for key in ("treatment", "metric", "range_source"):
            value = record.get(key)
            if not isinstance(value, str) or not value.strip():
                self.add("wall.record", item, f"wall_resolution.json {key} must be non-empty")
        zones = record.get("zones")
        if not isinstance(zones, list) or not zones:
            self.add(
                "wall.zones",
                item,
                "Wall resolution PASS needs at least one zone statistic",
            )
            zones = []
        areas: dict[str, tuple[float, bool]] = {}
        for zone in zones:
            if not isinstance(zone, dict):
                self.add("wall.zone", item, "each wall zone must be an object")
                continue
            name = zone.get("name")
            minimum = zone.get("min")
            weighted = zone.get("area_weighted")
            maximum = zone.get("max")
            area = zone.get("area")
            units = zone.get("area_units")
            covered = zone.get("covered")
            if (
                not isinstance(name, str)
                or not name.strip()
                or not _is_number(minimum)
                or not _is_number(weighted)
                or not _is_number(maximum)
                or not _is_number(area)
                or float(area) <= 0.0
                or not isinstance(units, str)
                or not units.strip()
                or not isinstance(covered, bool)
                or float(minimum) > float(weighted)
                or float(weighted) > float(maximum)
            ):
                self.add(
                    "wall.zone",
                    item,
                    "each zone needs a name, ordered finite min/area-weighted/max, "
                    "a positive area, area units and covered",
                )
                continue
            areas[name] = (float(area), covered)
        stair = record.get("stair_step_zones")
        if not isinstance(stair, list) or not all(
            isinstance(name, str) and name.strip() for name in stair
        ):
            self.add("wall.coverage", item, "stair_step_zones must be a list of zone names")
            stair = []
        for name in stair:
            recorded = areas.get(name)
            if recorded is not None and recorded[1] is True:
                self.add(
                    "wall.coverage",
                    item,
                    f"stair-step zone {name!r} is not covered wall",
                )
        coverage = record.get("coverage")
        covered_area = coverage.get("covered_area") if isinstance(coverage, dict) else None
        total_area = coverage.get("total_area") if isinstance(coverage, dict) else None
        if (
            not isinstance(coverage, dict)
            or not _is_number(covered_area)
            or not _is_number(total_area)
            or float(total_area) <= 0.0
            or float(covered_area) > float(total_area)
        ):
            self.add(
                "wall.coverage",
                item,
                "coverage needs finite covered_area and positive total_area, "
                "with covered_area no larger than total_area",
            )
            return
        expected_covered = sum(area for area, covered in areas.values() if covered)
        expected_total = sum(area for area, _covered in areas.values())
        if not _numbers_close(float(covered_area), expected_covered):
            self.add(
                "wall.coverage",
                item,
                "covered_area does not equal the sum of covered zone areas",
            )
        if not _numbers_close(float(total_area), expected_total):
            self.add(
                "wall.coverage",
                item,
                "total_area does not equal the sum of zone areas",
            )
