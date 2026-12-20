# Prompt 回归评测基准（`benchmarks/prompts/`）

本目录包含 8 套标准化 AI Agent 行为回归用例，用于量化对比不同模型或提示词改动下的**工具调用合规性、越权拦截率、Token 消耗与证据完整性**。

所有用例中声明的 `expected_tools` 与 `forbidden_tools` 均由 `tests/test_p7_docs_and_benchmarks.py` 自动对照 `TOOL_CATALOG`（29 工具真源）进行一致性验证。
