---
id: omp-public/pitfalls/PF-MESH-ARGUMENTS-CACHE
kind: pitfall
title: PF-MESH-ARGUMENTS-CACHE
stage:
- L2
tags:
- pitfall
- meshing-workflow
summary: Public task.arguments.set_state updates only a cache; Execute reads task._task.Arguments.
applies_to:
- v242-sp0
severity: blocker
symptom_patterns:
- arguments\.set_state
code_patterns:
- \.arguments\.set_state\(
auto_action: use_raw_task_arguments
---

## Symptom

Public task.arguments.set_state updates only a cache; Execute reads task._task.Arguments.

## Verified Fix

Read and write raw keys on task._task.Arguments and verify readback in the same call.
