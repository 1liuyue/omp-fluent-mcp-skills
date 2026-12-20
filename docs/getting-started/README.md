# 保姆级本地安装与配置指南（面向“用户指挥 AI 配置”）

本指南专为 **第一次把 OMP Fluent 部署到自己电脑** 的用户编写。你不需要手动记忆复杂命令——只需按顺序把每一步的 **“给 AI 的 Prompt”** 复制发给你的 AI 助手，按回执核对结果即可完成全套部署。

## 安装前先看：你能用哪些能力？

OMP Fluent 采用**单一核心发行包**（无 `standard/strict` 或 `core/full` 产品分叉），缺失外部软件时自动诚实降级为 `unavailable`：

| 你想做的事 | 是否需要本机 Fluent | 是否需要实时许可 |
| --- | --- | --- |
| 跑通 6 个 Tier A 离线演示、STEP 几何预检、HDF5 网格/场审计、$y^+$/GCI 复算 | 否 | 否 |
| PyVista / ParaView 离线科研绘图与图件审计 | 否 | 否 |
| FreeCAD 流体域建模与双签核晋级 | 否（可选 FreeCAD） | 否 |
| Fluent 24.2 SP0 实时网格划分、Saga 受控求解与续算 | 是 | 是（探针 `PROBE_PASS`） |

## 三步通关路线

1. **[第一步：项目的配置](01-project-config.md)** — 克隆仓库、创建独立 Python 3.12 `.venv`、安装 `omp-fluent-mcp`、配置本机 `config.toml`、`doctor` 体检、`v242-sp0` Profile 生成与 Tier A 离线冒烟。
2. **[第二步：Agent 的安装与使用（OMP）](02-omp-agent.md)** — 安装并初始化 OMP、将 `omp-fluent` 安全合并进客户端 MCP 配置、挂载 4 个用户 Skill 并验证 29 工具握手。
3. **[第三步：模型的接入与多角色审查](03-model-connect.md)** — 配置 `.omp/config.yml`，接入 `cfd_planner`（Gemini）+ `cfd_runner`（DeepSeek）+ `cfd_review`（GPT）三角色（可自由替换模型）并验证异质审查边界。

完成以上三步后，直接打开 [20 个可复制 Prompt 示例库](../prompts/README.md) 开始第一次仿真！
