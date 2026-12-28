"""Resolve a bounded SI engineering brief or reproduce an explicitly archived network setup."""
from dataclasses import dataclass
from decimal import Decimal
from hashlib import sha256
import math
from pathlib import Path
import re
from typing import Literal

from pydantic import Field

from ..eval.holdout import Digest
from ..geometry.pipe_ports import recognize_ports
from ..meshing.flow_project import Controls, Network
from ..post.internal_reference import committed
from ..security import resolve_confined_path
from ..store import sha256_file
from .workflow import _Strict, digest


class Source(_Strict):
    path: str
    sha256: Digest

    def resolve(self, root):
        if not self.path or Path(self.path).anchor or ".." in Path(self.path).parts:
            raise ValueError("relative_design_paths_required")
        p = resolve_confined_path(self.path, [root], must_exist=True)
        if not p.is_file() or sha256_file(p) != self.sha256:
            raise ValueError("design_source_changed")
        return p


class Refinement(_Strict):
    ratio: float = Field(gt=1)
    surface_factor: float = Field(default=1., gt=0)


class Design(_Strict):
    version: Literal[1]
    role: Literal["development", "regression", "delivery"]
    interpretation: Literal["engineering_zh", "archived_controls"]
    prompt: Source
    settings: Source
    step: Source
    refinements: list[Refinement] = Field(min_length=2, max_length=2)


_NUMBER = r"([+-]?(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)(?:[eE][+-]?[0-9]+)?)"


def _number(token):
    value = float(token)
    if not math.isfinite(value) or (value == 0 and not Decimal(token).is_zero()):
        raise ValueError("unrepresentable_engineering_value")
    return value


def interpret(task, settings):
    """Full sentence matching. No discarded clauses, silent overrides or inferred SI units."""
    lines = [s.strip() for s in re.split(r"[。\n]", task) if s.strip()]
    if not lines or lines.pop(0) != "请用 SST k-omega 计算三维等温不可压管网的压降和分流比":
        raise ValueError("unsupported_network_request")
    fields = {}
    inlets = []
    for line in lines:
        match = re.fullmatch(rf"入口中心为\({_NUMBER},\s*{_NUMBER},\s*{_NUMBER}\) m，法向流入速度为 {_NUMBER} m/s", line)
        if match:
            x,y,z,speed = map(_number,match.groups())
            inlets.append(dict(center_m=[x,y,z],speed_m_s=speed))
            continue
        for key, pattern in (
                ("unit", r"STEP 为单一流体实体，长度单位为 (mm|cm|m)"),
                ("medium", rf"密度为 {_NUMBER} kg/m³，动力黏度为 {_NUMBER} Pa·s"),
                ("turbulence", rf"湍流强度为 {_NUMBER}%，湍流黏度比为 {_NUMBER}"),
                ("remaining", rf"其余 ([1-9][0-9]*) 个圆形端口均为出口，表压为 {_NUMBER} Pa")):
            if match := re.fullmatch(pattern,line):
                if key in fields:
                    raise ValueError("duplicate_engineering_condition")
                fields[key] = match.groups()
                break
        else:
            raise ValueError("unrecognized_engineering_condition")
    if len(fields) != 4 or not inlets:
        raise ValueError("missing_engineering_condition")
    rho,mu = map(_number,fields["medium"])
    intensity,ratio = map(_number,fields["turbulence"])
    count,pressure = fields["remaining"]
    passage = settings.get("passage")
    if (not isinstance(passage,dict) or {"ports","outlet_count"} & passage.keys()
            or {"density_kg_m3","viscosity_pa_s","intensity","viscosity_ratio"} & settings.keys()):
        raise ValueError("physical_conditions_must_have_one_source")
    ports = dict(input_unit=fields["unit"][0], inlets=inlets, outlets=dict(gauge_pressure_Pa=_number(pressure)))
    return dict(settings, density_kg_m3=rho, viscosity_pa_s=mu, intensity=intensity/100,
                viscosity_ratio=ratio, passage=dict(passage,ports=ports,outlet_count=int(count)))


def family(base, refinements):
    cfg = Controls.model_validate(base)
    p = cfg.passage
    if (not isinstance(p,Network) or p.rim_segments is None or not cfg.resources.min_free_disk_gb
            or not cfg.resources.max_wall_seconds):
        raise ValueError("explicit_network_rims_disk_and_time_limits_required")
    depth = cfg.first_height_m*(p.growth**p.layers-1)/(p.growth-1)
    levels = [cfg]
    previous = 1.
    for refine in refinements:
        old = levels[-1].passage
        n = math.ceil(p.layers*refine.ratio)
        rim = math.ceil(p.rim_segments*refine.ratio)
        size = p.size_ratio/refine.ratio*refine.surface_factor
        if (refine.ratio <= previous or n <= old.layers or rim <= old.rim_segments
                or size >= old.size_ratio or n > 100 or rim > 4096):
            raise ValueError("insufficient_requested_refinement")
        growth = p.growth**(p.layers/n)
        h = depth*(growth-1)/(growth**n-1)
        row = cfg.model_dump(exclude_none=True)
        row["passage"].update(layers=n,growth=growth,size_ratio=size,rim_segments=rim)
        row["first_height_m"] = h
        levels.append(Controls.model_validate(row))
        previous = refine.ratio
    return [level.model_dump(exclude_none=True) for level in levels]


@dataclass
class NetworkDesign:
    request: Design
    plan: dict
    prompt: Path
    step: Path

    def check(self, root):
        for src in (self.request.prompt,self.request.step,self.request.settings):
            src.resolve(root)


def design(root, request, pin):
    raw = committed(Path(request),pin)
    spec = Design.model_validate(raw)
    if type(raw["version"]) is not int or (spec.interpretation == "archived_controls" and spec.role != "regression"):
        raise ValueError("archived_controls_only_for_regression")
    prompt, step, settings = (src.resolve(root) for src in (spec.prompt, spec.step, spec.settings))
    if len({prompt,step,settings}) != 3 or step.suffix.lower() not in (".stp",".step"):
        raise ValueError("distinct_task_settings_and_step_required")
    task = prompt.read_bytes()
    if sha256(task).hexdigest() != spec.prompt.sha256 or not task.decode("utf-8-sig").strip():
        raise ValueError("missing_or_changed_task")
    base = committed(settings,spec.settings.sha256)
    if not isinstance(base,dict):
        raise ValueError("missing_numerical_settings")
    if spec.interpretation == "engineering_zh":
        base = interpret(task.decode("utf-8-sig"),base)
    grids = family(base,spec.refinements)
    p = Controls.model_validate(grids[0]).passage
    geo = recognize_ports(step,p.ports,outlet_count=p.outlet_count,tolerance_m=p.tolerance_m)
    if geo["step_sha256"] != spec.step.sha256:
        raise ValueError("changed_network_geometry")
    plan = dict(scope="steady_network_design_v1", role=spec.role, request_sha256=pin,
                interpretation=spec.interpretation, prompt_sha256=spec.prompt.sha256,
                settings_sha256=spec.settings.sha256, geometry=geo, controls=grids,
                controls_sha256=[digest(row) for row in grids],
                required_checks=["native_mesh","grid_ratios","steady_solve","convergence",
                                 "y_plus","gci","transient_restart","three_time_levels",
                                 "long_window","independent_experiment","figures"])
    result = NetworkDesign(spec,plan,prompt,step)
    result.check(root)
    return result
