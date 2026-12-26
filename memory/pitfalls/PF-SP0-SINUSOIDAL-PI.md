---
id: omp-public/pitfalls/PF-SP0-SINUSOIDAL-PI
kind: pitfall
title: PF-SP0-SINUSOIDAL-PI
stage: [L3, L4]
tags: [pitfall, expression, transient, sp0]
summary: SP0 可接受含未定义 pi 的表达式写入，随后在初始化或插值时报错。结构化正弦律须将频率换算为数值角频率，再按原路径回读并试算。
applies_to: [all]
severity: blocker
symptom_patterns:
- "name 'pi' is not defined"
- "Setup contains invalid expression"
- "Invalid expression:"
code_patterns:
- SinusoidalLaw
- apply_boundary_updates
auto_action: inspect_expression_readback
---

## 现象

Fluent 24.2 SP0 build 10192 在插值时拒绝裸标识符 `pi`。设置节点先前可以原样返回字符串，客户端可能仅显示 `Error Object: #f`。在本次自有会话的原生日志里核对出错字段和求值器信息。

## 处理

在适配层核对冻结元数据和表达式是否一致。对于 `SinusoidalLaw`，用数值角频率 `math.tau * frequency_hz` 乘以带单位的时间，单位后缀写在数值常量上。保持频率与角频率的定义，不对用户提供的命名表达式做文本替换。核验边界回读、瞬态实测时间与最终重载。
