# 第一步：把项目下载并装到电脑里

> 返回 [安装总导航](README.md) · 下一步：[第二步：安装并连接 AI 助手（OMP）](02-omp-agent.md)

这一步的目标是：**把 OMP Fluent 安稳地装进你电脑的一个独立文件夹里**，绝不影响你电脑上原来装好的软件。

---

## 步骤 1.1：下载项目并准备独立运行环境

### 1. 目的
让 AI 帮你检查电脑基础条件；如果电脑还没装 Git 或 Python 3.12，**你也不用自己去官网折腾**——只需回复一句“同意安装”，AI 就会在你的授权下直接帮你自动装好，再把 OMP Fluent 下载到指定文件夹并建好“独立运行环境”（互不干扰，不弄乱原有软件）。

### 2. 给 AI 的 Prompt
复制下面整段话发给你的 AI（把【】里的内容改成你自己的，不改也能直接用默认值）：

```text
你好，我不是计算机专业，不懂命令行和代码，请你一步步帮我把 OMP Fluent 安装到我的电脑上。
请全程使用通俗易懂的中文向我汇报，不要只甩给我一堆专业代码。

我的基本情况如下：
- 我想把项目放到电脑的这个文件夹：【请填写路径，例如 D:\CFD\omp-fluent，不填就放在当前目录】
- 我电脑上是否安装了 Ansys Fluent 2024 R2：【请填写：已安装 / 未安装 / 不确定，请你帮我查】

请你按顺序帮我做以下几件事：
1. 先检查我电脑上有没有安装 Git 和 Python 3.12。
   - 如果缺少 Git 或 Python 3.12，不要让我自己去官网找安装包！请先用大白话告诉我缺了哪一个、准备怎么帮我自动安装，等我回复“同意”授权（以及必要时配合点一下系统弹窗“是”）后，请你直接帮我自动安装好并确认生效。
2. Git 和 Python 3.12 就绪后，如果当前目录还没有 OMP Fluent 项目文件，请帮我从 GitHub（https://github.com/1liuyue/omp-fluent-mcp-skills）下载到我上面指定的文件夹里。
3. 在项目文件夹内部创建一个独立的 Python 虚拟环境，并安装 OMP Fluent 及其绘图组件（如果我电脑装了 Fluent，请一并安装 Fluent 连接组件；如果没装，只装离线和绘图组件即可）。
4. 绝对不要改动我原本的 Ansys 安装目录，除获得我授权安装缺失的 Git / Python 3.12 外，不要往全局 Python 里乱装项目依赖。
5. 安装完成后，帮我检查所有组件有没有冲突。

最后请用一份通俗的清单告诉我：
- Git、Python 3.12 和项目分别装在了哪里？
- 哪些功能已经可以用了？
- 哪些可选软件（如 Fluent、ParaView、FreeCAD）目前没装、不影响先用离线功能？
```

### 3. 预期现象与回执
- 如果你电脑缺 Git 或 Python 3.12，AI 会先征求你授权，你回复“同意”并在 Windows 弹窗点“是”后，AI 会自动装好并继续往下执行。
- 全部完成后，AI 会汇报“独立运行环境已建好，依赖检查无冲突”；即使你电脑没装 Fluent，也会明确告诉你离线体检、几何检查、数据处理和科研绘图已就绪。

### 4. 常见排障
- **自动安装时弹出 Windows 管理员确认框（UAC）**：直接点“是”放行即可；装完如果终端还没立刻识别新装的 Git/Python，AI 会自动刷新路径或提示你重开一下对话窗口继续。
- **如果电脑受公司网络限制无法自动拉取安装包**：AI 会改用国内镜像或直接给你官方直链，你双击“下一步”装完后告诉 AI“装好了，继续”即可。
- **下载速度慢或网络超时**：直接回复 AI：“网络太慢了，请换国内镜像源重新帮我安装”。
- **`py -3.12` 在受限环境/沙盒里提示 `No installed Python found!`**：请改用 `python` 或直接调用项目内已建好的 `.\.venv\Scripts\python.exe`（不要依赖 Windows `py` 启动器注册表）。

### 5. 进入下一步前提
AI 明确告诉你“安装完成，没有冲突报错”，就可以进入下一步。

---

