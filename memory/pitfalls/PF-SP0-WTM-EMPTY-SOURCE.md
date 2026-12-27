---
id: omp-public/pitfalls/PF-SP0-WTM-EMPTY-SOURCE
kind: pitfall
title: PF-SP0-WTM-EMPTY-SOURCE
stage: [L2]
tags: [pitfall, mesh, sp0, cad, watertight]
summary: Watertight Geometry 导入几何失败时先检查冻结的 FileName。空字符串不会绑定已登记的几何文件。
applies_to: [all]
severity: blocker
symptom_patterns:
- 'CAR: invalid argument.*not a pair'
- 'Import Geometry.*FileName'
code_patterns: []
auto_action: none
---

## Symptom

Fluent 24.2 SP0 初始化 Watertight Geometry 后报 `invalid argument [1]: wrong type [not a pair]`。这条信息本身不能判定 CAD 版本不兼容。

## Verified Fix

核对冻结规格与输入清单中的文件哈希。`Import Geometry` 的 `FileName` 必须是字面量 `"$SOURCE_PATH"`。PowerShell 生成 JSON 时可用单引号 here-string 保留美元符号。若参数已经展开为空，应在新 Run 重新冻结，保留原始输入和失败事务。

在 `steps.jsonl` 查导入回读的实际文件路径和部件数，结合转录中的长度单位、命名面及求解器坐标复核缩放。此规则仅适用于 Watertight 的 `Import Geometry`。Fault-tolerant 工作流的 `FMDFileName` 有独立处理。
