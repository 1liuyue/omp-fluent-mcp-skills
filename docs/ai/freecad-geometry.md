# FreeCAD AI 自动化流体域建模指南（零基础安装 · MCP 配置 · 可复制提示词）

本指南面向**非计算机专业人员**，用最简单的方式带你打通：
**自动安装 FreeCAD → 接入 FreeCAD MCP → 看懂平面图纸并只建“流体域” → 自动标注三视图核对尺寸 → AI + 人工双签核进入正式仿真**。

> **不需要自己写代码、不需要记命令！** 只要把下面对应的提示词（Prompt）复制发给你的 AI 助手（兼容 **OMP、WorkBuddy、豆包、Antigravity、Claude Code、VS Code**），由 AI 帮你一步步操作，你只需要在关键节点点头授权和核对尺寸即可。

---

## 一、先看懂 2 条底线（防止误操作）

1. **三区隔离，绝不污染原始图纸和正式几何**：
   | 文件夹 | 作用 | 谁能写 |
   | --- | --- | --- |
   | `projects/<项目名>/inputs/drawings/` | 放你的原始 2D 图纸（PDF / PNG / DXF） | 只读（AI 严禁修改） |
   | `projects/<项目名>/work/geometry/` | **草稿工作区**：放建模脚本、草稿 `.step`、尺寸三视图截图、核对表 | AI 可写、可反复修改 |
   | `projects/<项目名>/inputs/geometry/` | **正式输入区**：供 Fluent 网格划分使用的最终几何 | 仅允许双签核后通过 `promote-geometry` 晋级写入，绝不覆盖旧版 |

2. **CFD 建模铁律——只建“流体域”（Fluid Domain Only）**：
   - 流体仿真只关心**气体或液体流过的内部空腔**，不关心外部铁皮多厚、螺栓孔、倒角、加强筋、铭牌等细节。
   - 所有面和体的名称必须用**纯英文**（例如 `inlet`、`outlet`、`wall`），避免中文导入 Fluent 变成乱码（`PF-MESH-NONASCII-STEP`）。

> **安全说明**：FreeCAD 属于高权限可选外部建模软件，不强制捆绑在核心工具箱内；如果你不做建模（已有现成 STEP 或网格），完全可以跳过本页，直接开始仿真。

---

## 二、第一步：安装 FreeCAD 并配好 MCP（直接复制发给 AI）

### 提示词 F1：检查电脑有没有装 FreeCAD，没装就经我授权自动安装
```text
请帮我检查电脑上有没有安装 FreeCAD（建议 1.0 及以上版本），并帮我完成安装准备：
1. 先只读检查我电脑里是否已经装了 FreeCAD（检查默认安装目录、环境变量以及 freecadcmd 命令行工具）。
2. 如果已经装好了，请告诉我版本号、安装路径，以及命令行模式（freecadcmd）是否可用。
3. 如果还没安装，请给出最省事的一键安装方案（例如通过 Windows 自带的 winget 安装官方 FreeCAD，或引导下载官方安装包），等我回复“同意安装”后再由你直接帮我执行安装，不要静默修改我电脑上的其他软件。
```

**预期结果**：AI 会告诉你是否已装好；如果没装，你回复“同意安装”，AI 就会自动下载安装好 FreeCAD，并确认路径可用。

---

### 提示词 F2：让 AI 自动安装 FreeCAD MCP 插件并接入我的 AI 客户端
```text
我现在已经装好 FreeCAD 了，请你帮我自动安装并配置 FreeCAD MCP 插件，让你可以直接操作 FreeCAD 帮我画三维模型：
- 我当前使用的 AI 客户端：【请填写，例如 OMP / WorkBuddy / 豆包 / Antigravity / Claude Code / VS Code】
- FreeCAD 安装路径（不知道就留空，请你自动查找）：【留空】

请你按下面步骤帮我办好（每一步涉及下载或改配置前先告诉我一声）：
1. 检查运行 FreeCAD MCP 所需的本地环境（Python / uv / uvx），如果缺少 uv 且需要安装，请先征得我同意后自动装好。
2. 自动把 FreeCAD MCP 的插件（Addon）安装到我电脑 FreeCAD 的用户插件目录（Mod/ 文件夹）里。
3. 在我当前 AI 客户端的 MCP 配置文件里，以“合并添加”的方式加入 freecad 服务（绝对不要覆盖或删掉我已有的 omp-fluent 或其他 MCP 服务）。
4. 全部配好后，用大白话告诉我：接下来我打开 FreeCAD 软件后，只需要在界面里点哪一个菜单/按钮就能启动连接（例如选择 FreeCAD MCP 工作台并点击 Start RPC Server）。
```

