"""Read-only CaseGraph v4 PostOp DAG. CFF IDs are one-based, slices zero-based.

Role reductions stream over disjoint ID spans. Only exact quantiles and geometric
reconstruction need random access. Raw SV_FLUX is outward, the standard mass
report is inward. SV_HEAT_FLUX is already a signed rate per face.
"""
from __future__ import annotations

import ast
from functools import reduce
from graphlib import TopologicalSorter
import math
import operator
import re

import h5py
import numpy as np

from ..ir.observations import DerivedTarget, ObservationSpec, RoleTarget
from omp_platform.verdicts import MECHANICAL_MAX_VERDICT, Verdict
from .cff_pair import _field_block, _scalar, cell_shards
from .cff_transfer import require_self_contained
from .connectivity import (_gather_points, _spans, connectivity, face_area_blocks,
                           nci_zones, zone_ranges)


def _finite(x):
    if not np.isfinite(x).all():
        raise ValueError("nonfinite_observation")
    return x


def _positive(value):
    if not math.isfinite(value) or value <= 0:
        raise ValueError("expected_positive_quantity")
    return value


def _unit(vector):
    return np.asarray(vector) / _positive(np.linalg.norm(vector))


def temporal_observation(obs, samples, cold=None, *, hann=False, bins=None):
    """Reduce ordered scalar samples. Keep the cold readback separate from the series."""
    if isinstance(obs, ObservationSpec):
        obs = obs.model_dump(exclude_none=True)
    if not samples:
        raise ValueError("empty_series")
    pairs = [s if isinstance(s, dict) else dict(time_s=s[0], value=s[1]) for s in samples]
    if isinstance(pairs[0]["value"], dict):
        keys = pairs[0]["value"].keys()
        if not keys or any(not isinstance(row["value"], dict) or row["value"].keys() != keys for row in pairs):
            raise ValueError("inconsistent_temporal_zones")
        by_zone = {}
        for key in keys:
            rows = [(s["time_s"], s["value"][key]) for s in pairs]
            summary = temporal_observation(obs, rows, cold[key] if cold is not None else None,
                                           hann=hann, bins=bins)
            by_zone[key] = {k: v for k, v in summary.items() if k not in ("samples", "final")}
        return dict(final=cold if cold is not None else pairs[-1]["value"], samples=pairs, zones=by_zone)
    if cold is not None:
        _finite(cold)
    times = _finite(np.asarray([s["time_s"] for s in pairs], float))
    values = _finite(np.asarray([s["value"] for s in pairs], float))
    delta = _finite(np.diff(times))
    if times.ndim != 1 or values.ndim != 1 or np.any(delta <= 0):
        raise ValueError("invalid_temporal_series")
    out = dict(final=values[-1].item() if cold is None else cold, samples=pairs,
               stats=dict(count=len(values), min=float(values.min()), max=float(values.max()),
                          mean=float(values.mean()), std=float(values.std())))
    mode = obs.get("temporal")
    if mode == "fft":
        n = len(values)
        if n < 4 or not np.allclose(delta, delta.mean(), rtol=1e-5, atol=0):
            raise ValueError("incomplete_temporal_series")
        window = np.hanning(n) if hann else np.ones(n)
        spectrum = _finite(np.fft.rfft((values-values.mean()) * window))
        freq = _finite(np.fft.rfftfreq(n, delta.mean()))
        amplitude = 2 * abs(spectrum) / window.sum()
        amplitude[0] /= 2
        if n % 2 == 0:
            amplitude[-1] /= 2
        peak = 1 + np.argmax(amplitude[1:])
        out.update(frequency_hz=freq.tolist(), real=spectrum.real.tolist(), imaginary=spectrum.imag.tolist(),
                   amplitude=amplitude.tolist(), dominant_frequency_hz=float(freq[peak]),
                   peak_amplitude=float(amplitude[peak]))
    elif mode == "phase-average":
        period = _positive(obs["period_s"])
        if len(values) < 2:
            raise ValueError("incomplete_temporal_series")
        if bins is None:
            bins = max(1, round(period / np.median(delta)))
        if type(bins) is not int or not 1 <= bins <= 100000:
            raise ValueError("invalid_phase_bins")
        indices = np.floor((times % period) / period * bins + 1e-10).astype(int) % bins
        counts = np.bincount(indices, minlength=bins)
        means = np.bincount(indices, values, minlength=bins) / np.maximum(counts, 1)
        variance = np.bincount(indices, (values-means[indices])**2, minlength=bins) / np.maximum(counts, 1)
        out.update(phase_average=[float(x) if n else None for x, n in zip(means, counts)],
                   phase_std=[math.sqrt(x) if n else None for x, n in zip(variance, counts)],
                   phase_counts=counts.tolist())
    return out


def _errors(a, b):
    if isinstance(a, dict) and isinstance(b, dict) and a.keys() == b.keys() and a:
        for k in a:
            yield from _errors(a[k], b[k])
    elif isinstance(a, list) and isinstance(b, list) and len(a) == len(b) and a:
        for x, y in zip(a, b):
            yield from _errors(x, y)
    elif all(type(x) in (int, float) and math.isfinite(x) for x in (a, b)):
        error = _finite(abs(float(a) - float(b)))
        yield error, error / abs(b) if b else (None if error else 0.)
    else:
        raise ValueError("missing_or_incomparable")


