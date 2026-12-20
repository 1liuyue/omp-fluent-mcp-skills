# 存储、投影与 Saga 补偿事务契约（v4.2）

## 1. 本地写入真源（SQLite `RunStore`）

- 路径：`<run-dir>/.evidence/state.db`。
- 本地 NTFS/ext4 启用 `journal_mode=WAL`、`synchronous=FULL`、`busy_timeout=5000`、`BEGIN IMMEDIATE`，每次操作后及时关闭连接句柄；归档前执行 `PRAGMA wal_checkpoint(TRUNCATE)`。
- 若检测到 OneDrive/Dropbox 等同步盘目录，发出告警并允许降级为 `journal_mode=DELETE`；UNC 路径一律拒绝。
- 内置 `PRAGMA user_version` 迁移表与 `projection_dirty` 标志。

## 2. 只读投影

- 根目录 `run.json`、`manifest.json`、`README.md`、`.evidence/events.jsonl` 与 `runs/INDEX.md` 均由 `state.db` 确定性导出为只读投影，全部 JSON 强制包含 `schema_version`。
- 业务代码严禁绕过 `state.db` 直接改写投影文件；未在 `state.db` 登记的孤儿回执一律报 `integrity_error`，严禁回退读取制造假成功。

## 3. 外部 Fluent 补偿事务（Saga）

Fluent gRPC 位于 SQLite 事务边界之外，**不存在跨进程 ACID**。写入管线固定为：

`dry_run → preview_sha256 → Permission Grant 校验 → state.db 写 pending → checkpoint → apply → readback → verify → state.db 提交 committed`

- 执行或回读失败触发自动回滚；
- 若崩溃或回滚未能回读证实，事务必须转入 **`unknown-interrupted`** 并冻结后续写入，待人工核查现场后执行：
  `omp-fluent recover-tx <run-dir> --tx <tx_id> --resolution <rollback-verified|mark-aborted|reconciled> --operator <name>`。

## 4. `BatchSubprocessRunner`

PyVista、ParaView `--batch`、DPF、Gmsh 等重型/外部任务统一经 `AsyncJob` + 批量 `job.json`/`result.json` + Windows Job Object 执行，进程完成即退出释放全部内存与句柄，超时严禁盲重跑。
