---
id: omp-public/pitfalls/PF-ACOUSTIC-DFT-WINDOW
kind: pitfall
title: PF-ACOUSTIC-DFT-WINDOW
stage:
- L4
tags:
- pitfall
- post
summary: Applying a Hanning window to periodic turbomachinery DFT acoustics halves
  tone amplitudes and distorts Tyler-Sofrin modal coefficients.
applies_to:
- all
severity: major
symptom_patterns:
- dft.*hanning
- tyler.*sofrin
code_patterns: []
auto_action: disable_dft_window_periodic
---

## Symptom

Applying a Hanning window to periodic turbomachinery DFT acoustics halves tone amplitudes and distorts Tyler-Sofrin modal coefficients.

## Verified Fix

Set DFT windowing to None for periodic blade-passing simulations and sample integer cycles.
