# FreeCAD 草稿、尺寸复核与晋级

只检查几何时用[几何诊断](geometry.md)，不导出。需要新建、修补或提取时，Runner 将脚本、模型、标注图、STEP 和核对记录都放在本项目 `work/geometry/`。外部脚本先用 `omp-fluent check-cad <script.py>` 做允许项检查；静态检查不证明已执行或几何正确，不能靠开放任意代码绕过限制。

1. **建目标域**：先区分内流空腔、外流包围域和共轭传热的固体/流体。保留影响流阻、换热和连通的细节。已有同项目 `inputs/geometry/` 或 `work/geometry/` 源可用 `omp-fluent geometry-features <cad> --through-passage --selectors <ports.json> --draft-project <project_dir>` 提取贯通流道。核对 `draft.path`、`draft.sha256`、`promoted=false` 和端口绑定；没有草稿回执不声称导出成功。
2. **回读导出物**：按原图或已确认尺寸逐项对照单位、坐标、进出口、截面尺寸、壁厚或间隙、体积、封闭性和区域接触，注明公差与差异。提供可核对标注；把本次 STEP 的 `draft_sha256` 和检查依据写入 `work/geometry/dimension-check.json`。只有实证相符才记 `ai_check.status="verified"`。
3. **双签核**：同一草稿还须有真实 `human_signoff.approved=true` 和非空 `human_signoff.reviewer`。没有人工签核就停在草稿；不可代填、借旧签名或用 `register-input` 绕过。改动草稿后重新回读和双签。
4. **受控晋级**：由具名操作者执行 `omp-fluent promote-geometry <project_dir> <draft.step> --dim-check <dimension-check.json> --operator <name>`，两份源文件均须在上述草稿目录。检查 `status=promoted`、`entry.rel_path`、`sha256`、`dimension_check_sha256`、`human_reviewer` 与 `inputs/input_manifest.json`。`signoff_incomplete`、`draft_hash_mismatch` 停止；同名输入不能覆盖，另用版本名。新输入重新核对冻结依据，不更改旧 Run。
