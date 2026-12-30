"""SI domain plans and a file-only FreeCADCmd worker protocol.

Flow is along +X. Planar boundary measures use one metre of reference depth.
Lengths (including centre coordinates) are given in the template's unit.
"""
from __future__ import annotations

from contextlib import contextmanager
import hashlib
import json
import math
import os
from pathlib import Path
import shutil
import signal
import subprocess
from tempfile import TemporaryDirectory
import time
from typing import Annotated, Literal, Self

from pydantic import BaseModel, ConfigDict, Field, PositiveFloat, TypeAdapter, field_validator, model_validator

from omp_platform.jobs.batch_runner import _attach_windows_job_object, _close_windows_job_object
from omp_platform.security import build_minimal_env, resolve_confined_path
from omp_platform.security.paths import file_stamp
from omp_platform.verdicts import MECHANICAL_MAX_VERDICT, Verdict
from .step_audit import audit_step_file


class _Frozen(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, allow_inf_nan=False, strict=True)


class FreeCADProbe(_Frozen):
    available: bool = False
    status: Literal["available", "unavailable"] = "unavailable"
    verdict: Verdict = Verdict.UNKNOWN
    reason: str = "freecadcmd_not_found"
    executable: str | None = None


def probe_freecad_capability(executable=None) -> FreeCADProbe:
    """Discover the executable only. No licence, CAD import or fallback."""
    candidate = (shutil.which("freecadcmd") or shutil.which("FreeCADCmd.exe")
                 if executable is None else executable)
    if candidate:
        path = Path(candidate)
        if (path.is_file() and os.access(path, os.X_OK)
                and (os.name != "nt" or path.suffix.lower() == ".exe")):
            if os.name == "nt":
                import ctypes
                binary_type = ctypes.c_ulong()
                if not ctypes.windll.kernel32.GetBinaryTypeW(str(path.resolve()), ctypes.byref(binary_type)):
                    return FreeCADProbe()
            return FreeCADProbe(available=True, status="available", reason="ok",
                                executable=str(path.resolve()), verdict=MECHANICAL_MAX_VERDICT)
    return FreeCADProbe()


class _Template(_Frozen):
    unit: Literal["m", "mm", "in"] = "m"
    dimension: Literal[3] = 3

    @field_validator("dimension", mode="before")
    @classmethod
    def integer_dimension(cls, value):
        if type(value) is not int:
            raise ValueError("expected integer dimension")
        return value

    def compile(self) -> ParametricDomainPlan:
        return compile_domain_plan(self.template_id, **self.model_dump(exclude={"template_id"}))


class _Channel(_Template):
    dimension: Literal[2, 3] = 3
    depth: PositiveFloat | None = None

    @model_validator(mode="after")
    def depth_matches_dimension(self) -> Self:
        if (self.dimension == 3) != (self.depth is not None):
            raise ValueError("depth required exclusively for 3D")
        return self


class RectangularDuct(_Channel):
    template_id: Literal["rectangular_duct"] = "rectangular_duct"
    length: PositiveFloat
    height: PositiveFloat


class CircularPipe(_Template):
    template_id: Literal["circular_pipe"] = "circular_pipe"
    length: PositiveFloat
    diameter: PositiveFloat


class StepChannel(_Channel):
    template_id: Literal["step_channel"] = "step_channel"
    upstream_length: PositiveFloat
    downstream_length: PositiveFloat
    inlet_height: PositiveFloat
    outlet_height: PositiveFloat

    @model_validator(mode="after")
    def require_step(self) -> Self:
        if self.inlet_height == self.outlet_height:
            raise ValueError("zero step height")
        return self


class EnclosureWithObstacle(_Channel):
    template_id: Literal["enclosure_with_obstacle"] = "enclosure_with_obstacle"
    length: PositiveFloat
    height: PositiveFloat
    shape: Literal["circle", "square"]
    size: PositiveFloat  # diameter or side
    center_x: PositiveFloat
    center_y: PositiveFloat
    center_z: PositiveFloat | None = None
    obstacle_depth: PositiveFloat | None = None

    @model_validator(mode="after")
    def clearance(self) -> Self:
        axes = [(self.center_x, self.size, self.length), (self.center_y, self.size, self.height)]
        if self.dimension == 3:
            if self.center_z is None or self.obstacle_depth is None:
                raise ValueError("3D obstacle requires center_z and obstacle_depth")
            axes.append((self.center_z, self.obstacle_depth, self.depth))
        elif self.center_z is not None or self.obstacle_depth is not None:
            raise ValueError("unexpected out-of-plane obstacle dimensions")
        if any(c - span / 2 <= 0 or c + span / 2 >= limit for c, span, limit in axes):
            raise ValueError("obstacle requires positive clearance on every side")
        return self


