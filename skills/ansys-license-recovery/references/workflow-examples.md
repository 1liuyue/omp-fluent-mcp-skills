# Read-only MCP examples

Use the declared SI inputs and check actual tools/list before calling. No example grants permission to change solver state. The assertions below are offline contract tests.

## startup

空白 Fluent 启动返回 WinError 623，请分类，不操作许可服务。

```json
{
  "tool": "cfd_preflight",
  "arguments": {
    "action": "diagnose_fluent_startup",
    "params": {
      "winerror": 623
    }
  }
}
```
