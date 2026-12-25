# 01 · 环境安装与 6 个离线示例验收

[← 返回安装指南总览](README.md) · [下一步：接入 AI 客户端 →](02-connect-ai-client.md)

这一步的目标是：**让 AI 助手把 OMP Fluent 安稳地装进一个独立文件夹的虚拟环境里**，绝不影响你电脑上原有的 Python 或其他软件，并跑通 6 个零许可离线示例确认核心模块工作正常。

---

## 第一步：让 AI 安装核心环境并做离线验收

打开支持本机操作的 AI 助手，把下面这段话复制发给它（将 `【】` 替换为你的实际信息）：

```text
请把 https://github.com/1liuyue/omp-fluent-mcp-skills 安装到【安装目录，例如 D:/CFD/omp-fluent-mcp-skills】。
我的使用需求是：【仅离线复核结果 / 离线制作论文图 / 后续连接本机 Fluent 实算 / 含 Gmsh 划网格】。

请按以下要求操作：
1. 先检查本机 Git、Python（需 3.12–3.14）、目标目录是否已有仓库或虚拟环境。若缺少系统软件或存在冲突，先告诉我，绝不覆盖我已有的工作。
2. 只在仓库内部的独立 .venv 中安装核心包及我需求对应的可选依赖，不要向全局 Python 环境装包，也不要修改许可或 AI 客户端配置。
3. 安装后检查依赖无冲突，执行体检并运行 6 个离线验证示例（Suite A）。
4. 用通俗语言向我汇报：实际使用的 Python 路径、已装模块、6 个离线示例的汇总结果、至少一项被正确拦截的错误输入案例，以及现在已具备哪些离线能力、实算还缺哪些条件。全程不要启动 Fluent。
```

### 你应当看到的验收结果

- AI 报告依赖检查无冲突，且 6 个离线示例全部完成（汇总状态正常、共 6 案）。
- 负体积网格等错误反例被平台**主动拦截**（说明防错门禁生效）。
- 如果体检报告提示未检测到 Fluent，这**完全不影响**离线读场、审图和学习体验。

---

## 按需扩展：以后想补装绘图、Fluent 或网格组件怎么办？

不需要一开始把所有组件全装上。以后什么时候需要新能力，直接把下面对应的 Prompt 发给 AI 即可：

- **补装论文级出图组件（PyVista / Matplotlib）**：

```text
请在 OMP Fluent 仓库现有的独立 .venv 中，为我补装离线出图所需的可选依赖（figures），不要改动全局环境。
装完后检查依赖无冲突，告诉我现在能否直接渲染二维/三维云图和矢量 PDF。
```

- **补装 Fluent 实机连接与出图组件**：

```text
请在 OMP Fluent 仓库现有的独立 .venv 中，为我补装连接本机 Fluent 和科研出图所需的可选依赖（fluent 与 figures）。
装完后核对依赖无冲突，不要启动 Fluent 或修改本机许可。
```

- **补装 Gmsh 自动网格组件**：

```text
请在 OMP Fluent 仓库现有的独立 .venv 中，为我补装 Gmsh 网格生成所需的可选依赖（meshing），并检查本机是否可用 FreeCADCmd 处理 STEP 几何。
```

- **从 GitHub 拉取最新版本并安全升级本机环境**：

```text
请帮我把本机的 OMP Fluent 仓库从 GitHub（https://github.com/1liuyue/omp-fluent-mcp-skills）更新到最新版本。
先检查后台没有正在运行的 Fluent Worker，且本地没有未保存的改动；绝不覆盖我的个人配置（.mcp.json、.omp/config.yml）和历史计算目录（Run）。
先汇报 GitHub 上有哪些新更新，确认干净后以无损快进方式拉取最新代码，并在当前独立 .venv 中按原有依赖选项重装。
最后执行依赖检查（pip check）与离线校验（Suite A），告诉我本次更新摘要及是否需要刷新 AI 客户端。全程不要启动 Fluent 或修改许可。
```

---

<details>
<summary>手动排障参考：仅当 AI 无法执行终端命令时由开发者手动核对</summary>

在仓库根目录打开 Windows PowerShell：

```powershell
git clone https://github.com/1liuyue/omp-fluent-mcp-skills.git
cd omp-fluent-mcp-skills
py -3.12 -m venv .venv
$py = '.\.venv\Scripts\python.exe'
$cli = '.\.venv\Scripts\omp-fluent.exe'
& $py -m pip install .          # 按需改用 ".[figures]" 或 ".[fluent,figures]" 或 ".[meshing,fluent,figures]"
& $py -m pip check
& $cli doctor --json
& $py demo/run_pyfluent_demos.py --offline
```

Linux / macOS 离线环境将 `py -3.12` 与 `.\.venv\Scripts\` 替换为 `python3.12` 与 `.venv/bin/` 即可。

</details>
