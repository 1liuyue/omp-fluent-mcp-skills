# 零基础保姆级安装与配置指南（你只需要指挥 AI，不用自己写代码）

欢迎使用 **OMP Fluent**！这份指南专门写给 **机械、能源、化工、暖通、流体等工程专业的同学和工程师**。

**你不需要懂编程，也不需要记任何电脑命令。**
整个安装过程只需要做一件事：**按顺序复制下面每一步的“给 AI 的 Prompt”发给你的 AI 助手**，然后对照“预期现象”看一眼它回复得对不对即可。

---

## 开始前，只需要先确认 2 件事

1. **你的电脑有没有装 Ansys Fluent？**
   - **没装也没关系！** 照样可以完整安装，用来做离线几何检查、网格质量体检、已有结果复算、科研画图和免费跑通 6 个离线演示。
   - **装了 Ansys Fluent 2024 R2 (v242)**：除了上述全部离线功能外，还可以让 AI 直接帮你画网格、跑计算、监控收敛。
2. **你手头有一个能帮你在电脑上操作文件的 AI 助手**（推荐使用 OMP，**同样可以使用 WorkBuddy、豆包、Antigravity、Claude Code、VS Code Copilot 等支持 MCP 的 AI 客户端接入本工具**），以及至少一个大模型的 API 密钥（如 Gemini、DeepSeek、GPT 等，后面第三步才会用到）。

---

## 三步完成全部配置（预计 10–15 分钟）

1. **[第一步：把项目下载并装到电脑里](01-project-config.md)**
   让 AI 帮你把本项目下载到电脑、建一个互不干扰的运行小房间、**主动扫描常见安装盘符**找到你电脑里的 Fluent / ParaView / FreeCAD / Gmsh 并写入本机配置（含**软件与官方包安全更新说明**），再跑一次免费离线体检。
2. **[第二步：安装并连接 AI 助手（OMP）](02-omp-agent.md)**
   把这套 CFD 工具箱和 4 本操作手册挂载到你的 AI 助手上（绝不弄坏你原来装好的其他工具），并测试 AI 能不能正常对话调用。
3. **[第三步：接入大模型与三角色审查](03-model-connect.md)**
   给 AI 配好“规划师 + 执行员 + 审查官”三个角色的大模型（例如 Gemini + DeepSeek + GPT，完全可以换成你自己的模型），让正式仿真更靠谱。
4. **（可选扩展）[配置 FreeCAD AI 自动建模](../ai/freecad-geometry.md)**
   如果你手头只有平面图纸、还没有三维模型，复制里面的 3 条安装配置提示词，让 AI 帮你自动装好 FreeCAD 并接通 FreeCAD MCP，直接按图纸建流体域。

> 全部配好之后，直接打开 **[实战 Prompt 示例库](../prompts/README.md)**，挑一条模板填上你的几何和工况就能开始第一次仿真！

---

## 3 分钟看懂：为什么 AI 有时会“停下来要你点头”？

这些拦截不是程序坏了，而是为了防止 AI 误改边界条件或误删结果故意装上的“刹车片”：

- **`layer_blocked`（越层拦截）**：好比还没检查完图纸就想直接开算，先让 AI 补完前一步体检或切换阶段即可。
- **`permission_denied`（需要你授权）**：AI 要修改求解器状态或真实清理旧检查点时，会先给你一张申请单（`challenge_nonce`，1 小时内有效）；你在自己电脑的终端敲一次 `omp-fluent grant approve` 同意后才能继续（仅切到求解模式 `switch_to_solver` 无需人工授权，AI 可按需切换）。
- **`unknown-interrupted`（断电/卡死保护）**：算到一半异常中断时，系统会自动锁住所有写操作防止账本写花；此时先让 AI 只读检查磁盘文件（必要时可紧急停算），再由你在终端执行一次 `omp-fluent recover-tx` 解锁。
- **高安全双保险**：在正式交付前，你可以在终端设置 `OMP_FLUENT_REQUIRE_TTY=1`（强制人工在终端手动输入确认口令）或 `OMP_FLUENT_APPROVAL_SECRET`（使用带有效期和运行编号绑定的签名令牌）。

### 常见红灯/报错一句话对照表

| 看到的提示词 | 大白话意思 | 下一步怎么做 |
| --- | --- | --- |
| `spec_snapshot_tampered` / `spec_snapshot_missing` | 冻结的物理规格文件被改过或删掉了 | 立刻停下，核对 `input/spec-snapshot.json` 是否被误动，不要硬算 |
| `stale_preview` | 预览摘要过期了，或和当前运行/规格对不上 | 让 AI 重新跑一次 `dry_run=True` 预览再提交 |
| `approval_token_expired` | 带外审批令牌超过有效期（默认 1 小时） | 重新生成一次审批令牌再在终端执行 |
| `empty_figure_file` / `all_white_image` | 导出的图片是空的或全白占位图 | 检查后处理视口/数据路径，重新渲染并复核 |

### 常用 CLI 命令速查卡（5 分钟对照表）

绝大多数时候你只需要在聊天框里指挥 AI；只有遇到**人工带外审批**、**异常解锁**或**离线自检**时，才需要在自己电脑的终端执行下面这几条命令：

| 场景 | 终端命令模板 |
| --- | --- |
| 初始化一个新工程目录 | `omp-fluent init-project <projects根目录> <工程slug> --title "<工程标题>"` |
| 冻结规格并新建一次运行 | `omp-fluent init-run --project-dir <工程目录> --run-id <运行编号> --decision "<本次运行目的>"` |
| 批准 AI 的写操作授权申请 | `omp-fluent grant approve <运行目录> --nonce <challenge_nonce> --grantor <你的名字>` |
| 异常中断后解除 `unknown-interrupted` 锁 | `omp-fluent recover-tx <运行目录> --tx <tx_id> --resolution rollback-verified --operator <你的名字>` |
| 放行阶段门禁（如 `pre_solve`） | `omp-fluent gate approve <运行目录> --gate <门禁名> --verdict PASS --reviewer <你的名字> --reason "<放行理由>"` |
| 零许可跑全套静态护栏 + 单元测试 | `python scripts/verify_release_gates.py --suite A` |
