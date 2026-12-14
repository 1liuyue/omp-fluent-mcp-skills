# 架构守卫：规则与执行者

本表把已复发错误映射到最高有效层的修复与可执行检查。机械检查通过不等于物理 `PASS`。

| Mistake class | 规则 | 执行者 | 回归证据 |
|---|---|---|---|
| A：门禁裁决词表漂移 | 运行时代码只能从 `omp_platform.verdicts` 导入 `PASS`、`EVIDENCE-COMPLETE`、`FAIL`、`FAIL-ACCEPTED`、`UNKNOWN`、`N/A`、`BLOCKED` | `scripts/check_verdict_literals.py`；接入 `scripts/check_all.py --group static` | `tests/test_verdict_literals.py` 用历史错误形态 `verdict = "PASS"` 证明检查会失败 |
| B：源码文本/ mock 回显测试 | `guarded_run` 不得直接写产物；`tool_flux` 不得导入 `tool_surface` 私有符号；工具副作用表不得重复；transcript 残差解析器不得重复 | `scripts/check_architecture_contracts.py`；接入 `scripts/check_all.py --group static` | `tests/test_architecture_contracts.py` 分别注入四类历史错误并证明检查会失败 |
| C：L4a 证据强度越界 | R² 仅 `>0.5` 报告；Bland-Altman LOA 存在且显式 `max_loa_pct` 才能声明方法一致；GCI 仅 `1<=p<=2` 报告有效值，默认阈值 2%，越界只保留敏感性；y+ 带互斥；`WARN` 且低证据或 `sensitivity_only` 不得关闭门禁 | `tests/test_l4a_confidence_contract.py`；门禁投影由 `omp_platform/l4a_gate_plan.py` 执行 | 覆盖弱 R²、缺 LOA 限值、高证据、GCI 越界、y+ 边界与低证据门禁 |
| D：Evidence Store 直接写绕过 | 所有 run-bound producer 必须经 `RunArtifactStore` 提交；直接 `write_text`/`write_bytes`/`open("x")`/`json.dump`/`atomic_write_*` 一律失败；只有显式列入 `PORTABLE_ADAPTER_FILES` 且带 `omp-portable-adapter` 注释、或列入 `BOOTSTRAP_FILES` 的 portable/bootstrap 例外放行；新增 Store consumer 若直接写文件同样失败 | `scripts/check_architecture_contracts.py`（`RUN_BOUND_PRODUCERS` 清单 + `check_producer_inventory`）；接入 `scripts/check_all.py --group static` | `tests/test_evidence_store_es4.py` 在真实 producer 中重新注入直接写与 `open("x")`，证明守卫失败；并证明 portable marker 单独出现不放行 |

## 本地与 CI 等价门禁

```bash
.venv/Scripts/python.exe scripts/check_all.py --group static
.venv/Scripts/python.exe -m unittest -q tests.test_verdict_literals tests.test_architecture_contracts tests.test_evidence_store_es4 tests.test_l4a_confidence_contract
```

提交钩子与 CI 均运行 `scripts/check_all.py --group static`；新增检查因此进入同一静态门禁。
