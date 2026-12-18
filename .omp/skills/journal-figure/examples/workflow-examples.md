# Read-only MCP examples

Use the declared SI inputs and check actual tools/list before calling. No example grants permission to change solver state. The assertions below are offline contract tests.

## figure

先检查当前客户端是否支持工作流参数发现，不写图。

```json
{
  "tool": "cfd_preflight",
  "arguments": {
    "action": "describe_workflow_actions",
    "params": {}
  }
}
```