## 步骤 1.2：让 AI 自动寻找本机软件并保存本机设置

### 1. 目的
让 AI 自动去扫描你电脑上有没有装 Ansys Fluent、ParaView（专业三维画图软件）或 FreeCAD（免费三维建模软件），把它们的位置记在本机配置文件里，以后每次仿真就不用再手动找了。**你不用自己找安装文件夹，也不用自己敲命令——直接复制下面的方框发给 AI 即可。**

### 2. 给 AI 的 Prompt
```text
请帮我扫描电脑上已经安装的相关工程软件，并保存好本机配置（不要改动项目源码）：

我已知的软件位置（如果你不知道，全部留空让 AI 自动找即可）：
- Ansys Fluent 安装目录：【请填写，例如 D:\Program Files\ANSYS Inc\v242，不知道就留空】
- ParaView 安装目录（可选）：【不知道就留空】
- FreeCAD 安装目录（可选）：【不知道就留空】

请你完成以下操作：
1. **不要只检查 PATH 或 config.toml！** 请主动扫描常见安装根目录（例如 `C:\Program Files`、`C:\Program Files (x86)`、`D:\Program Files`、`D:\Tools`、`D:\software`、`E:\` 及 `AppData\Local`/`Roaming`）查找 `fluent.exe`、`pvpython.exe`、`freecadcmd.exe` 和 `gmsh.exe`（注意：Gmsh 常随 FreeCAD 一同附带在 `<FreeCAD>\bin\` 下）。
2. 先用“预览模式（`omp-fluent config --dry-run`）”用大白话把准备保存的配置展示给我看，确认不会泄露我的许可证信息或密码。
3. 确认安全后，把本机配置写入我电脑专属的 `config.toml`（位于 `%APPDATA%\omp-fluent\config.toml`，不要写进 Git 仓库里）：
   - `omp-fluent config --ansys-root "<ANSYS v242 目录>" --license-file "<端口@主机>" --pvpython "<ParaView>\bin\pvpython.exe" --freecad-exe "<FreeCAD>\bin\freecadcmd.exe"`
4. 运行一次环境体检（`omp-fluent doctor --json`）与渲染后端探测，用大白话做成表格发给我：哪些软件“已就绪”，哪些软件“未安装（可选）”。
```

### 3. 预期现象与回执
- AI 会先给你看一份脱敏后的配置预览（许可证端点自动显示为 `<REDACTED_LICENSE>`），再写入你电脑自己的 `config.toml`。
- 环境体检结果会显示 `overall: "OK"`（没装 Fluent 也绝不会报故障红灯，而是如实显示 `DEGRADED` 或 `unavailable`）。

### 4. 常见排障
- **电脑明明装了 Fluent / ParaView / FreeCAD，但 `doctor` 报 `unavailable`**：说明该软件不在系统 `PATH` 中，且尚未写入 `%APPDATA%\omp-fluent\config.toml`。让 AI 按上面的扫描规则找到精确的 `.exe` 路径后，用 `omp-fluent config` 补录即可；如果仍没找到，把桌面图标右键 →“打开文件所在的位置”看到的路径复制给 AI。
- **Gmsh 已随 FreeCAD 附带但不在 `PATH`**：`scripts/gmsh_step_mesh.py` 如需调用 Gmsh，可直接使用 FreeCAD 内置 Python 或设置环境变量 `OMP_GMSH_PYTHON`。

### 5. 软件与官方包更新说明（供 AI 执行）

在后续维护或排查兼容性问题时，请严格按以下边界更新软件与官方包（**严禁破坏 `pyproject.toml` 中的版本约束与本机隔离环境**）：