> **你需要手动点的一下（仅此一次）**：
> 打开 FreeCAD 软件 → 顶部工作台下拉菜单选 **`FreeCAD MCP`** → 点击 **`Start RPC Server`**。看到启动成功提示后，重启一下你的 AI 客户端（或刷新 MCP 工具列表）即可！

---

### 提示词 F3：验收 FreeCAD MCP 是否已经联通（只读测试）
```text
我已经在 FreeCAD 里启动了 RPC Server（也刷新了 AI 客户端）。
请你做一次只读连通性测试（不要新建、修改或删除我电脑上的任何文件）：
1. 检查 FreeCAD MCP 的连接状态和当前打开的文档列表。
2. 同时用 omp-fluent doctor 检查系统是否已经识别到 FreeCAD 就绪。
3. 用大白话告诉我是否已经完全联通；如果没连上，请直接指出是哪一步卡住了以及怎么一键修复。
```

---

## 三、第二步：日常建模、提流体域、改尺寸与双签核（直接复制）

### 提示词 F4：根据平面图纸或尺寸描述，建立“纯流体域”模型 + 自动标注核对
```text
请帮我用 FreeCAD 根据图纸建立三维 CFD 仿真模型，严格遵守“只建流体域”和“草稿隔离”原则：
- 所属项目文件夹：【请填写，例如 projects/pipe-heat-01】
- 原始平面图纸路径（PDF/PNG/DXF，如果没有图纸就留空）：【请填写路径，或留空】
- 关键尺寸要求：【请填写，例如 入口直径 100 mm，直管段长度 1200 mm，90 度弯头曲率半径 150 mm，出口直径 100 mm】
- 图纸单位：【请填写：mm 或 m】
- 需要命名的进出口和壁面：【请填写，例如 inlet, outlet, wall】

请你完成以下工作：
1. 只建立封闭水密的“流体域”实体（自动忽略螺栓孔、倒角、加强筋、铭牌等不影响流场的细节），所有名称一律使用纯英文。
2. 把建模脚本、草稿 STEP 文件（例如 fluid_domain_v1.step）、带关键尺寸标注的三视图/轴测图截图，以及尺寸核对表（dimension-check.json）全部写入项目的草稿区（work/geometry/），绝对不要直接放进只读输入区（inputs/geometry/）。
3. 自动核对所有关键尺寸是否在公差内、STEP 文件是否不含中文乱码。
4. 把尺寸核对对照表和三视图发给我人工核对，等我确认没问题再进入下一步晋级。
```

---

### 提示词 F5：从已有的三维实体装配体（含壁厚壳体）里提取内部“纯流体域”
```text
我手里已经有现成的三维结构模型（包含管壁/壳体厚度、法兰或外部零件），不能直接拿去算流场，请你用 FreeCAD 帮我提取内部的“纯流体域”：
- 所属项目文件夹：【请填写，例如 projects/valve-flow-01】
- 原始三维结构模型路径（STEP / IGES）：【请填写路径】
- 流体入口和出口的大致位置说明：【请填写，例如 左侧大法兰口为 inlet，右侧小法兰口为 outlet】
- 需要清理/堵住的无关开口（如果有）：【请填写，例如 顶部测压小孔直接堵平；没有就留空】

请你：
1. 保持原始模型只读不动，在草稿区（work/geometry/）通过封口/布尔求差等方式提取出封闭水密的内部流体域。
2. 导出纯英文命名的草稿 STEP，生成三视图与关键尺寸核对表（dimension-check.json）。
3. 核查是否存在细小缝隙、自相交或非封闭壳体，并把核对结果发给我确认。
```

---