def cross_check_observations(offline_results, online_results, *, rel_tol=1e-5, abs_tol=1e-8, tolerances=None):
    """Compare every scalar leaf against its online reference. Missing data cannot pass."""
    items, missing = {}, []
    for name in sorted(offline_results.keys() | online_results.keys()):
        tol = (tolerances or {}).get(name, {})
        if not isinstance(tol, dict):
            tol = {"rel_tol": tol}
        r, a = tol.get("rel_tol", rel_tol), tol.get("abs_tol", abs_tol)
        if min(_finite(r), _finite(a)) < 0:
            raise ValueError("negative_tolerance")
        try:
            errors = list(_errors(offline_results.get(name), online_results.get(name)))
        except ValueError:
            missing.append(name)
            items[name] = dict(verdict=Verdict.UNKNOWN, passed=False, abs_error=None, rel_error=None)
            continue
        passed = all(d <= a or (rel is not None and rel <= r) for d, rel in errors)
        relative = [rel if rel is not None and math.isfinite(rel) else None for _, rel in errors]
        items[name] = dict(verdict=MECHANICAL_MAX_VERDICT if passed else Verdict.FAIL, passed=passed,
                           abs_error=max(d for d, _ in errors),
                           rel_error=None if None in relative else max(relative))
    verdicts = {i["verdict"] for i in items.values()}
    overall = (Verdict.FAIL if Verdict.FAIL in verdicts else
               MECHANICAL_MAX_VERDICT if verdicts == {MECHANICAL_MAX_VERDICT} else Verdict.UNKNOWN)
    return dict(overall_verdict=overall, items=items, missing=missing)


_OPS = {ast.Add: operator.add, ast.Sub: operator.sub, ast.Mult: operator.mul,
        ast.Div: operator.truediv, ast.Pow: operator.pow, ast.USub: operator.neg, ast.UAdd: operator.pos}
_FUNCTIONS = {name: getattr(np, name) for name in ("abs", "sqrt", "sin", "cos", "tan", "exp", "log", "log10",
                                                   "hypot", "clip")}
_FUNCTIONS.update(min=np.minimum, max=np.maximum, atan2=np.arctan2, minimum=np.minimum, maximum=np.maximum)
_COMPARE = {ast.Lt: operator.lt, ast.LtE: operator.le, ast.Gt: operator.gt, ast.GtE: operator.ge,
            ast.Eq: operator.eq, ast.NotEq: operator.ne}
_LOGICAL = {ast.And: np.logical_and, ast.Or: np.logical_or,
            ast.BitAnd: np.logical_and, ast.BitOr: np.logical_or}


def _expression(source, lookup):
    if len(source) > 4096 or "__" in source:
        raise ValueError("unsafe_expression")
    try:
        tree = ast.parse(source, mode="eval")
    except (SyntaxError, RecursionError) as exc:
        raise ValueError("invalid_expression") from exc
    if sum(1 for _ in ast.walk(tree)) > 128:
        raise ValueError("expression_too_large")

    def visit(node, *, condition=False):
        if condition and isinstance(node, ast.Constant) and type(node.value) is bool:
            return node.value
        if condition and isinstance(node, ast.Compare):
            left = visit(node.left)
            result = True
            for op, operand in zip(node.ops, node.comparators):
                if type(op) not in _COMPARE:
                    raise ValueError("unsafe_comparison")
                right = visit(operand)
                result = np.logical_and(result, _COMPARE[type(op)](left, right))
                left = right
            return result
        if condition and isinstance(node, ast.UnaryOp) and isinstance(node.op, ast.Not):
            return np.logical_not(visit(node.operand, condition=True))
        if condition and isinstance(node, (ast.BoolOp, ast.BinOp)) and type(node.op) in _LOGICAL:
            operands = node.values if isinstance(node, ast.BoolOp) else (node.left, node.right)
            return reduce(_LOGICAL[type(node.op)], (visit(item, condition=True) for item in operands))

        if isinstance(node, ast.Constant) and type(node.value) in (int, float):
            return _finite(float(node.value))
        if isinstance(node, ast.Name):
            value = lookup(node.id)
            if np.ndim(value) > 1:
                raise ValueError("select_a_scalar_field")
            if np.asarray(value).dtype.kind not in "iuf":
                raise ValueError("numeric_field_required")
            return _finite(value)
        if isinstance(node, ast.BinOp) and type(node.op) in _OPS:
            value = _OPS[type(node.op)](visit(node.left), visit(node.right))
            if np.iscomplexobj(value):
                raise ValueError("complex_expression_result")
            return _finite(value)
        if isinstance(node, ast.UnaryOp) and type(node.op) in _OPS:
            return _OPS[type(node.op)](visit(node.operand))
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and not node.keywords:
            if node.func.id == "where" and len(node.args) == 3:
                cond, yes, no = node.args
                return _finite(np.where(visit(cond, condition=True), visit(yes), visit(no)))
            func = _FUNCTIONS.get(node.func.id)
            # Explicit arity also prevents passing a writable NumPy out argument.
            if func and len(node.args) == (3 if func is np.clip else func.nin):
                return _finite(func(*(visit(arg) for arg in node.args)))
        raise ValueError("unsafe_expression")

    with np.errstate(all="raise"):
        try:
            value = visit(tree.body)
            if np.asarray(value).dtype.kind not in "iuf":
                raise ValueError("numeric_expression_required")
            return _finite(value)
        except (ArithmeticError, TypeError) as exc:
            raise ValueError("invalid_expression_result") from exc


