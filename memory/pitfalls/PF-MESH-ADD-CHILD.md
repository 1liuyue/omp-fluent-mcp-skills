---
id: omp-public/pitfalls/PF-MESH-ADD-CHILD
kind: pitfall
title: PF-MESH-ADD-CHILD
stage:
- L2
tags:
- pitfall
- meshing-workflow
summary: AddChildToTask() silently fails to insert boundary-layer compound children
  in v242 Watertight.
applies_to:
- v242-sp0
severity: blocker
symptom_patterns:
- AddChildToTask
- no child task inserted
code_patterns:
- \.AddChildToTask\(
auto_action: replace_with_insert_compound_child_task
---

## Symptom

AddChildToTask() silently fails to insert boundary-layer compound children in v242 Watertight.

## Verified Fix

Call InsertCompoundChildTask() and read back the child task list.
