"""Audit pinned inlet-only measurements. Never evaluate formulas, load linked files or read a results book."""
from hashlib import sha256
from io import BytesIO
import json
import math
from pathlib import Path
from xml.etree import ElementTree
from zipfile import ZipFile

from pydantic import Field

from ..verdicts import Verdict
from .holdout import Plan, _bound, _object
from .instruments import Digest, Key, Positive, _Strict, _unique


class Grid(_Strict):
    sheet: str = Field(min_length=1)
    x_m: float
    z_start_m: float
    y_start_m: float
    dz_m: Positive
    dy_m: float
    rows: int = Field(ge=3, le=10000)
    columns: int = Field(ge=3, le=16384)


class Traverse(Grid):
    width_m: Positive
    height_m: Positive
    first_row: int = Field(ge=1)
    first_column: int = Field(ge=1)
    average_cell: Key


class FieldMap(Grid):
    first_rows: list[int] = Field(min_length=4, max_length=4)
    first_column: int = Field(ge=2)
    speed_core: list[int] = Field(min_length=4, max_length=4)
    fluctuation_core: list[int] = Field(min_length=4, max_length=4)
    summary_cells: list[Key] = Field(min_length=5, max_length=5)


class Survey(_Strict):
    workbook_sha256: Digest
    traverse: Traverse
    velocity_map: FieldMap


def station_id(source: str, x_m: float) -> str:
    """One whole cross-section per source and prototype x, independent of worksheet or component."""
    if type(x_m) not in (float, int) or not math.isfinite(x_m):
        raise ValueError("invalid_station_coordinate")
    coordinate = 0. if x_m == 0 else float(x_m)
    return sha256(f"{source}/x_m/{coordinate.hex()}".encode("ascii")).hexdigest()


def _xml(book, name):
    info = book.getinfo(name)
    if info.file_size > 32*1024**2:
        raise ValueError("oversize_survey_part")
    raw = book.read(info)
    if b"<!DOCTYPE" in raw or b"\x00" in raw:
        raise ValueError("unexpected_survey_xml")
    return ElementTree.fromstring(raw)


def _cells(book, sheet):
    ws, = (s for s in _xml(book, "xl/workbook.xml").findall("./{*}sheets/{*}sheet")
           if s.get("name") == sheet)
    rid = ws.attrib["{http://schemas.openxmlformats.org/officeDocument/2006/relationships}id"]
    rel, = (r for r in _xml(book, "xl/_rels/workbook.xml.rels") if r.get("Id") == rid)
    path = rel.attrib["Target"]
    if (rel.get("TargetMode", "Internal") != "Internal" or not path.startswith("worksheets/")
            or "/" in path[len("worksheets/"):] or not path.endswith(".xml")):
        raise ValueError("invalid_sheet_relationship")
    cells = {}
    for cell in _xml(book, "xl/"+path).findall("./{*}sheetData/{*}row/{*}c"):
        addr = cell.attrib["r"]
        if addr in cells:
            raise ValueError("repeated_cell")
        cells[addr] = cell

    def number(address, *, cached=False):
        c = cells.get(address)
        if (c is None or c.get("t", "n") != "n" or not cached and c.find("{*}f") is not None):
            raise ValueError("missing_or_invalid_inlet_cell")
        value, = c.findall("{*}v")
        v = float(value.text or "")
        if not math.isfinite(v):
            raise ValueError("nonfinite_inlet_cell")
        return v

    return path, number


def _address(row, column):
    if not (1 <= row <= 1048576 and 1 <= column <= 16384):
        raise ValueError("invalid_survey_address")
    letters = ""
    while column:
        column, n = divmod(column-1, 26)
        letters = chr(65+n)+letters
    return letters+str(row)


def _check(a, b):
    if not (math.isfinite(a) and math.isfinite(b) and math.isclose(a, b, rel_tol=1.e-11, abs_tol=1.e-13)):
        raise ValueError("inconsistent_inlet_survey")


def _traverse(grid, number):
    """Columns are ID, z, local y, mean axial speed, area fraction and weighted contribution."""
    area = grid.width_m * grid.height_m
    if not math.isfinite(area) or area <= 0:
        raise ValueError("invalid_inlet_area")
    interior = (grid.rows-2)*(grid.columns-2)
    total = grid.rows*grid.columns
    weight = abs(grid.dy_m)*grid.dz_m/area
    edge = (1-interior*weight)/(total-interior)
    if not (0 < weight < 1 and 0 < edge < 1):
        raise ValueError("invalid_inlet_cell_area")
    terms = []
    locations = set()
    for index in range(total):
        i, j = divmod(index, grid.columns)
        seq, z, y, speed, fraction, contribution = [
            number(_address(grid.first_row+index, grid.first_column+k), cached=k >= 4)
            for k in range(6)]
        if seq != index+1 or abs(z) > grid.width_m/2 or abs(y) > grid.height_m/2 or fraction <= 0:
            raise ValueError("invalid_traverse_location")
        if (z, y) in locations:
            raise ValueError("duplicate_traverse_location")
        locations.add((z, y))
        _check(z, grid.z_start_m+j*grid.dz_m)
        _check(y, grid.y_start_m+i*grid.dy_m)
        w = weight if 0 < i < grid.rows-1 and 0 < j < grid.columns-1 else edge
        _check(fraction, w)
        _check(contribution, w*speed)
        terms.append(w*speed)
    mean = math.fsum(terms)
    _check(mean, number(grid.average_cell, cached=True))
    if not math.isfinite(mean*area):
        raise ValueError("nonfinite_inlet_flow")
    return dict(points=total, interior=interior, edge=total-interior, area_m2=area,
                weighted_mean_m_s=mean, equivalent_flow_m3_s=mean*area)


