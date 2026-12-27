"""Seal an empirical smooth-pipe control and check an independent salted measurement table."""
import argparse
import hashlib
import json
import math
from pathlib import Path
import re
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]/"src"))

from omp_platform.post.friction import smooth_pipe_baseline
from omp_platform.post.internal_reference import committed
from omp_platform.tx.case_spec_ir import is_finite_number


def predict(reynolds, reference_sha256):
    if not re.fullmatch("[a-f0-9]{64}", reference_sha256):
        raise ValueError("expected_salted_answer_sha256")
    if not reynolds or len(set(reynolds)) != len(reynolds):
        raise ValueError("expected_unique_reynolds")
    return dict(method="Prandtl smooth pipe", scope="empirical_control_only", fluent_runs=0,
                reference_sha256=reference_sha256, relative_tol=.05, policy="require_every_point",
                predictions=[dict(re_D=r, darcy_f=smooth_pipe_baseline(r)) for r in reynolds])


def score(prediction, answer):
    cases = answer["cases"]
    predicted = prediction["predictions"]
    if (not answer.get("source") or not re.fullmatch(r"[0-9a-fA-F]{32,}", answer.get("salt_hex",""))
            or len(cases)!=len(predicted) or not cases):
        raise ValueError("incomplete_or_unsealed_reference")
    points = []
    for trial in predicted:
        matches = [c for c in cases if c["re_D"] == trial["re_D"]]
        if len(matches) != 1:
            raise ValueError("measurement_identity_mismatch")
        target = matches[0]["darcy_f"]
        uncertainty = matches[0]["reported_experimental_error_pct"]
        limits = uncertainty if isinstance(uncertainty, list) else [uncertainty, uncertainty]
        if (not is_finite_number(target) or target <= 0 or len(limits) != 2
                or not all(is_finite_number(v) and v > 0 for v in limits) or limits[1] < limits[0]):
            raise ValueError("invalid_measurement")
        error = trial["darcy_f"]/target-1
        if not math.isfinite(error):
            raise ValueError("nonfinite_relative_error")
        points.append(dict(**trial, measured=target, signed_error_pct=100*error,
                           reported_experimental_error_pct=uncertainty,
                           within_lower_bound=100*abs(error)<=limits[0],
                           within_upper_bound=100*abs(error)<=limits[1],
                           within_tolerance=abs(error)<=prediction["relative_tol"]))
    return dict(source=answer["source"], points=points, all_within_tolerance=all(p["within_tolerance"] for p in points))


def assess(reynolds, reference_sha256, reference=None, prediction_sha256=None):
    prediction = predict(reynolds, reference_sha256)
    raw = json.dumps(prediction, sort_keys=True, allow_nan=False, separators=(",", ":")).encode()
    digest = hashlib.sha256(raw).hexdigest()
    if reference is None and prediction_sha256 is None:
        return dict(prediction_sha256=digest, **prediction)
    if not reference or prediction_sha256 != digest:
        raise ValueError("prediction_commitment_mismatch")
    return dict(prediction_sha256=digest, **prediction, score=score(prediction, committed(reference, reference_sha256)))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("reynolds", nargs="+", type=float)
    parser.add_argument("--reference-sha256", required=True)
    parser.add_argument("--reference", type=Path)
    parser.add_argument("--prediction-sha256")
    print(json.dumps(assess(**vars(parser.parse_args())), indent=2, allow_nan=False))
