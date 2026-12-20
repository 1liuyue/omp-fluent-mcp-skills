# AI 自动化流体域建模生态（FreeCAD + 双签核晋级）

本生态将 **平面工程图纸 / 尺寸描述 → FreeCAD 参数化建模（仅建流体域） → 自动尺寸核对 → AI + 人工双签核 → 哈希晋级入 `inputs/geometry/`** 纳入完整可追溯闭环，确保建模过程绝不污染只读 `inputs/`。

## 1. 安全边界与目录隔离

| 位置 | 权限 | 用途 |
| --- | --- | --- |
| `projects/<slug>/inputs/drawings/` | **只读** | 存放原始 2D 工程图纸（PDF/DXF/PNG） |
| `projects/<slug>/work/geometry/` | **可写草稿区** | FreeCAD 建模脚本、草稿 `.step`、尺寸截图与 `dimension-check.json` |
| `projects/<slug>/inputs/geometry/` | **不可变源输入** | 仅允许通过带外 `omp-fluent promote-geometry` 哈希晋级写入，严禁覆盖 |

> **安全提示**：FreeCAD 为高权限可选外部组件（支持 GUI `FreeCADMCP` 与无头 `freecadcmd` 双路径），不随核心 wheel 强制捆绑；缺失时由 `omp-fluent doctor` 诚实报 `unavailable`。

## 2. 仅建流体域（Fluid Domain Only）原则

1. **忽略非流道实体细节**：螺栓孔、倒角、铭牌、外部加强筋等不影响流场的固体结构一律简化，避免网格畸变与单元暴涨。
2. **保证水密单一/多体 B-Rep**：内部流动构建封闭流体腔体（或直接对装配体做布尔求差提取流体域）；命名所有出入口与壁面区域时使用 **纯 ASCII 英文标识**（规避 `PF-MESH-NONASCII-STEP`）。
3. **显式单位声明**：统一按 SI（`m`）或明确标注 `mm` 导出 STEP，并记录关键特征尺寸（直径、长度、截面积、水力直径）。

## 3. 自动尺寸核对与 `dimension-check.json` 契约

建模完成后，AI 在 `work/geometry/` 生成草稿几何（如 `fluid_domain_v1.step`）、带标注的工程三视图截图，并写出 `work/geometry/dimension-check.json`：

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

## 4. AI + 人工双签核与哈希晋级

人工核对尺寸截图与 `dimension-check.json` 无误并填写 `human_signoff.approved = true` 与 `reviewer` 后，在终端执行带外晋级命令：

```powershell
omp-fluent promote-geometry `
  projects/<slug> `
  projects/<slug>/work/geometry/fluid_domain_v1.step `
  --dim-check projects/<slug>/work/geometry/dimension-check.json `
  --operator "<your-name>"
```

系统将强制校验：
1. 草稿与 `dimension-check.json` 均位于 `work/geometry/`；
2. `ai_check.status == "verified"` 且 `human_signoff.approved == true` 且 `reviewer` 非空；
3. `draft_sha256` 与当前草稿文件实时 SHA-256 100% 一致；
4. 目标文件名在 `inputs/geometry/` 尚不存在（绝不覆盖已有版本）。

晋级成功后，几何文件自动登记进 `inputs/input_manifest.json`，即可作为正式仿真输入进入 `fluent-sim-flow`。
