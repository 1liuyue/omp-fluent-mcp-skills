"""Match a frozen time-mean prediction to its externally registered port stations."""
from pathlib import Path

from pydantic import BaseModel, ConfigDict, Field

from ..convergence.transient_metrics import port_zones
from ..eval.holdout import Digest, Key, Ledger, _bound, assess_holdout


class Trial(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")
    plan: str
    plan_sha256: Digest
    case: Key
    stations: dict[Key, Digest] = Field(min_length=2)
    responses: dict[Key, str] = Field(min_length=1)


def bind_trial(trial, registry, fine, digest):
    case = registry.cases[trial.case]
    reg = case.registration
    if (case.role != "blind" or not reg or case.problem_sha256 != fine["physical_sha256"]
            or reg.instrument is not None or reg.targets.keys() != trial.responses.keys()):
        raise ValueError("independent_trial_does_not_match_run")
    spec = fine["spec"]
    conditions = {spec["bindings"][k]["zone"]: v for k,v in spec["boundaries"].items()}
    feeds, exits = port_zones(conditions)
    if (len(set(trial.stations.values())) != len(trial.stations)
            or len(set(trial.responses.values())) != len(trial.responses)):
        raise ValueError("duplicated_trial_station_or_response")
    supported = {f"drop_pa:{a}:{b}":("pressure_drop",[a,b]) for a in feeds for b in exits}
    if len(exits) > 1:
        supported.update({"split:"+z:("split",[z,*(x for x in exits if x != z)]) for z in exits})
    used = set()
    for name, key in trial.responses.items():
        if key not in supported:
            raise ValueError("unsupported_port_observable")
        target = reg.targets[name]
        quantity, zones = supported[key]
        used.update(zones)
        stations = [trial.stations[z] for z in zones]
        definition = dict(method="time_mean_of_port_metric_v1", metric=key, station_sha256s=stations,
                          protocol_sha256=registry.sources[reg.source].protocol_sha256,
                          snapshot_sha256=fine["snapshot_file_sha256"])
        if (target.quantity != quantity or target.station_sha256s != stations
                or target.definition_sha256 != digest(definition)):
            raise ValueError("incompatible_trial_definition")
    if used != trial.stations.keys():
        raise ValueError("unexpected_trial_stations")
    return trial.model_dump()


def experiment(plan, evidence, root: Path, digest, *, ledger=None, ledger_pin=None, release=None):
    """A release is explicit. Never open it until the public ledger matches the computed forecast."""
    trial = plan["trial"]
    if trial is None:
        if any(arg is not None for arg in (release,ledger,ledger_pin)):
            raise ValueError("release_requires_registered_blind_trial")
        return dict(status="not_registered",compared=False)
    from ..security import resolve_confined_path
    registered = resolve_confined_path(trial["plan"],[root],must_exist=True)
    fine = evidence["transient"]["levels"][-1]
    values = {k:fine["metrics"][response]["mean"] for k,response in trial["responses"].items()}
    prediction = dict(case=trial["case"],number=1,predictions=values,
                      receipt_sha256=digest(dict(plan_sha256=digest(plan), receipt_sha256=fine["receipt_sha256"],
                                                 history_sha256=fine["time_history_sha256"])))
    if ledger is None and ledger_pin is None and release is None:
        return dict(status="sealed",compared=False,prediction=prediction)
    if ledger is None or ledger_pin is None or release is None:
        raise ValueError("explicit_first_ledger_pin_and_release_required")
    first = _bound(ledger,ledger_pin,Ledger)
    matched = [a for a in first.attempts if a.case == trial["case"]]
    if len(matched) != 1 or matched[0].model_dump(exclude_none=True) != prediction:
        raise ValueError("first_ledger_does_not_match_prediction")
    result = assess_holdout(registered,trial["plan_sha256"],ledger_file=ledger,ledger_sha256=ledger_pin,
                            revealed={trial["case"]:release})
    row, = [r for r in result["first_round"] if r["case"] == trial["case"]]
    return dict(status=row["outcome"],compared=True,prediction=prediction,ledger_sha256=ledger_pin,score=row)
