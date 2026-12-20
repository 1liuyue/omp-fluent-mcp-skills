# 轻量多模型角色审查与控制边界（`docs/ai/multi-model-review.md`）

OMP Fluent 支持在 `.omp/config.yml` 中配置三类异质模型角色（默认 `cfd_planner`=Gemini、`cfd_runner`=DeepSeek、`cfd_review`=GPT，用户可自由替换任意模型），核心原则是 **按风险分级轻量调度、异质终审、不加重系统负担**。

## 1. 按风险四档轻量路由

| 任务风险 | 典型场景 | 调度链路 | 额外代理数 |
| --- | --- | --- | --- |
| **低风险** | 仓库开发、文档维护、离线体检、快速单图复绘 | 主会话直接完成 | **0** |
| **只读复核** | 复核已有结果、争议复盘、仅审图 | 仅派 `cfd-reviewer`（只读磁盘证据） | **1** |
| **常规仿真** | 标准新算例、常规续算 | `cfd-planner` → `cfd-runner` → `cfd-reviewer` | **3** |
| **高风险交付** | 改网格、改物理模型/边界、正式交付 | `cfd-planner` → `cfd-reviewer`（预审）→ `cfd-runner` → `cfd-reviewer`（全新上下文异质终审） | **3（两次审查）** |

## 2. 诚实的控制边界：OMP 调度层 vs `omp_platform` 机械门禁

- **OMP 代理层负责软治理**：模型路由、上下文隔离（审查官只读全新上下文）、回退链防同族污染（在 `.omp/config.yml` 配置）。
- **`omp_platform` 平台层负责不可关闭的机械硬底线**：
  1. 即使所有模型角色一致同意，MCP 内也**绝不能**自批 `Permission Grant` 或签发 `Physical PASS`；
  2. `inputs/` 不可变、冻结 `spec-snapshot.json` 预检、Saga `unknown-interrupted` 写冻结与 `cleanup_run` 实时哈希保护均在 Python 运行时硬执行，不依赖模型自觉。