_FIELDS = {
    "pressure_pa": "SV_P", "pressure": "SV_P", "temperature_k": "SV_T", "temperature": "SV_T",
    "density": "SV_DENSITY", "density_kg_m3": "SV_DENSITY", "u": "SV_U", "v": "SV_V", "w": "SV_W",
    "y_plus": "SV_WALL_YPLUS", "y-plus": "SV_WALL_YPLUS", "heat_rate_w": "SV_HEAT_FLUX",
    "heat": "SV_HEAT_FLUX", "heat-rate": "SV_HEAT_FLUX", "mass_flow_kg_s": "SV_FLUX",
    "mass": "SV_FLUX", "mass-flow-rate": "SV_FLUX", "turbulent_kinetic_energy_m2_s2": "SV_K",
    "turb-kinetic-energy": "SV_K",
}
_SPEED = {"velocity_magnitude_m_s", "velocity-magnitude", "speed_m_s"}
_SHEAR = {"wall_shear_pa", "wall-shear"}
_SVAR = re.compile(r"(?:(phase-\d+)/)?(SV_\w+)(?:\[(\d+)\])?")


def _derived(source, upstream):
    if any(type(value) not in (int, float) for value in upstream.values()):
        raise ValueError("scalar_dependency_required")

    def lookup(name):
        if name not in upstream:
            raise ValueError("undeclared_dependency")
        return float(upstream[name])

    return float(_finite(_expression(source, lookup)))


class _Fields:
    """Index shards once. A sparse field must fully cover each requested range."""
    def __init__(self, results, location, dim, count):
        self.results, self.location, self.dim, self.count = results, location, dim, count
        self.parts = {}

    def path(self, name):
        match = _SVAR.fullmatch(name)
        if not match:
            raise ValueError("unknown_field:" + name)
        phase, key, column = match.groups()
        path = f"{phase or 'phase-1'}/{self.location}/{key}"
        if not phase and path not in self.results:
            candidates = [f"{p}/{self.location}/{key}" for p in self.results
                          if re.fullmatch(r"phase-\d+", p) and f"{p}/{self.location}/{key}" in self.results]
            if len(candidates) == 1:
                path = candidates[0]
        return path, int(column) if column is not None else None

    def has(self, name):
        return self.path(name)[0] in self.results

    def raw(self, name, lo, hi):
        path, column = self.path(name)
        if path not in self.parts:
            if path not in self.results:
                raise ValueError("missing_field:" + name)
            group = self.results[path]
            parts = []
            for key, ds in group.items():
                if not key.isdigit():
                    continue
                if ds.ndim not in (1, 2) or ds.dtype.kind not in "fiu" or not len(ds):
                    raise ValueError("invalid_field_layout")
                if "minId" not in ds.attrs and (len(group) != 1 or len(ds) != self.count):
                    raise ValueError("ambiguous_shard_ids")
                first = _scalar(ds.attrs.get("minId", 1)) - 1
                end = _scalar(ds.attrs.get("maxId", first+len(ds)))
                if first < 0 or end != first+len(ds) or (self.count is not None and end > self.count):
                    raise ValueError("invalid_field_span")
                parts.append((first, end, ds))
            parts.sort(key=lambda p: p[0])
            if not parts or any(b[0] < a[1] or b[2].shape[1:] != a[2].shape[1:]
                                for a, b in zip(parts, parts[1:])):
                raise ValueError("invalid_field_shards")
            self.parts[path] = parts
        parts = self.parts[path]
        tail = parts[0][2].shape[1:]
        if column is not None and (not tail or column >= tail[0]):
            raise ValueError("invalid_field_column")
        out = np.empty((hi-lo, *(tail if column is None else ())), dtype=float)
        cursor = lo
        for first, end, ds in parts:
            if first > cursor or cursor >= hi:
                break
            step = _field_block(ds)
            while cursor < min(end, hi):
                stop = min(end, hi, cursor+step)
                rows = slice(cursor-first, stop-first)
                out[cursor-lo:stop-lo] = ds[rows] if column is None else ds[rows, column]
                cursor = stop
        if cursor != hi:
            raise ValueError("incomplete_field:" + name)
        return _finite(out.reshape(-1) if tail == (1,) else out)

    def get(self, name, lo, hi):
        def read(key):
            return self.raw(key, lo, hi)

        if name in _SPEED or name == "velocity":
            for key in ("SV_VELOCITY_MAGNITUDE", "SV_VEL_MAG"):
                if name != "velocity" and self.has(key):
                    return read(key)
            if self.has("SV_VELOCITY"):
                velocity = read("SV_VELOCITY")
                if velocity.ndim == 1:
                    if name == "velocity":
                        raise ValueError("missing_velocity_components")
                    return velocity
            else:
                velocity = np.column_stack([read("SV_U"), read("SV_V")] +
                                           ([read("SV_W")] if self.has("SV_W") else []))
            return velocity if name == "velocity" else np.linalg.norm(velocity, axis=1)
        if name in _SHEAR or name == "shear":
            if self.has("SV_WALL_SHEAR"):
                shear = read("SV_WALL_SHEAR")
            else:
                shear = np.column_stack([read("SV_WALL_SHEAR_"+c) for c in "XYZ"[:self.dim]])
            if name == "shear":
                return shear
            return abs(shear) if shear.ndim == 1 else np.linalg.norm(shear, axis=1)
        key = _FIELDS.get(name, name)
        if key == "SV_DENSITY" and name in _FIELDS and not self.has(key):
            key = "SV_R"
        values = read(key)
        return -values if key == "SV_FLUX" and name in _FIELDS else values


