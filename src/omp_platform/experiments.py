"""Bounded design generation and observed tradeoffs, not a surrogate or an optimizer verdict."""
import math
from typing import Literal

from pydantic import Field, model_validator

from .tx.simulation_spec import _Strict


class Constraint(_Strict):
    coefficients: dict[str, float] = Field(min_length=1)
    upper: float

    def accepts(self, values):
        total = math.fsum(c*values[key] for key,c in self.coefficients.items())
        return math.isfinite(total) and total <= self.upper


class Goal(_Strict):
    direction: Literal['min', 'max']
    lower: float | None = None
    upper: float | None = None

    @model_validator(mode='after')
    def bounds(self):
        if self.lower is not None and self.upper is not None and self.lower > self.upper:
            raise ValueError('inverted objective bounds')
        return self


class Sampling(_Strict):
    method: Literal['lhs', 'sobol']
    seed: int = Field(ge=0, lt=2**32)
    count: int = Field(ge=2, le=256)
    scale: float = Field(default=1., gt=0)
    constraints: list[Constraint] = Field(default_factory=list, max_length=64)
    goals: dict[str, Goal] = Field(min_length=1)

    def generate(self, variables, objectives):
        import scipy
        from scipy.stats import qmc
        keys = sorted(variables)
        if not keys or len(keys)>64 or not self.goals.keys() <= objectives.keys():
            raise ValueError('require 1–64 variables and named objectives')
        if any(not c.coefficients.keys() <= variables.keys() or not any(c.coefficients.values())
               for c in self.constraints):
            raise ValueError('constraint must bind known nonzero controls')
        if any(v.minimum>=v.maximum for v in variables.values()):
            raise ValueError('sampling needs positive spans')
        if self.method=='sobol':
            if self.count & (self.count-1):
                raise ValueError('Sobol count must be a power of two')
            unit = qmc.Sobol(len(keys),scramble=True,seed=self.seed).random_base2(self.count.bit_length()-1)
        else:
            unit = qmc.LatinHypercube(len(keys), seed=self.seed).random(self.count)
        values = qmc.scale(unit, [variables[k].minimum for k in keys], [variables[k].maximum for k in keys])
        accepted, rejected = [], []
        for i, x in enumerate(values.tolist()):
            item = dict(name=f'sample-{i:03d}', scale=self.scale, values=dict(zip(keys,x,strict=True)))
            reasons = [f'constraint:{n}' for n,c in enumerate(self.constraints) if not c.accepts(item['values'])]
            for k,v in item['values'].items():
                if variables[k].field in ('mass_flow_kg_s','temperature_k','velocity_m_s') and v<=0:
                    reasons.append('nonpositive_inlet_or_temperature:'+k)
            if reasons:
                rejected.append(dict(item, reasons=reasons))
            else:
                accepted.append(item)
        if not accepted:
            raise ValueError('no feasible sample in fixed draw budget')
        return accepted, dict(scipy=scipy.__version__, variable_order=keys, rejected=rejected)


def screen(rows, goals):
    """Never rank missing, incomparable or iteration-unstable observations."""
    vectors, excluded = {}, {}
    for name,row in rows.items():
        if row['state']!='qualified':
            excluded[name]=row['state']
            continue
        metrics = row['objectives']
        if not all(metrics.get(k,{}).get('iteration_ok') for k in goals):
            excluded[name]='iteration_not_established'
            continue
        losses = []
        for key,goal in goals.items():
            value = metrics[key]['value']
            if (not math.isfinite(value) or goal.lower is not None and value<goal.lower
                    or goal.upper is not None and value>goal.upper):
                excluded[name]='objective_constraint:'+key
                break
            losses.append(value if goal.direction=='min' else -value)
        else:
            vectors[name] = losses
    groups = {rows[n]['screening_key'] for n in vectors}
    def dominates(a,b):
        return a!=b and all(x<=y for x,y in zip(a,b,strict=True))
    front = [name for name,v in vectors.items() if not any(dominates(w,v) for w in vectors.values())] if len(groups)==1 else []
    return dict(observed_pareto=front, excluded=excluded, feasible=len(vectors), planned=len(rows),
                comparable=len(groups)==1, qualified=sum(r['state']=='qualified' for r in rows.values()),
                recommendation=None, requires_grid_validation_and_independent_confirmation=True)
