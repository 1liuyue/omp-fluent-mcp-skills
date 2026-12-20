# 第三步：模型的接入与三角色异质审查配置

> 上一步：[第二步：Agent 的安装与使用（OMP）](02-omp-agent.md) · 下一步：[20 个可复制 Prompt 示例库](../prompts/README.md)

---

## 步骤 3.1：生成本机 `.omp/config.yml`（不提交私钥）

### 1. 目的
基于模板 `.omp/config.example.yml` 创建本机 `.omp/config.yml`（已被 `.gitignore` 忽略），为三个仿真角色分配不同模型族以实现轻量异质审查。

### 2. 给 AI 的 Prompt
```text
请帮我复制 `.omp/config.example.yml` 为 `.omp/config.yml`（确认 `.omp/config.yml` 已在 `.gitignore` 中，绝不写入明文 API Key）：
- 规划角色 `cfd_planner`：默认 Gemini（可按我提供的模型名修改）
- 执行角色 `cfd_runner`：默认 DeepSeek（可按我提供的模型名修改）
- 审查角色 `cfd_review`：默认 GPT（可按我提供的模型名修改）
请确认回退链严格不跨入审查模型族，并告诉我需要配置哪些环境变量名来提供 API Key。
```

### 3. 预期现象与回执
- 生成 `.omp/config.yml`，`git status` 不显示该文件（已忽略）。
- 三个角色的模型配置清晰分离，`cfd_runner` 的回退链不包含 `cfd_review` 同族模型。

### 4. 常见排障
- 团队只有两个模型厂商：可以将 `cfd_planner` 与 `cfd_runner` 设为同一执行族，但**审查角色 `cfd_review` 必须保持异质模型族**并在全新上下文中只读审查磁盘证据。

### 5. 进入下一步前提
本机 API Key 环境变量已按提示配置在系统/用户环境中（非仓库内）。

---

## 步骤 3.2：按任务风险验证轻量调度与权限边界

### 1. 目的
理解 OMP 角色调度与 `omp_platform` 机械门禁的职责分工，避免把简单任务过度重型化。

### 2. 给 AI 的 Prompt
```text
请阅读 `.omp/agents/` 下的三个角色定义与 `docs/ai/multi-model-review.md`，向我说明：
1. 哪些低风险任务（如离线巡检、单图复绘）应该在主会话直接完成（0 额外代理）？
2. 哪些高风险任务（如改网格、边界条件、正式交付）必须触发 `cfd-planner → cfd-reviewer(预审) → cfd-runner → cfd-reviewer(终审)`？
3. 为什么即使三个角色都通过，最终激活 Permission Grant 与签发 `Physical PASS` 仍必须走带外 CLI？
```

### 3. 预期现象与回执
- AI 清晰阐述四档风险路由与防自授权底线（MCP 内最高 `EVIDENCE-COMPLETE`，`Physical PASS` 须人工带外签核）。

### 4. 常见排障
- 若发现简单问答也启动了多个子代理：检查是否误触发了高风险交付指令，明确说明“只读离线体检，在主会话直接完成”。

### 5. 进入下一步前提
全部三步配置完成！现在可以直接前往 [20 个可复制 Prompt 示例库](../prompts/README.md) 开展实际仿真。