class ConcentricCHT(_Template):
    template_id: Literal["concentric_cht"] = "concentric_cht"
    length: PositiveFloat
    inner_diameter: PositiveFloat
    outer_diameter: PositiveFloat

    @model_validator(mode="after")
    def require_shell(self) -> Self:
        if self.inner_diameter >= self.outer_diameter:
            raise ValueError("nonpositive shell thickness")
        return self


_TEMPLATES = TypeAdapter(Annotated[
    RectangularDuct | CircularPipe | StepChannel | EnclosureWithObstacle | ConcentricCHT,
    Field(discriminator="template_id"),
])


class Dimension(_Frozen):
    name: str
    value_m: PositiveFloat
    rel_tol: float = 1e-4
    abs_tol_m: float = 1e-6


class Port(_Frozen):
    name: str
    role: Literal["inlet", "outlet", "shared_interface"]
    area_m2: PositiveFloat
    normal: tuple[float, float, float] | Literal["radial"]


class Region(_Frozen):
    role: Literal["fluid", "solid"]
    volume_m3: PositiveFloat | None = None
    area_m2: PositiveFloat | None = None


class ParametricDomainPlan(_Frozen):
    template_id: str
    dimension: Literal[2, 3]
    coord_unit: Literal["m"] = "m"
    shape: Literal["circle", "square"] | None = None
    expected_extents_m: tuple[PositiveFloat, PositiveFloat, float]
    expected_volume_m3: PositiveFloat | None
    expected_area_m2: PositiveFloat | None
    expected_dimensions_m: tuple[Dimension, ...]
    expected_ports: tuple[Port, ...]
    expected_regions: tuple[Region, ...]

    @property
    def parameters_m(self) -> dict[str, float]:
        return {d.name: d.value_m for d in self.expected_dimensions_m}

    @property
    def plan_digest(self) -> str:
        encoded = json.dumps(self.model_dump(mode="json"), sort_keys=True, allow_nan=False,
                             separators=(",", ":"))
        return hashlib.sha256(encoded.encode()).hexdigest()

    @property
    def worker_payload(self) -> dict:
        # Fresh JSON values avoid exposing mutable state from a frozen plan.
        return dict(template_id=self.template_id, dimension=self.dimension, shape=self.shape,
                    parameters_m=self.parameters_m, coord_unit="m", plan_digest=self.plan_digest)

    def validate_binding(self) -> None:
        args = self.parameters_m
        if self.shape is not None:
            args["shape"] = self.shape
        if self != compile_domain_plan(self.template_id, dimension=self.dimension, **args):
            raise ValueError("invalid_domain_plan")


def compile_domain_plan(template_id: str, **parameters) -> ParametricDomainPlan:
    """Validate in source units and again in SI before computing geometric invariants."""
    spec = _TEMPLATES.validate_python(dict(template_id=template_id, **parameters))
    factor = {"m": 1., "mm": .001, "in": .0254}[spec.unit]
    lengths = spec.model_dump(exclude={"unit", "dimension", "template_id", "shape"}, exclude_none=True)
    values = {k: v * factor for k, v in lengths.items()}
    spec = _TEMPLATES.validate_python({**spec.model_dump(), **values, "unit": "m"})
    regions, interfaces = [], []
    area = volume = None
    if isinstance(spec, (CircularPipe, ConcentricCHT)):
        length = spec.length
        inner = spec.diameter if isinstance(spec, CircularPipe) else spec.inner_diameter
        height = depth = spec.outer_diameter if isinstance(spec, ConcentricCHT) else inner
        inlet = outlet = math.pi * inner * inner / 4
        volume = inlet * length
        regions.append(Region(role="fluid", volume_m3=volume))
        if isinstance(spec, ConcentricCHT):
            shell = math.pi * (height - inner) * (height + inner) * length / 4
            regions.append(Region(role="solid", volume_m3=shell))
            volume += shell
            interfaces.append(Port(name="fluid_solid", role="shared_interface",
                                   normal="radial", area_m2=math.pi * inner * length))
    else:
        depth = spec.depth or 0.
        if isinstance(spec, StepChannel):
            length = spec.upstream_length + spec.downstream_length
            height = max(spec.inlet_height, spec.outlet_height)
            inlet, outlet = spec.inlet_height, spec.outlet_height
            section = inlet * spec.upstream_length + outlet * spec.downstream_length
        else:
            length, height = spec.length, spec.height
            inlet = outlet = height
            section = length * height
        if spec.dimension == 3:
            inlet *= depth
            outlet *= depth
            volume = section * depth
        else:
            area = section
        if isinstance(spec, EnclosureWithObstacle):
            cut = spec.size * spec.size * (math.pi / 4 if spec.shape == "circle" else 1.)
            if spec.dimension == 3:
                volume -= cut * spec.obstacle_depth
            else:
                area -= cut
        regions.append(Region(role="fluid", volume_m3=volume, area_m2=area))

    return ParametricDomainPlan(
        template_id=template_id, dimension=spec.dimension, shape=getattr(spec, "shape", None),
        expected_extents_m=(length, height, depth), expected_volume_m3=volume, expected_area_m2=area,
        expected_dimensions_m=tuple(Dimension(name=k, value_m=v) for k, v in values.items()),
        expected_ports=(Port(name="inlet", role="inlet", area_m2=inlet, normal=(-1., 0., 0.)),
                        Port(name="outlet", role="outlet", area_m2=outlet, normal=(1., 0., 0.)),
                        *interfaces),
        expected_regions=tuple(regions),
    )


