"""Tier-1 Offline Scalar Surrogate & Sensor-Placement Screening Engine.

Zero-extra-dependency (numpy + scipy) RBF surrogate for rapid screening of
measurement cross-sections, angles, and operating parameters from existing
CFD tables. Enforces strict interpolation bounds, Leave-One-Out Cross-Validation
(LOOCV), and screening-only provenance (never substitutes for CFD verification).
"""
from __future__ import annotations

import argparse
import csv
import json
import math
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any, Literal

import numpy as np
from scipy.interpolate import RBFInterpolator


@dataclass(frozen=True)
class LOOCVMetrics:
    n_samples: int
    rmse: float
    mae: float
    max_abs_error: float
    r2: float

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


class ScalarSurrogate:
    """Normalized RBF scalar surrogate with interpolation guard and LOOCV."""

    def __init__(
        self,
        feature_names: list[str],
        target_name: str,
        *,
        kernel: str = "thin_plate_spline",
        smoothing: float = 0.0,
    ) -> None:
        if not feature_names:
            raise ValueError("feature_names must be non-empty")
        self.feature_names = list(feature_names)
        self.target_name = target_name
        self.kernel = kernel
        self.smoothing = float(smoothing)
        self._x_raw: np.ndarray | None = None
        self._y_raw: np.ndarray | None = None
        self._lo: np.ndarray | None = None
        self._hi: np.ndarray | None = None
        self._span: np.ndarray | None = None
        self._model: RBFInterpolator | None = None

    def _normalize(self, x: np.ndarray) -> np.ndarray:
        assert self._lo is not None and self._span is not None
        return (x - self._lo) / self._span

    def fit(self, X: np.ndarray | list[list[float]], y: np.ndarray | list[float]) -> "ScalarSurrogate":
        x_arr = np.asarray(X, dtype=float)
        y_arr = np.asarray(y, dtype=float).ravel()
        if x_arr.ndim == 1:
            x_arr = x_arr.reshape(-1, 1)
        if x_arr.shape[1] != len(self.feature_names):
            raise ValueError(f"expected {len(self.feature_names)} features, got {x_arr.shape[1]}")
        if x_arr.shape[0] != y_arr.shape[0]:
            raise ValueError("X and y row counts differ")
        if x_arr.shape[0] < x_arr.shape[1] + 2:
            raise ValueError(f"need at least {x_arr.shape[1] + 2} samples for {x_arr.shape[1]}D RBF")
        if not (np.all(np.isfinite(x_arr)) and np.all(np.isfinite(y_arr))):
            raise ValueError("training X and y must contain only finite values")

        self._x_raw = x_arr
        self._y_raw = y_arr
        self._lo = x_arr.min(axis=0)
        self._hi = x_arr.max(axis=0)
        span = self._hi - self._lo
        self._span = np.where(span > 0.0, span, 1.0)
        self._model = RBFInterpolator(
            self._normalize(x_arr), y_arr, kernel=self.kernel, smoothing=self.smoothing
        )
        return self

    @property
    def bounds(self) -> dict[str, list[float]]:
        if self._lo is None or self._hi is None:
            raise RuntimeError("surrogate is not fitted")
        return {
            name: [float(lo), float(hi)]
            for name, lo, hi in zip(self.feature_names, self._lo, self._hi)
        }

    def predict(
        self,
        X: np.ndarray | list[list[float]],
        *,
        allow_extrapolation: bool = False,
        tol: float = 1e-12,
    ) -> np.ndarray:
        if self._model is None or self._lo is None or self._hi is None:
            raise RuntimeError("surrogate is not fitted")
        x_arr = np.asarray(X, dtype=float)
        if x_arr.ndim == 1:
            x_arr = x_arr.reshape(-1, len(self.feature_names))
        if not np.all(np.isfinite(x_arr)):
            raise ValueError("prediction inputs must be finite")
        if not allow_extrapolation:
            below = x_arr < (self._lo - tol)
            above = x_arr > (self._hi + tol)
            if np.any(below) or np.any(above):
                raise ValueError(
                    f"extrapolation refused: query falls outside training bounds {self.bounds}"
                )
        return np.asarray(self._model(self._normalize(x_arr)), dtype=float)

    def loocv(self) -> LOOCVMetrics:
        """Compute exact Leave-One-Out Cross-Validation error metrics."""
        if self._x_raw is None or self._y_raw is None:
            raise RuntimeError("surrogate is not fitted")
        n = self._x_raw.shape[0]
        preds = np.empty(n, dtype=float)
        x_norm = self._normalize(self._x_raw)
        for i in range(n):
            mask = np.ones(n, dtype=bool)
            mask[i] = False
            sub = RBFInterpolator(
                x_norm[mask], self._y_raw[mask], kernel=self.kernel, smoothing=self.smoothing
            )
            preds[i] = float(sub(x_norm[i : i + 1])[0])
        err = preds - self._y_raw
        rmse = float(np.sqrt(np.mean(err ** 2)))
        mae = float(np.mean(np.abs(err)))
        max_abs = float(np.max(np.abs(err)))
        ss_tot = float(np.sum((self._y_raw - np.mean(self._y_raw)) ** 2))
        r2 = 1.0 - float(np.sum(err ** 2)) / ss_tot if ss_tot > 0.0 else 0.0
        return LOOCVMetrics(
            n_samples=n,
            rmse=round(rmse, 6),
            mae=round(mae, 6),
            max_abs_error=round(max_abs, 6),
            r2=round(r2, 6),
        )

    def screen_grid(
        self,
        *,
        points_per_dim: int = 25,
        objective: Literal["min_abs", "min", "max"] = "min_abs",
        top_k: int = 5,
    ) -> dict[str, Any]:
        """Screen a uniform grid inside training bounds and return Top-K candidates."""
        if self._lo is None or self._hi is None:
            raise RuntimeError("surrogate is not fitted")
        axes = [
            np.linspace(float(lo), float(hi), points_per_dim) if hi > lo else np.array([float(lo)])
            for lo, hi in zip(self._lo, self._hi)
        ]
        mesh = np.meshgrid(*axes, indexing="ij")
        grid = np.column_stack([m.ravel() for m in mesh])
        preds = self.predict(grid, allow_extrapolation=False)

        if objective == "min_abs":
            order = np.argsort(np.abs(preds))
        elif objective == "min":
            order = np.argsort(preds)
        elif objective == "max":
            order = np.argsort(-preds)
        else:
            raise ValueError(f"unsupported objective: {objective!r}")

        top = []
        for idx in order[: max(1, top_k)]:
            row = {name: round(float(grid[idx, j]), 6) for j, name in enumerate(self.feature_names)}
            row[f"predicted_{self.target_name}"] = round(float(preds[idx]), 6)
            top.append(row)

        return {
            "tool": "omp_platform.surrogate",
            "screening_only": True,
            "note": "Surrogate predictions are for candidate screening only; verify Top-K with CFD/direct sampling before claiming PASS.",
            "kernel": self.kernel,
            "smoothing": self.smoothing,
            "target": self.target_name,
            "objective": objective,
            "bounds": self.bounds,
            "grid_evaluated": int(grid.shape[0]),
            "loocv": self.loocv().to_dict(),
            "top_candidates": top,
        }


