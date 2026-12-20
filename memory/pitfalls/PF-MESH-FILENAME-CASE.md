---
id: omp-public/pitfalls/PF-MESH-FILENAME-CASE
kind: pitfall
title: PF-MESH-FILENAME-CASE
stage:
- L2
tags:
- pitfall
- meshing-workflow
summary: Import Geometry Execute expects 'FileName' (PascalCase), not 'file_name'.
applies_to:
- v242-sp0
severity: major
symptom_patterns:
- Invalid FileName
- file_name
code_patterns:
- Arguments\.(update_dict|set_state)\([^)]*file_name
auto_action: rename_key_file_name_to_FileName
---

## Symptom

Import Geometry Execute expects 'FileName' (PascalCase), not 'file_name'.

## Verified Fix

Pass 'FileName' on task._task.Arguments.