# Fixed FreeCAD macro. No user text is interpolated as code. OCCT uses mm.
_MACRO = """
import json
from pathlib import Path
import FreeCAD as App
import Part

job = json.loads(Path("request.json").read_bytes())
p = {k: v * 1000 for k, v in job["parameters_m"].items()}
kind = job["template_id"]
V = App.Vector

def pipe(d):
    return Part.makeCylinder(d / 2, p["length"], V(0,0,0), V(1,0,0))

def profile(points):
    wire = Part.makePolygon([V(x,y,0) for x,y in points + points[:1]])
    return Part.Face(wire)

if kind == "circular_pipe":
    domain = pipe(p["diameter"])
elif kind == "concentric_cht":
    fluid = pipe(p["inner_diameter"])
    solid = pipe(p["outer_diameter"]).cut(fluid)
    domain = Part.makeCompound([fluid, solid])
else:
    if kind == "step_channel":
        x = p["upstream_length"]
        end = x + p["downstream_length"]
        a, b = p["inlet_height"], p["outlet_height"]
        domain = profile([(0,0), (end,0), (end,b), (x,b), (x,a), (0,a)])
    else:
        domain = Part.makePlane(p["length"], p["height"])
    if job["dimension"] == 3:
        domain = domain.extrude(V(0,0,p["depth"]))
    if kind == "enclosure_with_obstacle":
        x, y, r = p["center_x"], p["center_y"], p["size"] / 2
        z = p.get("center_z", 0) - p.get("obstacle_depth", 0) / 2
        if job["shape"] == "circle":
            tool = Part.Face(Part.Wire([Part.makeCircle(r, V(x,y,z))]))
        else:
            tool = Part.makePlane(2*r, 2*r, V(x-r,y-r,z))
        if job["dimension"] == 3:
            tool = tool.extrude(V(0,0,p["obstacle_depth"]))
        domain = domain.cut(tool)
if domain.isNull() or not domain.isValid():
    raise ValueError("invalid domain")
domain.exportStep(job["output_step"])
"""


class DraftResult(_Frozen):
    status: Literal["generated", "unavailable", "failed"]
    verdict: Verdict
    reason: str
    plan_digest: str
    draft_path: Path | None = None
    draft_sha256: str | None = None
    length_unit: str | None = None


def project_root(project_dir) -> Path:
    path = Path(project_dir).absolute()
    if ".." in path.parts or "inputs" in (s.lower() for s in path.parts):
        raise ValueError("invalid_project_dir")
    root = resolve_confined_path(path, [path.anchor], must_exist=True)
    marker = resolve_confined_path("project.json", [root], must_exist=True)
    data = json.loads(marker.read_bytes())
    if not root.is_dir() or not isinstance(data, dict) or data.get("project_slug") != root.name:
        raise ValueError("invalid_project_dir")
    return root