| 组件 | 更新方式 | 更新后必做的复核 |
| --- | --- | --- |
| **OMP Fluent 核心与官方 Python 包** | 在项目 `.venv` 内执行：<br>`.\.venv\Scripts\python.exe -m pip install -e ".[all,dev]"`<br>如需仅升级兼容范围内的官方包：`.\.venv\Scripts\python.exe -m pip install --upgrade "ansys-fluent-core>=0.43,<0.46" h5py pyvista matplotlib mcp pydantic` | 1. `.\.venv\Scripts\omp-fluent.exe doctor --json`<br>2. `.\.venv\Scripts\python.exe -m pytest -q`<br>3. `.\.venv\Scripts\python.exe scripts\check_all.py --group static` |
| **Ansys Fluent 24.2（SP0–SP05）** | **不通过 `pip` 更新求解器本体**，须使用 Ansys 官方安装包 / Service Pack 补丁；更新前先关闭所有正在运行的求解会话 | 重跑 `omp-fluent profile generate` & `verify`，并做一次许可探针确认 `PROBE_PASS` |
| **ParaView（`pvpython`）** | 从 [paraview.org](https://www.paraview.org/download/) 下载新版本官方安装器（或 `winget`）安装；若安装路径含版本号变化（如 `ParaView-6.x`），**务必更新本机配置**：`omp-fluent config --pvpython "<新路径>\bin\pvpython.exe"` | 核对 `pvpython.exe --version` 与 `omp-fluent doctor --json` 中 `paraview_pvpython: available` |
| **FreeCAD（含内置 Gmsh）** | 从 [freecad.org](https://www.freecad.org/downloads.php) 或 `winget` 更新；若目录路径变化，更新 `omp-fluent config --freecad-exe "<新路径>\bin\freecadcmd.exe"`；检查 `<FreeCAD>\bin\gmsh.exe` 是否同步更新（独立 Gmsh 副环境用 `pip install --upgrade gmsh`） | 核对 `omp-fluent doctor --json` 中 `freecad_cmd: available` |

可以直接复制下面的 Prompt 让 AI 安全检查并更新：

```text
请帮我安全检查并更新 OMP Fluent 依赖的官方 Python 包与本机外部软件（不要破坏隔离环境，也不要跳过版本约束）：
1. 先列出当前 `.venv` 中 `omp-fluent-mcp`、`ansys-fluent-core`、`h5py`、`pyvista`、`matplotlib`、`mcp`、`pydantic` 的版本，以及本机 `config.toml` 里记录的 `ansys_root`、`pvpython`、`freecad_exe` 当前实际版本。
2. 对比 `pyproject.toml` 的版本范围，先给我看“计划升级列表与变更影响”，等我回复“同意”后再执行更新。
3. 如有外部软件（ParaView / FreeCAD / Gmsh）新版本路径变化，请帮我用 `omp-fluent config` 同步更新 `%APPDATA%\omp-fluent\config.toml`（不要写入 Git 仓库）。
4. 更新完成后，重跑 `omp-fluent doctor --json`、`pytest -q` 和 `scripts/check_all.py --group static` 并用中文汇报结果。
```

### 6. 进入下一步前提
AI 发来一份清晰的软件就绪表格，且核心离线工具显示正常。

---

## 步骤 1.3：做一次免费离线体检（不消耗任何软件许可）

### 1. 目的
在真正接入 AI 助手之前，先让项目自带的 **6 个免费离线小测试** 跑一遍，确保几何检查、网格门禁、数据统计、$y^+$/GCI 核算、知识记忆库和科研图件质检全都能在你的电脑上正常工作。

### 2. 给 AI 的 Prompt
```text
请帮我做一次完整的“零许可离线体检”（不要启动 Fluent，不要消耗许可证，不要修改任何项目文件）：

1. 为我这台电脑生成并核验一次本机 Fluent 24.2 适配档案（如果我没装 Fluent，请按离线模式生成并告诉我结果）。
2. 运行项目自带的 6 个离线演示案例，把结果输出到演示专用临时目录里。
3. 运行一次全项目自检，确认记忆库、29 个工具、操作手册和全部基础测试都通过。
4. 用通俗易懂的中文总结结果：告诉我是不是全部通过了；如果有任何一项没通过，请直接告诉我原因和下一步怎么办。
```

### 3. 预期现象与回执
- AI 会汇报：**6 个离线演示全部通过**、**全部基础检查与测试通过**。

### 4. 常见排障
- 如果提示某项离线测试失败，直接复制这句话连同报错发给 AI：
  > `我不是计算机专业，看不懂刚才这段体检报错。请用大白话告诉我哪一项没通过、是什么原因，并帮我直接修好（不要改动我的全局环境）。`

### 5. 进入下一步前提
离线演示和全项目自检全部通过 → 恭喜！点击进入 **[第二步：安装并连接 AI 助手（OMP）](02-omp-agent.md)**。