def _xyz(rows):
    if rows.ndim != 2 or rows.shape[1] not in (2, 3):
        raise ValueError("invalid_vector")
    return rows if rows.shape[1] == 3 else np.pad(rows, ((0, 0), (0, 1)))


def _face_geometry(mesh, start, end, chunk):
    """Bounded face loops. Return outward c0 area vectors (unit depth) and centroids."""
    dim = _scalar(mesh.attrs["dimension"])
    parts = cell_shards(mesh["nodes/coords"])
    ends = np.array([hi for _, hi, _ in parts])
    cursor = start
    for lo, hi, group in _spans(mesh["faces/nodes"], _scalar(mesh.attrs["faceCount"])):
        if hi <= start or lo >= end:
            continue
        counts, nodes = group["nnodes"], group["nodes"]
        offset = 0
        for pos in range(lo, min(hi, end), min(chunk, 8192)):
            sizes = counts[pos-lo:min(hi, end, pos+min(chunk, 8192))-lo].astype(np.int64)
            skip = min(len(sizes), max(start-pos, 0))
            offset += int(sizes[:skip].sum())
            sizes = sizes[skip:]
            if not len(sizes):
                continue
            if cursor != pos+skip or min(sizes) < dim or (dim == 2 and max(sizes) != 2):
                raise ValueError("invalid_face_loop")
            length = int(sizes.sum())
            if length > 1048576:
                raise ValueError("face_block_too_large")
            ids = nodes[offset:offset+length].astype(np.int64)
            offset += length
            p = _xyz(_finite(_gather_points(parts, ends, ids, dim)))
            if dim == 2:
                a, b = p[::2], p[1::2]
                vec = np.cross(b-a, [0., 0., 1.])
                center = (a+b)/2
            else:
                first = np.cumsum(sizes)-sizes
                origin = np.repeat(p[first], sizes, axis=0)
                edges = p-origin
                following = np.roll(edges, -1, axis=0)
                triangles = -.5*np.cross(edges, following)
                vec = np.add.reduceat(triangles, first)
                weights = (triangles*np.repeat(vec, sizes, axis=0)).sum(axis=1)
                center = p[first] + np.add.reduceat((edges+following)*weights[:, None], first) / (
                    3*np.sum(vec*vec, axis=1)[:, None])
            if np.any(np.linalg.norm(vec, axis=1) <= 0):
                raise ValueError("degenerate_face")
            yield cursor, _finite(center), _finite(vec)
            cursor += len(sizes)
    if cursor != end:
        raise ValueError("incomplete_face_geometry")


def _cell_geometry(mesh, lo, hi, chunk):
    """Accumulate signed simplex volumes for one ID tile, even without SV_VOLUME."""
    dim = _scalar(mesh.attrs["dimension"])
    total = _scalar(mesh.attrs["faceCount"])
    adjacent = [list(_spans(mesh.get("faces/"+key, {}), total)) for key in ("c0", "c1")]
    volume = np.zeros(hi-lo)
    moment = np.zeros((hi-lo, 3))
    closure = np.zeros_like(moment)
    areas = np.zeros(hi-lo)
    origin = None
    for start, centers, vectors in _face_geometry(mesh, 0, total, chunk):
        if origin is None:
            origin = centers[0]
        centers = centers-origin
        for sign, parts in zip((1, -1), adjacent):
            for first, end, ds in parts:
                a, b = max(start, first), min(start+len(centers), end)
                if b <= a:
                    continue
                ids = ds[a-first:b-first].astype(np.int64)-1-lo
                valid = (ids >= 0) & (ids < hi-lo)
                ids = ids[valid]
                c = centers[a-start:b-start][valid]
                v = sign*vectors[a-start:b-start][valid]
                weight = np.sum(c*v, axis=1)/dim
                np.add.at(volume, ids, weight)
                np.add.at(moment, ids, c*weight[:, None]*dim/(dim+1))
                np.add.at(closure, ids, v)
                np.add.at(areas, ids, np.linalg.norm(v, axis=1))
    if np.any(volume <= 0) or np.any(np.linalg.norm(closure, axis=1) > 1e-8*areas):
        raise ValueError("invalid_cell_volume")
    return _finite(volume), _finite(origin + moment/volume[:, None])


def _zones(mesh, location):
    table = mesh[location+"/zoneTopology"]
    names = table["name"].asstr()[0].split(";")
    spans = {}
    for name, lo, hi in zip(names, table["minId"][:], table["maxId"][:], strict=True):
        start, end = _scalar(lo)-1, _scalar(hi)
        if name in spans or not name or start < 0 or start >= end:
            raise ValueError("invalid_zone_range")
        spans[name] = slice(start, end)
    cursor = 0
    for span in sorted(spans.values(), key=lambda s: s.start):
        if span.start != cursor:
            raise ValueError("invalid_zone_coverage")
        cursor = span.stop
    if cursor != _scalar(mesh.attrs.get(location[:-1]+"Count", cursor)):
        raise ValueError("incomplete_zone_coverage")
    return spans