def valid_step(plan, audit) -> bool:
    entities = audit["entities"]
    if audit["length_unit"] not in ("m", "mm", "inch") or not entities["ADVANCED_FACE"]:
        return False
    if plan.dimension == 2:
        # A planar OCC face is exported as one OPEN_SHELL, never a solid.
        return (audit["reason"] == "open_shell_only_no_solid_body"
                and entities["OPEN_SHELL"] == entities["ADVANCED_FACE"] == 1)
    # OCCT may encode an assembly as SHELL_BASED_SURFACE_MODEL per body.
    # Never add shell counts to BREP counts (a void has its own shell).
    bodies = entities["MANIFOLD_SOLID_BREP"] + entities["BREP_WITH_VOIDS"]
    return (audit["verdict"] == MECHANICAL_MAX_VERDICT.value and not entities["OPEN_SHELL"]
            and (bodies or entities["CLOSED_SHELL"]) == len(plan.expected_regions))


def _run_worker(command, directory, timeout):
    proc = subprocess.Popen(command, cwd=directory, shell=False, env=build_minimal_env(),
                            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                            start_new_session=os.name != "nt")
    handle = _attach_windows_job_object(proc.pid)
    try:
        if os.name == "nt" and not handle:
            raise OSError("freecad_job_unavailable")
        return proc.wait(timeout=timeout)
    finally:
        _close_windows_job_object(handle)
        if proc.poll() is None:
            if os.name != "nt":
                try:
                    os.killpg(proc.pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
            proc.kill()
            proc.wait()


@contextmanager
def _worker_directory(work):
    temp = TemporaryDirectory(dir=work, prefix=".freecad-")
    try:
        yield Path(temp.name)
    finally:
        # KILL_ON_JOB_CLOSE initiates asynchronous descendant exit. The parent
        # can be reaped while Windows still holds a child's working directory.
        for delay in (0., .02, .05, .1, .25, .5, 1.):
            if delay:
                time.sleep(delay)
            try:
                temp.cleanup()
                break
            except PermissionError as exc:
                if getattr(exc, "winerror", None) != 32:
                    raise
        else:
            temp.cleanup()  # Persistent locks must surface to the caller.


def generate_geometry_draft(plan, project_dir, *, executable=None, worker_args=None,
                            timeout_s=60.0) -> DraftResult:
    """Custom worker argv is followed by the absolute path to request.json."""
    plan.validate_binding()
    if not math.isfinite(timeout_s) or timeout_s <= 0:
        raise ValueError("invalid_timeout")
    probe = probe_freecad_capability(executable)
    digest = plan.plan_digest
    if not probe.available:
        return DraftResult(status="unavailable", verdict=Verdict.UNKNOWN, reason=probe.reason, plan_digest=digest)
    root = project_root(project_dir)
    work = resolve_confined_path("work/geometry", [root], must_exist=True)
    target = resolve_confined_path(f"{plan.template_id}-{digest[:16]}.step", [work])
    if target.exists():
        raise FileExistsError("geometry_draft_exists")

    def failed(reason):
        return DraftResult(status="failed", verdict=Verdict.FAIL, reason=reason, plan_digest=digest)

    with _worker_directory(work) as directory:
        request = directory / "request.json"
        draft = directory / "domain.step"
        request.write_text(json.dumps(dict(plan.worker_payload, output_step=str(draft)), allow_nan=False),
                           encoding="utf-8")
        if worker_args is None:
            macro = directory / "build.FCMacro"
            macro.write_text(_MACRO, encoding="utf-8")
            args = [str(macro)]
        else:
            if executable is None or not isinstance(worker_args, (tuple, list)):
                raise ValueError("explicit_worker_required")
            args = [*worker_args, str(request)]
        try:
            code = _run_worker([probe.executable, *args], directory, timeout_s)
        except subprocess.TimeoutExpired:
            return failed("freecad_timeout")
        except OSError:
            return failed("freecad_launch_failed")
        if code:
            return failed("freecad_worker_failed")
        resolve_confined_path(draft, [root])
        if not draft.is_file():
            return failed("missing_geometry_draft")
        file_stamp(draft, exclusive=True)
        audit = audit_step_file(draft)
        if not valid_step(plan, audit):
            return failed("invalid_geometry_draft")
        resolve_confined_path(target, [root])
        os.link(draft, target)
        return DraftResult(status="generated", verdict=MECHANICAL_MAX_VERDICT, reason="ok",
                           plan_digest=digest, draft_path=target, draft_sha256=audit["sha256"],
                           length_unit=audit["length_unit"])
