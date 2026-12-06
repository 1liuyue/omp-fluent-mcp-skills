"""Offline acoustic FFT (with explicit windowing & SPL dB) and Tyler-Sofrin modal decomposition.

Implements:
  - ``compute_fft_spl(signal, dt_s, window="none")``: explicit windowing (``none``
    for periodic blade-passing DFT so tone amplitudes are not halved, or ``hann``
    for non-periodic signals) + SPL in dB re 20 uPa.
  - ``decompose_tyler_sofrin_modes(theta_rad, complex_pressure, m_range=(-50, 50))``:
    circumferential spatial Fourier decomposition P_m = (1/2pi) int p(theta) exp(-i m theta) dtheta
    with optional DC zeroing and top-K dominant azimuthal mode ranking.
"""
from __future__ import annotations

import math
from typing import Any

import numpy as np

_P_REF_PA = 20e-6


def compute_fft_spl(
    signal: list[float] | np.ndarray,
    dt_s: float,
    *,
    window: str = "none",
    p_ref_pa: float = _P_REF_PA,
    top_k: int = 10,
) -> dict[str, Any]:
    """Compute single-sided amplitude spectrum and SPL (dB) with explicit window disclosure."""
    arr = np.asarray(signal, dtype=float).ravel()
    n = int(arr.size)
    if n < 4 or dt_s <= 0.0:
        raise ValueError("signal must have >= 4 samples and dt_s > 0")
    win_key = str(window or "none").strip().lower()
    if win_key == "none":
        w = np.ones(n, dtype=float)
        coherent_gain = 1.0
    elif win_key == "hann":
        w = np.hanning(n)
        coherent_gain = float(np.mean(w))
    else:
        raise ValueError(f"unsupported window {window!r}; expected 'none' or 'hann'")

    detrended = arr - float(np.mean(arr))
    spec = np.fft.rfft(detrended * w)
    freqs = np.fft.rfftfreq(n, d=dt_s)
    amp = (2.0 / (n * coherent_gain)) * np.abs(spec)
    amp[0] *= 0.5
    if n % 2 == 0:
        amp[-1] *= 0.5
    p_rms = amp / math.sqrt(2.0)
    spl_db = 20.0 * np.log10(np.maximum(p_rms, 1e-30) / p_ref_pa)

    order = np.argsort(-amp[1:]) + 1
    peaks = [
        {
            "freq_hz": round(float(freqs[i]), 4),
            "amplitude_pa": round(float(amp[i]), 6),
            "spl_db": round(float(spl_db[i]), 3),
        }
        for i in order[: max(1, int(top_k))]
    ]
    return {
        "n_samples": n,
        "dt_s": dt_s,
        "window": win_key,
        "coherent_gain": round(coherent_gain, 6),
        "p_ref_pa": p_ref_pa,
        "top_peaks": peaks,
    }


def decompose_tyler_sofrin_modes(
    theta_rad: list[float] | np.ndarray,
    complex_pressure: list[complex] | np.ndarray,
    *,
    m_min: int = -50,
    m_max: int = 50,
    zero_dc: bool = True,
    p_ref_pa: float = _P_REF_PA,
    top_k: int = 10,
) -> dict[str, Any]:
    """Compute azimuthal spatial Fourier modes P_m from circumferential complex DFT samples."""
    th = np.asarray(theta_rad, dtype=float).ravel()
    pc = np.asarray(complex_pressure, dtype=complex).ravel()
    if th.size != pc.size or th.size < 4:
        raise ValueError("theta_rad and complex_pressure must match and have >= 4 points")
    order = np.argsort(th)
    th = th[order]
    pc = pc[order]
    dtheta = np.gradient(th)

    modes: list[dict[str, Any]] = []
    for m in range(int(m_min), int(m_max) + 1):
        if zero_dc and m == 0:
            mag = 0.0
        else:
            coeff = np.sum(pc * np.exp(-1j * m * th) * dtheta) / (2.0 * math.pi)
            mag = float(np.abs(coeff))
        spl = 20.0 * math.log10(max(mag / math.sqrt(2.0), 1e-30) / p_ref_pa) if mag > 0 else None
        modes.append({"m": m, "magnitude_pa": round(mag, 6), "spl_db": round(spl, 3) if spl is not None else None})

    dominant = sorted(modes, key=lambda x: x["magnitude_pa"], reverse=True)[: max(1, int(top_k))]
    return {
        "n_points": int(th.size),
        "m_range": [int(m_min), int(m_max)],
        "zero_dc": bool(zero_dc),
        "dominant_modes": dominant,
    }