def _resolve(target, spec, contacts):
    role = target.role
    top = spec.get("topology", {})
    if target.kind == "entity_group":
        zones = spec["resolved_entity_groups"][role]["resolved_zones"]
    elif target.kind == "interface":
        zones = ([contacts[role][side] for side in ("a", "b")] if role in contacts
                 else top["interfaces"][role]["zones"])
    elif target.kind == "region":
        zones = [top.get("regions", {}).get(role, {"zone": role})["zone"]]
    else:
        zones = [spec.get("expanded_boundaries", spec.get("boundaries", {})).get(role, {"zone": role})["zone"]]
    if not zones or len(zones) != len(set(zones)):
        raise ValueError("invalid_zone_selection")
    return ("cells" if target.kind == "region" else "faces"), zones


class _Reduction:
    def __init__(self, obs, limit):
        self.obs, self.limit = obs, limit
        self.rows, self.value, self.weight, self.count = [], None, 0., 0

    def add(self, data, weights=None):
        op = self.obs.reduction
        data = _finite(np.asarray(data, float))
        self.count += len(data)
        if op == "sample":
            self.rows.extend(data[:self.limit-len(self.rows)].tolist())
        elif op == "quantile":
            self.rows.append(data)
        elif op in ("min", "max"):
            func = np.minimum if op == "min" else np.maximum
            value = func.reduce(data)
            self.value = value if self.value is None else func(self.value, value)
        else:
            if weights is not None:
                if weights.shape != (len(data),) or np.any(_finite(weights) < 0):
                    raise ValueError("invalid_weights")
                self.weight += weights.sum()
                data = data*weights.reshape((-1,) + (1,)*(data.ndim-1))
            elif op.endswith("-average"):
                raise ValueError("missing_weights")
            total = data.sum(axis=0)
            self.value = total if self.value is None else self.value + total

    def result(self):
        if not self.count:
            raise ValueError("empty_target")
        if self.obs.reduction == "sample":
            return self.rows
        if self.obs.reduction == "quantile":
            self.value = np.quantile(np.concatenate(self.rows), self.obs.quantile, axis=0)
        if self.obs.reduction.endswith("-average"):
            self.value /= _positive(self.weight)
        return _finite(self.value).tolist()


def _evaluate(field, read, points, count, upstream):
    def lookup(name):
        if name in upstream:
            if type(upstream[name]) not in (float, int):
                raise ValueError("non_scalar_dependency")
            return float(upstream[name])
        if name in ("pi", "e"):
            return getattr(math, name)
        if name in ("x", "y", "z"):
            return points()[:, "xyz".index(name)]
        return read(name)

    if hasattr(field, "expression"):
        return np.broadcast_to(_expression(field.expression, lookup), (count,))
    if field.kind == "cff-svar" and not _SVAR.fullmatch(field.name):
        raise ValueError("invalid_cff_field")
    return read(field.name)


def _coefficient(obs, fields, lo, hi, points, vectors, refs, depth):
    pressure = fields.get("pressure", lo, hi) - refs.get("pressure_pa", 0.)
    force = pressure[:, None]*vectors
    if fields.has("SV_WALL_SHEAR") or any(fields.has("SV_WALL_SHEAR_"+k) for k in "XYZ"):
        shear = fields.get("shear", lo, hi)
        if shear.ndim != 2 or shear.shape[1] < fields.dim:
            raise ValueError("directional_shear_required")
        force += _xyz(shear)*np.linalg.norm(vectors, axis=1)[:, None]
    scale = .5*_positive(refs["density_kg_m3"])*_positive(refs["velocity_m_s"])**2*_positive(refs["area_m2"])
    if obs.reduction == "moment-coefficient":
        force = np.cross(points-obs.moment_center_m, force)
        scale *= _positive(refs["length_m"])
    elif fields.dim == 2 and obs.direction[2]:
        raise ValueError("out_of_plane_force")
    return force @ _unit(obs.direction) * depth/_positive(scale)


