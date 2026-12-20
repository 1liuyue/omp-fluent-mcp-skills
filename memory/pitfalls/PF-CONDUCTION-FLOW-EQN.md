---
id: omp-public/pitfalls/PF-CONDUCTION-FLOW-EQN
kind: pitfall
title: PF-CONDUCTION-FLOW-EQN
stage:
- L3
tags:
- pitfall
- solver
summary: Pure solid conduction, MSMD battery, or space-radiation models waste compute
  or fail convergence checks if flow/turbulence equations remain active.
applies_to:
- all
severity: major
symptom_patterns:
- pure conduction
- battery.*flow.*equation
code_patterns: []
auto_action: disable_unused_flow_equations
---

## Symptom

Pure solid conduction, MSMD battery, or space-radiation models waste compute or fail convergence checks if flow/turbulence equations remain active.

## Verified Fix

Disable flow and turbulence equations (controls.equations['flow']=False) and adjust residual criteria accordingly.