def _velocity_map(grid, number):
    """Four complete maps in fixed order, with one independently specified rectangle per averaging rule."""
    first = grid.first_column
    starts = grid.first_rows
    if starts[0] < 2 or any(b-a <= grid.rows for a, b in zip(starts, starts[1:])):
        raise ValueError("overlapping_velocity_blocks")
    _unique(grid.summary_cells, "repeated_core_summary")
    means = []
    for block, top in enumerate(starts):
        zs = [number(_address(top-1, first+j)) for j in range(grid.columns)]
        ys = [number(_address(top+i, first-1)) for i in range(grid.rows)]
        _unique(zs, "duplicate_z_coordinate")
        _unique(ys, "duplicate_y_coordinate")
        for j, z in enumerate(zs):
            _check(z, grid.z_start_m+j*grid.dz_m)
        i0, i1, j0, j1 = grid.speed_core if block < 2 else grid.fluctuation_core
        if not (0 <= i0 < i1 <= grid.rows and 0 <= j0 < j1 <= grid.columns):
            raise ValueError("invalid_core_region")
        samples = []
        for i in range(grid.rows):
            _check(ys[i], grid.y_start_m+i*grid.dy_m)
            for j in range(grid.columns):
                value = number(_address(top+i, first+j))
                if block >= 2 and value < 0:
                    raise ValueError("negative_fluctuation")
                if i0 <= i < i1 and j0 <= j < j1:
                    samples.append(value)
        means.append(math.fsum(samples)/len(samples))
    speed, _, axial, lateral = means
    if speed <= 0:
        raise ValueError("nonpositive_core_speed")
    energy = .5*(axial**2+2*lateral**2)
    intensity = math.sqrt(2*energy/3)/speed
    for ref, value in zip(grid.summary_cells, [speed, axial, lateral, energy, intensity], strict=True):
        _check(number(ref, cached=True), value)
    return dict(points_per_map=grid.rows*grid.columns, maps=len(starts), core_speed_m_s=speed,
                mean_axial_std_m_s=axial, mean_lateral_std_m_s=lateral,
                estimated_core_k_m2_s2=energy, estimated_core_intensity=intensity)


def audit_inlet(plan_path, plan_sha256, source, protocol_path, workbook_path):
    """Use only the protocol bound by the plan. A successful audit cannot qualify an experiment."""
    plan = _bound(plan_path, plan_sha256, Plan)
    entry = plan.sources[source]
    raw = Path(protocol_path).read_bytes()
    if sha256(raw).hexdigest() != entry.protocol_sha256:
        raise ValueError("changed_survey_protocol")
    protocol = json.loads(raw, object_pairs_hook=_object)
    survey = Survey.model_validate(protocol["inlet_survey"])
    grids = (survey.traverse, survey.velocity_map)
    stations = [station_id(source, grid.x_m) for grid in grids]
    if stations != entry.excluded_input_station_sha256s or len(set(stations)) != len(stations):
        raise ValueError("inlet_stations_not_excluded")
    for grid in grids:
        if (grid.dy_m == 0 or grid.rows*grid.columns > 1000000
                or grid.z_start_m+grid.dz_m == grid.z_start_m or grid.y_start_m+grid.dy_m == grid.y_start_m):
            raise ValueError("invalid_survey_grid")
    data = Path(workbook_path).read_bytes()
    if sha256(data).hexdigest() != survey.workbook_sha256:
        raise ValueError("changed_inlet_workbook")
    with ZipFile(BytesIO(data)) as book:
        _unique(book.namelist(), "duplicate_survey_part")
        left, traverse = _cells(book, grids[0].sheet)
        right, field = _cells(book, grids[1].sheet)
        if left == right:
            raise ValueError("repeated_survey_sheet")
        return dict(scope="inlet_audit_only", plan_sha256=plan_sha256, source=source,
                    protocol_sha256=entry.protocol_sha256, workbook_sha256=survey.workbook_sha256,
                    excluded_input_station_sha256s=stations, traverse=_traverse(grids[0], traverse),
                    velocity_map=_velocity_map(grids[1], field), physical_verdict=Verdict.UNKNOWN.value)