class PostOp:
    """Execute one or more v4 nodes against a self-contained case/data pair."""
    def __init__(self, cas_path, dat_path, *, spec=None, chunk_size=16384, sample_limit=1000,
                 step_size_m=None, max_steps=1000, contacts=None):
        if type(chunk_size) is not int or chunk_size < 1 or type(sample_limit) is not int or sample_limit < 0:
            raise ValueError("invalid_sampling_limits")
        if type(max_steps) is not int or max_steps < 1:
            raise ValueError("invalid_step_limit")
        self.cas_path, self.dat_path = cas_path, dat_path
        self.spec = spec or {}
        self.contacts = contacts or {}
        self.chunk, self.limit = min(chunk_size, 65536), sample_limit
        self.step, self.steps = step_size_m, max_steps

    def execute(self, observations=None, *, observation_names=None, series=None):
        if observations is None:
            observations = self.spec["observations"]
        if isinstance(observations, ObservationSpec):
            observations = {"value": observations}
        nodes = {name: ObservationSpec.model_validate(obs) for name, obs in observations.items()}
        graph = TopologicalSorter()
        for name, node in nodes.items():
            if not name or set(node.depends_on)-nodes.keys():
                raise ValueError("unknown_observation_dependency")
            graph.add(name, *node.depends_on)
        order = list(graph.static_order())
        requested = set(nodes if observation_names is None else observation_names)
        if not requested or requested-nodes.keys():
            raise ValueError("invalid_observation_names")
        needed = requested.copy()
        for name in reversed(order):
            if name in needed:
                needed.update(nodes[name].depends_on)
        results = {}
        with h5py.File(self.cas_path, "r") as case, h5py.File(self.dat_path, "r") as data, np.errstate(
                divide="raise", invalid="raise", over="raise"):
            require_self_contained(case)
            require_self_contained(data)
            self.mesh = case["meshes/1"]
            self.dim = _scalar(self.mesh.attrs["dimension"])
            src = self.spec.get("source", {})
            if self.dim not in (2, 3) or src.get("dimension", self.dim) != self.dim:
                raise ValueError("invalid_dimension")
            self.depth = _positive(src.get("planar_depth_m", src.get("integral_scale", 1.))) if self.dim == 2 else 1.
            self.rate_scale = _positive(src.get("integral_scale", self.depth))
            self.fields = {loc: _Fields(data["results/1"], loc, self.dim,
                                        _scalar(self.mesh.attrs[loc[:-1]+"Count"])
                                        if loc[:-1]+"Count" in self.mesh.attrs else None)
                           for loc in ("cells", "faces")}
            self.geometry = None
            for name in order:
                if name not in needed:
                    continue
                obs = nodes[name]
                upstream = {k: results[k] for k in obs.depends_on}
                if isinstance(obs.target, DerivedTarget):
                    results[name] = _derived(obs.field.expression, upstream)
                    continue
                value = self._target(obs, obs.target, upstream)
                if obs.reference_target:
                    value = reference_difference(value, self._target(obs, obs.reference_target, upstream))
                if obs.temporal or (obs.monitor_tol and name in (series or {})):
                    value = temporal_observation(obs, (series or {}).get(name), value)
                results[name] = value
        return {name: value for name, value in results.items() if name in requested}

    def _target(self, obs, target, upstream):
        if not isinstance(target, RoleTarget):
            if self.geometry is None:
                self.geometry = _Geometry(self)
            return self.geometry.execute(obs, target, upstream)
        location, zones = _resolve(target, self.spec, self.contacts)
        spans = _zones(self.mesh, location)
        combined = _Reduction(obs, self.limit)
        outputs = {}
        for zone in zones:
            acc = _Reduction(obs, self.limit) if obs.per_zone else combined
            self._scan(acc, location, zone, spans[zone], upstream)
            if obs.per_zone:
                outputs[zone] = acc.result()
        return outputs if obs.per_zone else combined.result()

    def _blocks(self, location, zone, span, op, coords):
        fields = self.fields[location]
        volume = location == "cells"
        weighted = op in ("area-average", "volume-average", "integral")
        if (volume and op in ("area-average", "flux")) or (not volume and op == "volume-average"):
            raise ValueError("incompatible_reduction")
        if op.endswith("-coefficient") or (not volume and coords and not fields.has("SV_CENTROID")):
            if volume:
                raise ValueError("wall_target_required")
            for lo, points, vec in _face_geometry(self.mesh, span.start, span.stop, self.chunk):
                yield lo, lo+len(vec), points, vec, np.linalg.norm(vec, axis=1)*self.depth
            return
        if not volume and weighted and not fields.has("SV_AREA"):
            spans = zone_ranges(self.mesh)
            for _, start, area in face_area_blocks(self.mesh, spans, nci_zones(self.mesh, spans), [zone], self.depth):
                for i in range(0, len(area), self.chunk):
                    weights = area[i:i+self.chunk]
                    yield start+i, start+i+len(weights), None, None, weights
            return
        for lo in range(span.start, span.stop, self.chunk):
            hi = min(span.stop, lo+self.chunk)
            points = weights = None
            if volume and (weighted or coords or op == "mass-average"):
                key = next((k for k in ("SV_VOLUME", "SV_VOL", "SV_CELL_VOLUME") if fields.has(k)), None)
                if (not key and (weighted or op == "mass-average")) or (coords and not fields.has("SV_CENTROID")):
                    weights, points = _cell_geometry(self.mesh, lo, hi, self.chunk)
                elif key:
                    weights = fields.raw(key, lo, hi)
            elif weighted:
                weights = fields.raw("SV_AREA", lo, hi)
                if weights.ndim == 2:
                    weights = np.linalg.norm(weights, axis=1)
            if weights is not None:
                if np.any(weights <= 0):
                    raise ValueError("nonpositive_measure")
                weights *= self.depth
            yield lo, hi, points, None, weights

    def _scan(self, acc, location, zone, span, upstream):
        fields, obs = self.fields[location], acc.obs
        op = obs.reduction
        field = getattr(obs.field, "name", "")
        rate = _FIELDS.get(field, field) in ("SV_FLUX", "SV_HEAT_FLUX")
        if op == "integral" and rate:
            op = "flux"
        coords = re.search(r"\b[xyz]\b", getattr(obs.field, "expression", ""))
        for lo, hi, points, vectors, weights in self._blocks(location, zone, span, op, coords):
            def read(key):
                return fields.get(key, lo, hi)

            if op.endswith("-coefficient"):
                acc.add(_coefficient(obs, fields, lo, hi, points, vectors, self.spec["reference_values"], self.depth))
                continue
            values = _evaluate(obs.field, read, lambda: points if points is not None else _xyz(read("SV_CENTROID")),
                               hi-lo, upstream)
            if op == "mass-average":
                weights = abs(read("SV_FLUX")) if location == "faces" else weights*read("density")
            elif op == "flux":
                values = values*self.rate_scale
                if not rate:
                    flow = read("mass_flow_kg_s")
                    values = values*flow.reshape((-1,) + (1,)*(values.ndim-1))
            acc.add(values, weights if op.endswith("-average") or op == "integral" else None)


