---
id: omp-public/pitfalls/PF-SP0-SETTINGS-SET-STATE-STDOUT
kind: pitfall
title: PF-SP0-SETTINGS-SET-STATE-STDOUT
stage:
- L2
- L3
tags:
- pitfall
- pyfluent
- sp0
- stdio
summary: PyFluent 0.45 on Fluent 24.2 SP0 emits deprecation text to stdout for legacy
  TUI calls and direct '=' state assignment, risking corruption of MCP stdio JSON-RPC
  frames.
applies_to:
- all
severity: major
symptom_patterns:
- PyFluentDeprecationWarning
- Assigning Fluent state with '=' is deprecated
- solver settings object method could also be used
code_patterns:
- tui\.mesh\.check_verbosity
auto_action: use_settings_set_state
---

## Symptom

Calling `session.tui.mesh.check_verbosity(2)` prints TUI-to-Settings migration lines to stdout, and assigning `session.settings.mesh.check_verbosity = 2` emits `PyFluentDeprecationWarning`. In MCP stdio servers, uncaptured stdout lines can corrupt JSON-RPC framing.

## Verified Fix

Verified live on Fluent 24.2 SP0 (build 10192) with PyFluent 0.45.1: use `session.settings.mesh.check_verbosity.set_state(2)` (and `.set_state(0)` in `finally`), which produces zero warnings and zero stdout notices.