def _is_numeric_row(row: dict[str, Any], cols: list[str]) -> bool:
    for col in cols:
        try:
            float(row[col])
        except (KeyError, TypeError, ValueError):
            return False
    return True


def load_table(path: Path, features: list[str], target: str) -> tuple[np.ndarray, np.ndarray]:
    """Load feature matrix and scalar target from a CSV (incl. Fluent 2-row design tables) or JSON table."""
    if path.suffix.lower() == ".csv":
        with path.open("r", encoding="utf-8-sig", newline="") as handle:
            rows = list(csv.DictReader(handle))
        # Auto-skip Fluent export_design_table's 2nd units row (e.g. "[m/s]", "[Pa]")
        req_cols = [*features, target]
        if rows and not _is_numeric_row(rows[0], req_cols):
            rows = rows[1:]
    else:
        raw = json.loads(path.read_text(encoding="utf-8"))
        rows = raw if isinstance(raw, list) else raw.get("rows", [])
    if not rows:
        raise ValueError(f"no rows found in {path}")
    X = [[float(r[col]) for col in features] for r in rows]
    y = [float(r[target]) for r in rows]
    return np.asarray(X, dtype=float), np.asarray(y, dtype=float)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Tier-1 scalar surrogate screening from CFD sample tables.")
    parser.add_argument("--data", type=Path, required=True, help="CSV or JSON table of CFD samples")
    parser.add_argument("--features", required=True, help="Comma-separated input feature column names")
    parser.add_argument("--target", required=True, help="Scalar target column name")
    parser.add_argument("--objective", choices=("min_abs", "min", "max"), default="min_abs")
    parser.add_argument("--points-per-dim", type=int, default=25)
    parser.add_argument("--top-k", type=int, default=5)
    parser.add_argument("--kernel", default="thin_plate_spline")
    parser.add_argument("--smoothing", type=float, default=0.0)
    args = parser.parse_args(argv)

    feat_list = [f.strip() for f in args.features.split(",") if f.strip()]
    X, y = load_table(args.data, feat_list, args.target)
    model = ScalarSurrogate(feat_list, args.target, kernel=args.kernel, smoothing=args.smoothing).fit(X, y)
    result = model.screen_grid(points_per_dim=args.points_per_dim, objective=args.objective, top_k=args.top_k)
    print(json.dumps(result, indent=2, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