def reference_difference(value, reference):
    if isinstance(value, dict):
        if isinstance(reference, dict):
            if len(reference) == 1:
                reference = next(iter(reference.values()))
            elif reference.keys() == value.keys():
                return {k: reference_difference(v, reference[k]) for k, v in value.items()}
            elif len(reference) == len(value):
                return {k: reference_difference(v, r) for (k, v), r in zip(value.items(), reference.values())}
            else:
                raise ValueError("incompatible_reference_zones")
        return {k: reference_difference(v, reference) for k, v in value.items()}
    if type(value) not in (int, float) or type(reference) not in (int, float):
        raise ValueError("scalar_reference_required")
    return _finite(value-reference)


class _Geometry:
    """Convex-cell probes and edge cuts with zone-local linear reconstruction."""
    def __init__(self, engine):
        from scipy.spatial import ConvexHull, cKDTree
        self.limit, self.step, self.steps = engine.limit, engine.step, engine.steps
        self.fields = engine.fields["cells"]
        self.depth = engine.depth
        self.dim = engine.dim
        points, _, _, cells = connectivity(engine.mesh)
        self.vertices = _xyz(points)
        self.zones = _zones(engine.mesh, "cells")
        self.volume, self.centers = _cell_geometry(engine.mesh, 0, len(cells), engine.chunk)
        self.volume *= engine.depth
        self.edges, self.hulls = [], []
        for loops in cells:
            edges = {tuple(sorted((a, b))) for loop in loops for a, b in zip(loop, loop[1:]+loop[:1])}
            self.edges.append(np.array(sorted(edges)))
            ids = np.unique(self.edges[-1])
            hull = ConvexHull(points[ids])
            if not np.isclose(hull.volume*engine.depth, self.volume[len(self.hulls)], rtol=1e-8, atol=0):
                raise ValueError("nonconvex_probe_cell")
            self.hulls.append(hull.equations)
        self.trees = {z: cKDTree(self.centers[s]) for z, s in self.zones.items()}
        self.radius = max(np.linalg.norm(self.vertices[np.unique(e)]-c, axis=1).max()
                          for c, e in zip(self.centers, self.edges))
        self.eps = 128*np.finfo(float).eps*max(self.radius, abs(self.vertices).max())
        self.cache = {}

    def locate(self, p, strict=False):
        if self.dim == 2 and abs(p[2]) > self.eps:
            return None
        matches = []
        for zone, tree in self.trees.items():
            span = self.zones[zone]
            for j in tree.query_ball_point(p, self.radius+self.eps):
                i = span.start+j
                planes = self.hulls[i]
                d = np.max(planes[:, :-1] @ p[:self.dim] + planes[:, -1])
                if d <= self.eps:
                    if strict and d >= -self.eps:
                        raise ValueError("ambiguous_probe_location")
                    matches.append((zone, i))
        if len(matches) > 1 and (strict or len({zone for zone, _ in matches}) > 1):
            raise ValueError("ambiguous_probe_location")
        # Streamlines and lines can cross shared facets. Use deterministic
        # same-zone ownership there, while strict probes reject facet hits.
        return min(matches) if matches else None

    def fit(self, name, zone, i):
        if name in ("x", "y", "z"):
            axis = "xyz".index(name)
            return self.centers[i, axis], np.eye(3)[axis]
        span, tree = self.zones[zone], self.trees[zone]
        if (name, zone) not in self.cache:
            self.cache[name, zone] = self.fields.get(name, span.start, span.stop)
        data = self.cache[name, zone]
        value = data[i-span.start]
        ids = np.atleast_1d(tree.query(self.centers[i], k=min(tree.n, 16))[1])
        offsets = self.centers[ids+span.start]-self.centers[i]
        gradient = np.linalg.lstsq(offsets, data[ids]-value, rcond=None)[0]
        return value, gradient

    def interpolate(self, name, zone, i, p):
        value, gradient = self.fit(name, zone, i)
        return value + (p-self.centers[i]) @ gradient

    def cut(self, target, zone, i):
        if target.kind == "plane":
            normal = _unit(target.normal)
            distance = (self.centers[i]-target.origin_m) @ normal
        else:
            level, gradient = self.fit(target.field, zone, i)
            if np.ndim(level):
                raise ValueError("scalar_isosurface_required")
            if not np.linalg.norm(gradient):
                return None
            normal = _unit(gradient)
            distance = (level-target.value)/np.linalg.norm(gradient)
        edges = self.edges[i]
        a, b = self.vertices[edges[:, 0]], self.vertices[edges[:, 1]]
        da = (a-self.centers[i]) @ normal + distance
        db = (b-self.centers[i]) @ normal + distance
        # Half-open ownership avoids counting a cut coincident with a shared face twice.
        da[abs(da) < self.eps] = 0
        db[abs(db) < self.eps] = 0
        mask = (da < 0) != (db < 0)
        if not mask.any():
            return None
        t = da[mask]/(da[mask]-db[mask])
        q = np.unique(a[mask]+t[:, None]*(b[mask]-a[mask]), axis=0)
        if len(q) < self.dim:
            return None
        center = q.mean(axis=0)
        if self.dim == 2:
            area = np.linalg.norm(q[-1]-q[0])*self.depth
        else:
            u = _unit(q[0]-center)
            v = np.cross(normal, u)
            rel = q-center
            rel = rel[np.argsort(np.arctan2(rel @ v, rel @ u))]
            other = np.roll(rel, -1, axis=0)
            weights = np.linalg.norm(np.cross(rel, other), axis=1)/2
            area = weights.sum()
            if area <= self.eps**2:
                return None
            center += np.average(rel+other, weights=weights, axis=0)/3
        return center, area, normal

    def sample(self, obs, upstream, zone, i, p):
        def read(name):
            return np.asarray([self.interpolate(name, zone, i, p)])
        return _finite(_evaluate(obs.field, read, lambda: p[None, :], 1, upstream))[0]

    def path(self, obs, target, upstream):
        limit = self.limit
        if target.kind == "streamline":
            step = _positive(self.step if self.step is not None else self.radius/10)
            paths = []
            for seed in target.seeds_m:
                p = np.asarray(seed)
                points, values = [], []
                reason = "max_steps"
                for n in range(self.steps+1):
                    found = self.locate(p)
                    if not found:
                        reason = "domain_exit"
                        break
                    if len(points) < limit:
                        points.append(p.tolist())
                        values.append(self.sample(obs, upstream, *found, p).tolist())
                    if n == self.steps:
                        break
                    velocity = self.interpolate("velocity", *found, p)
                    if np.linalg.norm(velocity) <= 1e-14:
                        reason = "stagnation"
                        break
                    mid = p+step/2*_xyz(_unit(velocity)[None, :])[0]
                    found = self.locate(mid)
                    if not found:
                        reason = "domain_exit"
                        break
                    velocity = self.interpolate("velocity", *found, mid)
                    if np.linalg.norm(velocity) <= 1e-14:
                        reason = "stagnation"
                        break
                    p = p+step*_xyz(_unit(velocity)[None, :])[0]
                paths.append(dict(points_m=points, values=values, termination=reason, steps=n))
            return paths
        if target.kind == "point":
            p = np.asarray(target.position_m)
            found = self.locate(p, strict=True)
            if not found:
                raise ValueError("probe_outside_domain")
            value = self.sample(obs, upstream, *found, p).tolist()
            return [value][:limit] if obs.reduction == "sample" else value
        acc = _Reduction(obs, limit)
        points, values, outside = [], [], []
        start = np.asarray(target.start_m)
        count = min(target.samples, limit) if obs.reduction == "sample" else target.samples
        for index in range(count):
            p = start+(target.end_m-start)*(index/(target.samples-1))
            found = self.locate(p)
            if obs.reduction == "sample":
                points.append(p.tolist())
                values.append(self.sample(obs, upstream, *found, p).tolist() if found else None)
                if not found:
                    outside.append(index)
            elif not found:
                raise ValueError("line_outside_domain")
            else:
                acc.add([self.sample(obs, upstream, *found, p)])
        if obs.reduction == "sample":
            return dict(points_m=points, values=values, outside=outside, requested=target.samples)
        return acc.result()

    def execute(self, obs, target, upstream):
        op = obs.reduction
        if target.kind in ("point", "line", "streamline"):
            if op not in ("sample", "min", "max", "quantile") or (target.kind == "streamline" and op != "sample"):
                raise ValueError("incompatible_path_reduction")
            return self.path(obs, target, upstream)
        clip = target.kind == "clip-volume"
        if op.endswith("-coefficient") or (clip and op in ("area-average", "flux")) or (
                not clip and op == "volume-average"):
            raise ValueError("incompatible_geometric_reduction")
        combined = _Reduction(obs, self.limit)
        outputs = {}
        for zone, span in self.zones.items():
            acc = _Reduction(obs, self.limit) if obs.per_zone else combined
            for i in range(span.start, span.stop):
                if clip:
                    p, measure = self.centers[i], self.volume[i]
                    if any((p-plane.origin_m) @ _unit(plane.normal) < 0 for plane in target.planes):
                        continue
                else:
                    cut = self.cut(target, zone, i)
                    if not cut:
                        continue
                    p, measure, normal = cut
                mass = not clip and getattr(obs.field, "name", "") in ("mass_flow_kg_s", "mass", "mass-flow-rate")
                if mass or op in ("flux", "mass-average"):
                    flow = self.interpolate("density", zone, i, p)*measure
                    if not clip:
                        velocity = self.interpolate("velocity", zone, i, p)
                        flow *= velocity @ normal[:len(velocity)]
                value = flow if mass else self.sample(obs, upstream, zone, i, p)
                if op == "flux" and not mass:
                    value *= flow
                weights = None
                if op == "mass-average":
                    weights = np.array([abs(flow)])
                elif op in ("volume-average", "area-average") or (op == "integral" and not mass):
                    weights = np.array([measure])
                acc.add([value], weights)
            if obs.per_zone and acc.count:
                outputs[zone] = acc.result()
        if obs.per_zone and not outputs:
            raise ValueError("empty_target")
        return outputs if obs.per_zone else combined.result()
