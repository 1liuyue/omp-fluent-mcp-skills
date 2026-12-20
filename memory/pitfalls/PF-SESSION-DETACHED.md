---
id: omp-public/pitfalls/PF-SESSION-DETACHED
kind: pitfall
title: PF-SESSION-DETACHED
stage:
- L0
- L2
- L3
tags:
- pitfall
- lifecycle
summary: switch_to_solver() invalidates the meshing handle; unadopted solver leaves
  session_handle=detached.
applies_to:
- v242-sp0
severity: blocker
symptom_patterns:
- session_handle=detached
- solver_switch_unwrapped
code_patterns: []
auto_action: disconnect_detached_handle
---

## Symptom

switch_to_solver() invalidates the meshing handle; unadopted solver leaves session_handle=detached.

## Verified Fix

Disconnect the detached handle before connecting again; never spawn a second unmanaged process.
