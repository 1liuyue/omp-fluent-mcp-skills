---
id: omp-public/pitfalls/PF-SHELL-INIT-ORDER
kind: pitfall
title: PF-SHELL-INIT-ORDER
stage:
- L3
tags:
- pitfall
- physics
summary: Multi-layer shell conduction interior interfaces (e.g. wall:2) are only generated
  after initialization.
applies_to:
- all
severity: major
symptom_patterns:
- shell_conduction
- unknown surface.*:2
code_patterns:
- shell_conduction
auto_action: init_before_shell_reports
---

## Symptom

Multi-layer shell conduction interior interfaces (e.g. wall:2) are only generated after initialization.

## Verified Fix

Run initialization.initialize() before creating report_definitions or monitors referencing shell sub-layers.
