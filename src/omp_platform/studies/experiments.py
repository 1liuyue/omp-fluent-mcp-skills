"""Bounded design generation and observed tradeoffs, not a surrogate or an optimizer verdict."""
import math
from typing import Literal

from pydantic import Field, model_validator

from ..tx.simulation_spec import _Strict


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


def propose_next_batch(
    *,
    variables: dict,
    observed: list[dict],
    objective: str,
    direction: Literal['min', 'max'] = 'min',
    batch_size: int = 4,
    constraints: list[Constraint] | None = None,
    exploration_weight: float = 0.35,
    pool_size: int = 256,
    seed: int = 42,
) -> dict:
    """Propose next batch of candidate design points via pure SciPy RBF surrogate + Maximin exploration.

    Advisory only: every proposed point still requires independent high-fidelity solving and human approval.
    """
    import numpy as np
    from scipy.interpolate import RBFInterpolator
    from scipy.spatial.distance import cdist
    from scipy.stats import qmc

    if direction not in ('min', 'max'):
        raise ValueError(f"direction must be 'min' or 'max', got {direction!r}")
    if isinstance(batch_size, bool) or not isinstance(batch_size, int) or not 1 <= batch_size <= 64:
        raise ValueError('batch_size must be an integer in [1, 64]')
    if isinstance(exploration_weight, bool) or not isinstance(exploration_weight, (int, float)) or not 0.0 <= float(exploration_weight) <= 1.0:
        raise ValueError('exploration_weight must be in [0, 1]')
    keys = sorted(variables)
    if not keys or len(keys) > 64:
        raise ValueError('require 1-64 variables')
    lows = np.array([float(variables[k].minimum) for k in keys], dtype=np.float64)
    highs = np.array([float(variables[k].maximum) for k in keys], dtype=np.float64)
    spans = highs - lows
    if not np.all(np.isfinite(spans)) or np.any(spans <= 0):
        raise ValueError('all variables require finite positive spans')

    active_constraints = list(constraints or [])
    pool_raw = qmc.LatinHypercube(len(keys), seed=seed).random(max(int(pool_size), batch_size * 8))
    pool_phys = lows + pool_raw * spans
    feasible_mask = []
    for row in pool_phys.tolist():
        pt = dict(zip(keys, row, strict=True))
        ok = all(c.accepts(pt) for c in active_constraints)
        if ok:
            for k, v in pt.items():
                if getattr(variables[k], 'field', None) in ('mass_flow_kg_s', 'temperature_k', 'velocity_m_s') and v <= 0:
                    ok = False
                    break
        feasible_mask.append(ok)
    pool_unit = pool_raw[np.array(feasible_mask, dtype=bool)]
    if len(pool_unit) < batch_size:
        raise ValueError('insufficient_feasible_candidates_in_pool')

    obs_x: list[list[float]] = []
    obs_y: list[float] = []
    for item in observed:
        vals = item.get('values') or {}
        metrics = item.get('metrics') or {}
        if objective not in metrics or not all(k in vals for k in keys):
            continue
        y_val = metrics[objective]
        if isinstance(y_val, bool) or not isinstance(y_val, (int, float)) or not math.isfinite(float(y_val)):
            continue
        x_vec = [(float(vals[k]) - lows[i]) / spans[i] for i, k in enumerate(keys)]
        if not all(math.isfinite(x) for x in x_vec):
            continue
        obs_x.append(x_vec)
        obs_y.append(float(y_val) if direction == 'min' else -float(y_val))

    use_surrogate = len(obs_x) >= len(keys) + 2
    surrogate_fallback: str | None = None
    if use_surrogate:
        X_arr = np.asarray(obs_x, dtype=np.float64)
        y_arr = np.asarray(obs_y, dtype=np.float64)
        try:
            rbf = RBFInterpolator(X_arr, y_arr, kernel='thin_plate_spline', smoothing=1e-6)
            pred_loss = rbf(pool_unit)
            if not np.all(np.isfinite(pred_loss)):
                raise np.linalg.LinAlgError('non_finite_rbf_prediction')
            p_min, p_max = float(np.min(pred_loss)), float(np.max(pred_loss))
            exploit_score = (p_max - pred_loss) / max(p_max - p_min, 1e-12)
        except np.linalg.LinAlgError:
            use_surrogate = False
            surrogate_fallback = 'ill_conditioned_design_matrix'
            exploit_score = np.zeros(len(pool_unit), dtype=np.float64)
    else:
        X_arr = np.asarray(obs_x, dtype=np.float64) if obs_x else np.empty((0, len(keys)), dtype=np.float64)
        exploit_score = np.zeros(len(pool_unit), dtype=np.float64)

    selected_indices: list[int] = []
    chosen_unit = X_arr.copy()
    w_exp = 1.0 if not use_surrogate else float(exploration_weight)
    w_exploit = 1.0 - w_exp
    for _ in range(batch_size):
        if len(chosen_unit) > 0:
            min_dists = np.min(cdist(pool_unit, chosen_unit), axis=1)
        else:
            min_dists = np.linalg.norm(pool_unit - 0.5, axis=1)
        d_max = float(np.max(min_dists))
        explore_score = min_dists / max(d_max, 1e-12)
        combined = w_exploit * exploit_score + w_exp * explore_score
        for idx in selected_indices:
            combined[idx] = -np.inf
        best_idx = int(np.argmax(combined))
        selected_indices.append(best_idx)
        chosen_unit = np.vstack([chosen_unit, pool_unit[best_idx : best_idx + 1]])

    candidates = []
    for rank, idx in enumerate(selected_indices, start=1):
        phys = lows + pool_unit[idx] * spans
        candidates.append(
            {
                'name': f'next-{rank:02d}',
                'values': {k: float(phys[i]) for i, k in enumerate(keys)},
            }
        )
    out = {
        'strategy': 'rbf_maximin_hybrid' if use_surrogate else 'maximin_space_filling',
        'objective': objective,
        'direction': direction,
        'observed_count': len(obs_x),
        'candidates': candidates,
        'surrogate_advisory_only': True,
        'requires_high_fidelity_verification': True,
    }
    if surrogate_fallback is not None:
        out['surrogate_fallback'] = surrogate_fallback
    return out
