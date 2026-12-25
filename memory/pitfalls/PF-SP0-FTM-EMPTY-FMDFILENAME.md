---
id: omp-public/pitfalls/PF-SP0-FTM-EMPTY-FMDFILENAME
kind: pitfall
title: PF-SP0-FTM-EMPTY-FMDFILENAME
stage:
- L2
tags:
- pitfall
- meshing
- ftm
- sp0
summary: Leaving FMDFileName empty in Fault-Tolerant Meshing Import CAD and Part Management causes Fluent 24.2 SP0 wrapper to build an invalid path containing the working directory drive colon and time out after 120 s.
applies_to:
- all
severity: blocker
symptom_patterns:
- ftm-wf-out-.*:\\
- mpt_accept.*connection timed out after 120 seconds
- Unable to open the file for read.*Generate the Surface Mesh
code_patterns:
- FMDFileName["']?\s*:\s*["']\s*["']
auto_action: populate_fmd_filename_from_source_path
---

## Symptom

During `Fault-tolerant Meshing`, `Generate the Surface Mesh` spawns the parallel FTM wrapper and derives the intermediate file name from `FMDFileName` (`ftm-wf-out-<stem>.msh.h5`). When `FMDFileName` is passed as an empty string `""` in `Import CAD and Part Management`, Fluent resolves it to the full working directory string containing a Windows drive colon, failing file creation with `无法创建目录或文件` / `Unable to open the file for read` and hanging MPI until a 120 s gRPC disconnect.

## Verified Fix

Always pass the native OS path (`$SOURCE_PATH`) as `FMDFileName` in `Import CAD and Part Management`. In OMP `declarative_workflow()`, empty `FMDFileName` values on that task are automatically backfilled with `str(Path(source_path))`.
