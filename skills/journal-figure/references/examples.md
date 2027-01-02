# 独立任务示例

热点对照、重建诊断以及对应的受控 Run、Study 声明优先使用[分析图示例](analysis.md)。下列示例保留手工面板和其他图型的原有接口。

以下均为合成数据示意。每个 JSON 代码块是一个完整任务。文件路径相对任务 JSON 所在目录，禁止越界或引用无关项目。以第一个任务为例，先确认 `flow.cas.h5` 和 `flow.dat.h5` 为配对的三维场、长度为米且有 volume 区。将示例中的位置和字段换成已核实的值。

```powershell
omp-fluent render plane.json --check
omp-fluent render plane.json --out proof
```

## 斜切面压力

```json
{
  "sources": {"A": {"plane": {
    "kind": "cff", "case": "flow.cas.h5", "zone": "volume", "coord_unit": "m",
    "origin_m": [1, 1, 0.5], "normal": [1, 0.6, 0.2]
  }}},
  "vizspec": {"macro": "contour_2d", "sources": [
    {"run_id": "A", "observation_id": "plane", "field_id": "pressure", "unit": "Pa"}
  ]},
  "publication": {"preset": "sci-single-col", "tiff": true}
}
```

已核验 Run 可将 `"case": "flow.cas.h5"` 换为 `"run": "指定的相对目录"`。独立读回要求终解与台账哈希一致。斜面矢量将宏改为 `vector_quiver`，字段和单位改为 `speed`、`m/s`。多截面分别命名并按站位指定原点和法向。指定 ParaView 时在两条命令末尾都加 `--backend paraview`。

## CSV 压力剖面

同目录的 `profile.csv` 包含 `x,p` 表头和以米、帕表示的数值行。另有 XY 或 TRN 时使用对应 `kind`。TRN 指定残差列名、单位 `1` 和 `residual_monitor` 宏。

```json
{
  "sources": {"A": {"profile": {
    "kind": "csv", "path": "profile.csv", "x": "x", "x_unit": "m", "unit": "Pa"
  }}},
  "vizspec": {"layout": {}, "panels": [{
    "panel_id": "profile", "slot": {"row": 0, "col": 0}, "renderer_id": "xy_profile",
    "style": {"x_label": "Position (m)", "y_label": "Pressure (Pa)"},
    "sources": [{"run_id": "A", "observation_id": "profile", "field_id": "p", "unit": "Pa"}]
  }]},
  "publication": {"preset": "sci-double-col"}
}
```

## 无外部文件的动画自检

```json
{
  "animation": true,
  "publication": {"preset": "sci-single-col", "field_display": "cell"},
  "batch": [
    {
      "figure_id": "frame-01", "time_s": 0,
      "fields": {"A": {"mid": {"vof": {
        "unit": "1", "points_m": [[0,0],[1,0],[1,1],[0,1]],
        "association": "cell", "faces": [[0,1,2],[0,2,3]], "values": [0,1]
      }}}},
      "vizspec": {"macro": "contour_2d", "sources": [
        {"run_id": "A", "observation_id": "mid", "field_id": "vof", "unit": "1"}
      ]}
    },
    {
      "figure_id": "frame-02", "time_s": 0.1,
      "fields": {"A": {"mid": {"vof": {
        "unit": "1", "points_m": [[0,0],[1,0],[1,1],[0,1]],
        "association": "cell", "faces": [[0,1,2],[0,2,3]], "values": [0.5,1]
      }}}},
      "vizspec": {"macro": "contour_2d", "sources": [
        {"run_id": "A", "observation_id": "mid", "field_id": "vof", "unit": "1"}
      ]}
    }
  ]
}
```

常规批量可省略 `animation`。批次为 1–128 个完整任务，`figure_id` 必须唯一。动画至少两帧，要求真实时刻严格递增、固定几何与展示参数。外部文件的 `time_s` 标在各来源上，嵌入字段的时间写在该帧顶层。以帧间物理时间差决定相对播放时长，最后一帧沿用上一间隔。GIF 用于预览，定量分析回到原始场和逐帧 CSV。

### 论文图组

[组合示例](workflows.md)给出可执行的同线原值与重建对照。把出版参数写入 `publication`，保持原始字段、单位和测线不变。先预检，再在新目录导出并审查清单。