### 提示词 F6：按我的意见修改草稿尺寸，并重新出图核对
```text
刚才核对草稿模型时，我想调整几个尺寸，请你帮我改模型并重新生成新版本草稿（不要覆盖旧草稿，版本号加 1）：
- 所属项目文件夹：【请填写，例如 projects/pipe-heat-01】
- 当前草稿文件路径：【请填写，例如 projects/pipe-heat-01/work/geometry/fluid_domain_v1.step】
- 需要修改的尺寸或结构：【请填写，例如 1. 入口直管段从 300 mm 延长到 500 mm；2. 弯头曲率半径改为 200 mm】

请你修改后：
1. 保存为新版本草稿（例如 fluid_domain_v2.step），更新带尺寸标注的截图与 dimension-check.json。
2. 用表格列出“修改前 vs 修改后”的尺寸对比，发给我再次人工确认。
```

---

### 提示词 F7：我已核对无误，帮我完成 AI + 人工双签核并晋级到正式输入区
```text
我已经认真看过了草稿区的三视图和尺寸核对表，确认所有关键尺寸都符合要求：
- 所属项目文件夹：【请填写，例如 projects/pipe-heat-01】
- 确认通过的草稿 STEP 路径：【请填写，例如 projects/pipe-heat-01/work/geometry/fluid_domain_v1.step】
- 我的核对人姓名/代号：【请填写，例如 ZhangSan】

请帮我完成双签核准备：
1. 检查草稿文件实时 SHA-256 校验和与 dimension-check.json 是否完全匹配，且 ai_check.status 为 verified。
2. 提醒我人工签核字段（human_signoff）确认无误后，生成可直接复制执行的带外晋级命令（omp-fluent promote-geometry），让我亲自在终端确认执行（或在我明确回复“执行晋级”后按规范完成登记）。
3. 晋级完成后，核对 inputs/input_manifest.json 中是否已成功记录该几何文件。
```

---

## 四、技术附录：`dimension-check.json` 契约与带外晋级命令

> 下面内容供 AI 自动校验与高级用户核查，日常使用直接复制上面的提示词即可。

### 1. `work/geometry/dimension-check.json` 标准格式

```json
{
  "schema_version": 1,
  "draft_file": "fluid_domain_v1.step",
  "draft_sha256": "<64-hex-sha256-of-draft>",
  "unit": "mm",
  "dimensions": [
    {"name": "inlet_diameter", "drawing_value": 100.0, "model_value": 100.0, "tol": 0.1, "match": true},
    {"name": "domain_length", "drawing_value": 1200.0, "model_value": 1200.0, "tol": 0.5, "match": true}
  ],
  "ai_check": {
    "status": "verified",
    "notes": "All fluid-domain key dimensions match drawing within tolerance; STEP is pure ASCII."
  },
  "human_signoff": {
    "approved": true,
    "reviewer": "<engineer-name>",
    "reviewed_utc": "2026-12-20T10:00:00Z"
  }
}
```

### 2. 带外哈希晋级命令（人工终审执行）

```powershell
omp-fluent promote-geometry `
  projects/<slug> `
  projects/<slug>/work/geometry/fluid_domain_v1.step `
  --dim-check projects/<slug>/work/geometry/dimension-check.json `
  --operator "<your-name>"
```

系统会强制校验 4 项机械门禁，任一不满足即拒绝晋级：
1. 草稿几何与 `dimension-check.json` 均位于 `work/geometry/`；
2. `ai_check.status == "verified"` 且 `human_signoff.approved == true` 且 `reviewer` 非空；
3. `draft_sha256` 与草稿文件当前实时 SHA-256 100% 一致（防签核后篡改）；
4. 目标文件名在 `inputs/geometry/` 中尚不存在（永不覆盖历史版本）。

### 3. 常见小问题排查

| 现象 | 原因与一键处理办法 |
| --- | --- |
| AI 提示连不上 FreeCAD | 请确认 FreeCAD 软件已打开，并在顶部工作台选择 `FreeCAD MCP` → 点击了 `Start RPC Server`。 |
| 导出的 STEP 在 Fluent 里边界变成 `____` 乱码 | 模型或体名称里混入了中文字符；直接让 AI 对草稿重新用纯英文命名导出，或用 `audit_step_file` 生成纯英文清洗副本。 |
| 电脑没开 FreeCAD 界面，只想后台自动跑脚本 | 可在提示词中告知 AI 使用无头模式（`freecadcmd` / `execute_code_headless`）生成草稿 STEP 与三视图。 |
