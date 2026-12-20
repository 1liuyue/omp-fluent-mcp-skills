# 状态流转与并发/重试/超时审查报告（2026-12-20）

- **基线提交**：`main@0ea225b`（PR #58 `fix/phase4-health-qoi-criteria`，含 PR #52–#58）。
- **检查范围**：只读静态源码审查，未修改任何代码、未启动 Fluent、未执行回归测试。
- **关联工作区未提交改动**（审查时已存在，保留原样）：
  - `AGENTS.md`（补记 `PROBE_PASS` + 许可组件 `HashMismatch` 处理口径）
  - `packages/omp-fluent-mcp/src/omp_platform/transactions/initialization.py`（未跟踪新增：`InitialState`）
  - `packages/omp-fluent-mcp/src/omp_platform/approved_transaction.py`
  - `packages/omp-fluent-mcp/src/pyfluent_mcp_compat/tool_transaction.py`
  - `packages/omp-fluent-mcp/tests/test_transaction.py`（新增 `InitialStateWireTests`）

> 本文仅记录当前源码中的真实状态机、并发、重试与超时风险及具体反例路径；具体修复策略待确认后再实施。

---

## 1. 端到端全状态流转总图

覆盖 Run/权限/门禁/签核、`SessionLifecycle`、`ApprovedTransaction`、`recovery_state_machine`、`WarmWorkerPool` 及未进主锁的旁路路径。

```mermaid
flowchart TD
    %% ================= 1. Run 与权限/门禁/签核 =================
    subgraph RUN["1. Run、权限、门禁与签核生命周期"]
        R0["创建运行: create_run / init_run"] --> R1["run.json + gates.json (未授权)"]
        R1 --> G0{"request_permission_grant"}
        G0 -->|"scope=read-only / write-approved / full-delegation + GRANT"| G_ACT["grant.status = active"]
        G_ACT -->|"revoke_grant"| G_REV["grant.status = revoked"]
        G_ACT -->|"contract_revision 或 task_sha256 变更"| G_STALE["grant 失效 (stale)"]
        R1 --> PRE["Frame / Preflight / Baseline / Mesh"]
        PRE -->|"ok"| STEP_OK["require_step 通过"]
        PRE -->|"blocker"| PRE_BLK["BLOCKED / 退回 L0"]
        STEP_OK --> TX_IN["进入 ApprovedTransaction"]
        G_ACT --> TX_IN
        G_REV -->|"拒绝写入"| TX_BLK_EARLY["TransactionBlocked (permission_denied)"]
        G_STALE -->|"拒绝写入"| TX_BLK_EARLY

        TX_DONE["证据落盘 / 运行审计"] --> GATE_EVAL["gate_evaluator"]
        GATE_EVAL --> V_UNK["UNKNOWN"]
        GATE_EVAL --> V_EC["EVIDENCE-COMPLETE (机械判定上限)"]
        GATE_EVAL --> V_FAIL["FAIL"]
        V_EC -->|"人工 APPROVE"| V_PASS["PASS (operator-review)"]
        V_EC -->|"full-delegation 有效"| V_DPASS["Delegated PASS"]
        V_FAIL -->|"人工 ACCEPT + consequence"| V_FA["FAIL-ACCEPTED (仅解除结构阻塞)"]
        V_PASS -->|"全部门禁闭合且 signoff 有效"| PROM["promote_round: v1 -> v2+"]
        V_DPASS -->|"全部门禁闭合且 grant 仍匹配"| PROM
    end

    %% ================= 2. 实时会话与操作锁 =================
    subgraph SESS["2. SessionLifecycle 与实时连接状态"]
        S_DISC["未连接 / detached"] -->|"connect() 检查 UNC & profile_gate"| S_CONN_TRK["track('connect'): state=running"]
        S_CONN_TRK -->|"其他工具进入"| S_BUSY["返回 operation_in_progress"]
        S_CONN_TRK -->|"连接成功: state=finished"| S_READY["已连接 (idle)"]
        S_CONN_TRK -->|"失败"| S_CONN_ERR["ConnectErrorResult + 写回执"]
        S_READY -->|"resilient_mode=True (已离开 track)"| S_RES["to_thread(_enable_resilient)"]
        S_RES -->|"失败"| S_RES_FAIL["disconnect() -> resilient_enable_failed"]
        S_RES -->|"成功"| S_READY
        S_READY -->|"run_code / snapshot / resilient 写"| S_RUN["track(op): state=running"]
        S_RUN -->|"其他受锁工具"| S_BUSY
        S_RUN -->|"正常/异常退出 + parse_solver_output"| S_FIN["state=finished + persist_operation_receipt"]
        S_FIN -->|"若 stdout 含 fluent_tui_error"| S_TUI_ERR["回执已写 ok / 返回错误"]
        S_FIN --> S_READY
        S_RUN -.->|"绕过锁直通"| S_BYPASS["get_monitors / interrupt_solver"]
        S_READY -->|"disconnect()"| S_DISC
        S_READY -->|"gRPC 丢失"| S_DISC
    end

    %% ================= 3. ApprovedTransaction =================
    subgraph TX["3. ApprovedTransaction 写入生命周期"]
        TX_IN --> TX_PREV{"dry_run 或 preview_sha256?"}
        TX_PREV -->|"dry_run=True"| TX_DRY["返回 preview_sha256 (未授权未写)"]
        TX_PREV -->|"digest 不匹配"| TX_PREV_ERR["invalid_arguments (Stale preview)"]
        TX_PREV -->|"执行"| TX_LOCK{"transaction_lock (线程锁 + .transaction.lock)"}
        TX_LOCK -->|"竞争失败"| TX_CONT["TransactionContention (busy, retryable)"]
        TX_LOCK -->|"持锁"| TX_IDEM{"_existing_receipt(key)"}
        TX_IDEM -->|"scope 冲突"| TX_CONFLICT["TransactionConflict"]
        TX_IDEM -->|"已存在且 EVIDENCE-COMPLETE"| TX_REPLAY_OK["重放成功 (duplicate=True)"]
        TX_IDEM -->|"已存在且 FAIL/BLOCKED"| TX_REPLAY_FAIL["TransactionFailed (replayed-failure)"]
        TX_IDEM -->|"不存在"| TX_REV{"expected_revision 校验"}
        TX_REV -->|"不一致"| TX_REV_ERR["TransactionRevisionConflict"]
        TX_REV -->|"一致"| TX_AUTH1["第1次校验: require_step + require_grant"]
        TX_AUTH1 -->|"失败"| TX_BLOCKED["blocked (写回执 + emit blocked)"]
        TX_AUTH1 -->|"通过"| TX_VAL["validate() + requested()"]
        TX_VAL -->|"失败"| TX_ABT_VAL["aborted_validation"]
        TX_VAL -->|"通过"| TX_ADP{"checkpoint_adapter 存在且能力匹配?"}
        TX_ADP -->|"否"| TX_BLOCKED
        TX_ADP -->|"是"| TX_BEF["before() (+ 若 case_only_init: observe(False))"]
        TX_BEF -->|"失败"| TX_BLOCKED
        TX_BEF -->|"通过"| TX_ARM["adapter.arm()"]
        TX_ARM -->|"失败/无 identity"| TX_BLOCKED
        TX_ARM -->|"case_only_init"| TX_INIT_ARM["InitialState.arm(): 校验文件/网格 + 预演 rollback + verify_restore"]
        TX_INIT_ARM -->|"失败"| TX_BLOCKED
        TX_INIT_ARM --> TX_AUTH2
        TX_ARM -->|"非 init 且 requires_solution 但缺 data"| TX_BLOCKED
        TX_ARM -->|"有效"| TX_AUTH2["第2次校验: require_active_grant"]
        TX_AUTH2 -->|"已吊销"| TX_BLOCKED
        TX_AUTH2 -->|"有效"| TX_APPLY["operation.apply() (+ 若 init: check_files + observe(True))"]
        TX_APPLY -->|"异常"| TX_RB["_rollback_async() + readback + emit rollback"]
        TX_APPLY -->|"成功"| TX_READ["operation.readback() + readback_matches()"]
        TX_READ -->|"异常/不匹配"| TX_RB
        TX_READ -->|"匹配"| TX_VER{"verify() (可选 verify_iters + get_monitors 20x0.1s)"}
        TX_VER -->|"异常/NaN/触发回滚"| TX_RB
        TX_VER -->|"健康/跳过"| TX_AUTH3["第3次校验: require_active_grant"]
        TX_AUTH3 -->|"已吊销"| TX_RB
        TX_AUTH3 -->|"有效"| TX_REVW["write_run_revision(rev+1)"]
        TX_REVW --> TX_CMT{"commit_receipt(receipt_id)"}
        TX_CMT -->|"成功"| TX_OK["committed (EVIDENCE-COMPLETE) + emit success"]
        TX_CMT -->|"失败"| TX_REV_REV["尝试回退 revision -> _rollback_async -> 写 failure_payload(id=None) -> receipt_commit_failed"]
        TX_RB -->|"rollback.ok=True"| TX_RBD["rolled_back (FAIL, 写回执 + emit failed)"]
        TX_RB -->|"rollback.ok=False"| TX_RBF["failed / rollback unproven (escalate-human)"]
        TX_OK --> TX_DONE
    end

    %% ================= 4. 收敛恢复状态机 =================
    subgraph REC["4. recovery_state_machine"]
        RC0["locate_errors + _latest_continuity"] --> RC1{"verdict / allow_numeric_tuning"}
        RC1 -->|"escalate 或禁止调参"| RC_ESC["ESCALATE_HUMAN"]
        RC1 -->|"proceed 且无 blocker/非有限值"| RC_OK["HEALTHY"]
        RC1 -->|"revise 且有限"| RC_REV["REVISE_SCHEME"]
        RC1 -->|"需恢复"| RC_CHK{"有 last_checkpoint?"}
        RC_CHK -->|"否"| RC_ESC
        RC_CHK -->|"attempts>=1 且非有限或残差>1.5x"| RC_WORS["HALTED_RESIDUAL_WORSENED"]
        RC_CHK -->|"attempts>=max_attempts"| RC_BUD["HALTED_BUDGET_EXHAUSTED"]
        RC_CHK -->|"允许单变量尝试"| RC_TUNE["ROLLBACK_AND_TUNE"]
        RC_TUNE -->|"dry_run=False"| RC_ACT["apply_callback -> SolverEventLogger -> attempts+1 -> 写 recovery_plan.json"]
        RC_TUNE -->|"dry_run=True"| RC_PLAN["仅写/返回 recovery_plan.json"]
    end

    %% ================= 5. Warm Worker 池与回退 =================
    subgraph POOL["5. WarmWorkerPool 与子进程回退 (viz / plot / dpf)"]
        W0["run_child_module_file(timeout)"] --> W1{"_lease_worker(deadline)"}
        W1 -->|"槽位不存在"| W_STR["占位 STARTING (single-flight)"]
        W_STR -->|"spawn 成功"| W_BUSY["state = BUSY"]
        W_STR -->|"spawn 失败/超时"| W_FAIL["slot=FAILED -> notify_all -> 返回 None"]
        W_STR -->|"槽位已被替换"| W_DROP_NEW["close 新进程 -> 返回 None"]
        W1 -->|"IDLE 且 alive"| W_BUSY
        W1 -->|"IDLE 已死 / DEAD"| W_EVICT["pop + close -> 重试"]
        W1 -->|"STARTING / BUSY"| W_WAIT["cond.wait(remaining) -> 若 FAILED 或超时则返回 None"]
        W_BUSY -->|"remaining<=0"| W_REL_BAD["release(healthy=False) -> DEAD + close"]
        W_BUSY -->|"发送 req -> reader.join(remaining)"| W_RESP{"收到响应?"}
        W_RESP -->|"超时 / 管道异常 / id 不匹配 / 非 dict"| W_DROP["drop -> DEAD + close -> 返回 (None, False)"]
        W_RESP -->|"ok=True"| W_REL_OK["release(healthy=True) -> IDLE (TTL 驱逐) -> 返回 payload"]
        W_RESP -->|"ok=False"| W_REL_OK_ERR["release(healthy=True) -> IDLE -> 返回 (None, False)"]
        W_FAIL --> W_FB{"remaining > 0.05s?"}
        W_DROP --> W_FB
        W_REL_OK_ERR --> W_FB
        W_REL_BAD --> W_FB
        W_FB -->|"是"| W_ONE["one-shot subprocess.run(remaining)"]
        W_FB -->|"否"| W_TMO["返回 script_failed (timed out)"]
        W_ONE -->|"ok"| W_OUT["parse @@OMP_MCP_RESULT@@"]
        W_ONE -->|"超时/非零"| W_TMO
    end

    %% ================= 6. 旁路写与通知 =================
    subgraph SIDE["6. 未进主锁的旁路路径"]
        SW1["set_workflow_phase: enable all -> list_tools -> disable -> send_notification"]
        SW2["resilient_control(wait_for_standbys): 未同步且 resync=True 自动 checkpoint('auto-resync') + 再等一次"]
        SW3["simulation_report(export_*): 直接调 run_code"]
        SW4["refresh_human_views: 写 README.md + INDEX.md"]
        SW5["persist_error_receipt: receipt_guard / run_context(kwargs)"]
    end

    TX_APPLY -->|"backend.run_code / resilient_control"| S_RUN
    TX_AUTH2 -.->|"期间可能被调用"| G_REV
    S_RUN -.->|"出现发散/报错"| RC0
```

---

## 2. 问题总览表

| ID | 级别 | 类别 | 模块 / 位置 | 典型后果 |
| --- | --- | --- | --- | --- |
| SC-01 | 严重 | 重复/矛盾回执、假成功 | `evidence_io.py:1051-1076`, `approved_transaction.py:1455-1511, 1601-1646` | 孤儿 `applied` 回执被重放为成功，实际求解器已回滚 |
| SC-02 | 严重 | 重复计算 | `_adapter_base.py:285-322`, `_worker_pool.py:408-409`, `persistent_loop.py:83-92` | Warm worker 已执行但返回 `ok=False`/超时后，盲回退 one-shot 重跑 |
| SC-03 | 严重 | 状态卡死 / 句柄残留 | `_worker_pool.py:97-123, 188-211, 296-300, 358` | `close()` 无超时写 `stdin` 阻塞调用线程；`_spawn_worker` 泄漏句柄；跨过 deadline 仍置 `BUSY` 后自杀 |
| SC-04 | 严重 | 并发覆盖 / 权限复活 | `permission_grant.py:59-76, 120-129`, `approved_transaction.py:1756-1764` | 人工 `revoke_grant` 被 `_write_run_revision` 旧快照覆盖回 `active` |
| SC-05 | 严重 | 并发覆盖签核 | `tool_control.py:204-327, 368-406` | 并发 `approve_gate` 互相覆盖 `gates.json`；`promote_round` 检查与提升间无锁 |
| SC-06 | 高 | 并发窗口 / 状态错乱 | `backend.py:187-248, 433-456` | `resilient_mode` 挂载脱离 `track()`；远端断连残留 `_case_path`；`fluent_tui_error` 回执记 `ok` |
| SC-07 | 高 | 锁提前释放 / 重复执行 | `approved_transaction.py:943-954, 1453-1468` | 外层取消释放锁但底层线程仍运行；崩溃无 `in-progress` 占位导致重试重跑 `apply()`/`verify_iters`；`revision` 跳变 |
| SC-08 | 高 | 并发超预算 / 重复事件 | `recovery_state_machine.py:186-273`, `solver_event_logger.py:21-69` | 无锁并发突破 `max_attempts`；回调成功日志失败导致重复调参；`events.jsonl` 重复 `seq` |
| SC-09 | 高 | 乱序/重复通知、工具错乱 | `server.py:196-246` | 并发 `set_workflow_phase` 交错，短暂暴露写工具、工具集与 `_workflow_phase` 不一致、乱序通知 |
| SC-10 | 中 | 超时失配 / 签核作废 | `server.py:90`, `adapter_viz.py:32`, `evidence_io.py:465-478` | 客户端 30s 超时重试触发并发长渲染，自动升版本 `v1->v2+` 并把 `signoff_status` 重置为 `pending-signoff` |
| SC-11 | 中 | 隐藏副作用 / 超时翻倍 | `_backend_resilience.py:356-365`, `tool_session.py:22-24` | `wait_for_standbys` 默认 `resync=True`，超时自动写 `auto-resync` checkpoint 并再等一轮（`2 * timeout`） |
| SC-12 | 中 | 重复输出行 | `_transcript_fence.py:41-54`, `backend.py:424-436` | 分片/截断导致前缀后缀重叠匹配失败，拼接后报告行重复 |
| SC-13 | 中 | 位置参数漏记正式回执 | `error_receipt_typed.py:476, 493`, `error_receipt.py:583` | 仅检查 `kwargs`，位置参数传 `run_dir` 时错误回执静默降级为 ephemeral |
| SC-14 | 中 | 旁路 TOCTOU / 旧视图覆盖 | `server.py:879, 960`, `human_summary.py:489-523`, `initialization.py:146-148`, `approved_transaction.py:1242-1244` | 导出覆盖检查 TOCTOU；`refresh_human_views` 无锁；`InitialState` 回滚失败后会话停在已初始化且原 key 永久锁定 |

---

## 3. 详细说明与具体反例路径

### SC-01【严重】`commit_receipt` 半提交产生“假成功重放 + 矛盾回执”

- **位置**：
  - `packages/omp-fluent-mcp/src/omp_platform/evidence_io.py`（L1051-1076）
  - `packages/omp-fluent-mcp/src/omp_platform/approved_transaction.py`（L1455-1511, L1601-1646）
- **根因**：`commit_receipt` 先落盘 `raw/txn-<key>.json`（L1051），再写 `outputs.json`（L1064），最后登记 `manifest.json`（L1066）。若后两步抛错，物理文件已残留；而 `_existing_receipt()` 在 manifest 中查不到 `receipt_id` 时会回退直接读取 `raw/{receipt_id}.json`（L1629）。
- **反例路径**：
  1. 事务 T1（key=`K`）执行 `apply()`、`readback()`、`verify()` 全部成功。
  2. `write_run_revision` 把 `run.json` 更新为 `rev=1`。
  3. `commit_receipt` 先写出 `outcome="applied", verdict="EVIDENCE-COMPLETE"` 的 `raw/txn-K.json`。
  4. `_persist_output` 或 `register_artifact` 因文件占用、损坏或磁盘满失败抛错。
  5. T1 回退 `revision=0`，**回滚求解器**，再调用 `self._commit(failure_payload, receipt_id=None)` 写出一份新的 `"failed"` 回执并返回 `receipt_commit_failed`。
  6. 后续使用相同 `idempotency_key="K"` 重试时，`_existing_receipt()` 读到磁盘上的孤儿 `raw/txn-K.json` → 返回 `duplicate=True, verdict="EVIDENCE-COMPLETE"`（假成功），而求解器实际已被回滚，且证据库并存 `applied` 与 `failed` 两份矛盾回执。

### SC-02【严重】`WarmWorkerPool` 失败/超时无条件回退 one-shot → 重复计算

- **位置**：
  - `packages/omp-fluent-mcp/src/pyfluent_mcp_compat/_adapter_base.py`（L285-322）
  - `packages/omp-fluent-mcp/src/pyfluent_mcp_compat/_worker_pool.py`（L371, L390-409）
  - `packages/omp-fluent-mcp/src/pyfluent_mcp_compat/_workers/persistent_loop.py`（L83-92）
- **根因**：`get_worker_pool().call()` 对“未发起请求（无槽位/启动失败）”和“已发送请求但 `ok=False`/超时/输出异常”统一返回 `(None, False)`，且丢弃了 `envelope` 中的错误消息与 traceback；调用方随后无条件用 `subprocess.run` 重跑一遍。
- **反例路径**：
  1. `render_case_figure`（1800s）或 `dpf_probe_results`（900s）把请求写入 warm worker 的 `stdin`。
  2. `job_fn(params)` 已开始执行，随后抛出确定性异常，`persistent_loop.py` 返回 `{"id": req_id, "ok": False, "message": "..."}`。
  3. `_worker_pool.py:408-409` 丢弃错误并返回 `(None, False)`。
  4. `_adapter_base.py:316` 触发 one-shot `subprocess.run` 重新完整执行同一份任务；若原任务因超时仍在写同一 `out_dir`，两个子进程还可能并发损坏产物文件。

### SC-03【严重】`WarmWorkerPool` 卡死与句柄泄漏

- **位置**：`packages/omp-fluent-mcp/src/pyfluent_mcp_compat/_worker_pool.py`（L97-123, L188-211, L296-300, L358）
- **反例路径**：
  - **路径 A（调用线程阻塞）**：worker 卡死或管道缓冲已满导致 `reader.join(timeout=remaining)` 超时后，`_drop_worker` → `close()` 在**无超时**情况下执行 `proc.stdin.write(shutdown) + flush()`（L104-105），可能永久阻塞调用线程。
  - **路径 B（句柄残留）**：`_spawn_worker` 启动超时或 banner 解析失败时仅调 `proc.kill()`（L200, L207, L210），未 `wait()` 也未关闭 `stdin/stdout/stderr`，Windows 上易留存句柄与未退出的读取线程。
  - **路径 C（无效冷启动）**：`_lease_worker` 未在 `spawn` 返回后复查 `remaining <= 0`，直接把刚启好的进程入池并标为 `BUSY`（L296）；回到 `call()` L358 发现超时，立刻标 `healthy=False` 并销毁。

### SC-04【严重】`revoke_grant` / `create_grant` 无锁 → 权限吊销静默复活

- **位置**：
  - `packages/omp-fluent-mcp/src/omp_platform/permission_grant.py`（L59-76, L120-129）
  - `packages/omp-fluent-mcp/src/omp_platform/approved_transaction.py`（L1756-1764）
- **根因**：`create_grant` 和 `revoke_grant` 均未持 `run_transaction` 锁直接读改写 `run.json`；`_write_run_revision` 也仅在 `transaction_lock` 内读取最新 `run.json`，与 `permission_grant` 之间不互斥。
- **反例路径**：
  1. 事务 T1 在 L1398 完成第 3 次 `require_active_grant()` 并通过。
  2. T1 在 `_write_run_revision`（L1759）读到 `grant.status == "active"`, `transaction_revision == 0`。
  3. 管理员并发调用 `revoke_grant()`：写入 `grant.status = "revoked"` 并收到 `"status": "revoked"` 回执。
  4. T1 执行 L1764 `write_json("run.json", updated)`，用旧副本整份覆盖 `run.json` → **`grant.status` 被改回 `"active"`**，吊销静默失效。

### SC-05【严重】`approve_gate_tool` / `promote_round_tool` 无事务锁 → 签核互相覆盖

- **位置**：`packages/omp-fluent-mcp/src/pyfluent_mcp_compat/tool_control.py`（L204-327, L368-406）
- **反例路径**：
  - 两个人工/代理并发批准不同 gate（如 `mesh` 和 `convergence`），双方均在 L205 读出同一份 `gates.json`，分别改完一项后在 L314 整份写回，后写者静默覆盖前者签核。
  - `promote_round_tool` 在 L376 校验 `closure["closed"]` 与 signoff，在 L403 才调 `promote_version`，中间无锁，存在检查-提交窗口。

### SC-06【高】`connect(resilient_mode=True)` 脱离 `SessionLifecycle` + 状态残留 + 回执失真

- **位置**：`packages/omp-fluent-mcp/src/pyfluent_mcp_compat/backend.py`（L187-248, L433-456）
- **反例路径**：
  - **6A（并发挂载窗口）**：`track("connect")` 在 L189 已标记 `finished` 并放开锁，L207 才异步执行 `to_thread(_enable_resilient)`。并发调用看到 `finished` + `connected=True` 即可进入操作未挂载完的 `_solver`；若 `_enable_resilient` 失败触发 `self.disconnect()`（L220），会直接断开并发调用正在使用的会话。
  - **6B（断连残留）**：`disconnect()` 捕获 `UnsupportedRemoteFluentInstance`（L244-247）时清空了 `_solver` 和 `_journal_state`，未清 `_case_path` 与 `_resilient_events`，重连新算例前可能误触发 `_parametric_path_guard`。
  - **6C（回执矛盾）**：`run_code` 在 L433 先调 `finish(result)` 落盘 `status="ok"`，L438 才检查 `_fluent_error_text()` 返回 `fluent_tui_error`，导致 `session_status` / `receipts/*.json` 与实际返回值相反。

### SC-07【高】`ApprovedTransaction` 取消放锁与崩溃重放漏洞

- **位置**：`packages/omp-fluent-mcp/src/omp_platform/approved_transaction.py`（L943-954, L1453-1468）
- **反例路径**：
  - **7A（取消提前放锁）**：`execute_async` 在 `with transaction_lock(self.run_dir):` 内 `await` 底层异步调用。若外层用 `asyncio.wait_for(..., timeout=30)` 取消协程，而底层 `to_thread` 的 Fluent 操作仍在执行，`finally` 会立即释放进程内锁和 `.transaction.lock`，后续事务可并发写入同一 Run 目录。
  - **7B（无 `in-progress` 占位）**：回执仅在全部步骤结束后落盘。若在 `apply()` 或 `verify(verify_iters=50)` 过程中进程崩溃/强杀，磁盘上无对应回执；重启后用同一 `idempotency_key` 重试会再次执行 `apply()` 与迭代。
  - **7C（版本号跳变）**：`write_run_revision`（L1455）先于 `commit_receipt`（L1457）。两行之间硬崩溃会导致 `transaction_revision` 已加 1 但无回执：用旧 revision 重试报冲突，用新 revision 重试则重跑写操作。

### SC-08【高】`evaluate_recovery_step` 无锁竞态与 `events.jsonl` 重复 `seq`

- **位置**：
  - `packages/omp-fluent-mcp/src/omp_platform/recovery_state_machine.py`（L186-273, L312）
  - `packages/omp-fluent-mcp/src/omp_platform/solver_event_logger.py`（L21-69）
- **反例路径**：
  - **8A（突破 `max_attempts`）**：两个调用并发读取 `recovery_plan.json` 中的 `attempts_used=0`，均通过上限检查并执行 `apply_callback`，随后 `intent="replace-current"` 互相覆盖，最终 `attempts_used=1`（实际执行 2 次）且丢失 history。
  - **8B（重复调参）**：L257 `apply_callback` 已修改求解器，L263 写 `events.jsonl` 抛错，`attempts_used` 未递增；重试会再次执行同一个 `attempt_idx` 的调参（如再降一次 URF 或再减半一次 `dt`）。
  - **8C（重复 `seq` / 无 `fsync`）**：`SolverEventLogger` 不持 `run_transaction` 锁且仅在初始化时数行数作为 `_seq`；与 `GuardedFluentRun._log_event`（内存计数 `_seq`）或另一 `SolverEventLogger` 并发写入会产生重复 `seq`。

### SC-09【高】`set_workflow_phase` 无锁交错导致工具集与通知错乱

- **位置**：`packages/omp-fluent-mcp/src/pyfluent_mcp_compat/server.py`（L196-246）
- **反例路径**：
  1. 协程 A 调 `set_workflow_phase("frame")`，先 `server.enable(components={"tool"})`（短暂暴露全部写工具），在 `await server.list_tools()` 让出。
  2. 协程 B 调 `set_workflow_phase("solve")`，完成禁用、设置 `_workflow_phase="solve"` 并发出第 1 条 `ToolListChangedNotification`。
  3. 协程 A 恢复并执行 `disable(to_disable)`，禁用了 `solve` 所需工具并覆写 `_workflow_phase="frame"`，发出第 2 条通知；若交错在 `disable` 与赋值之间，状态字段与实际可见工具列表甚至完全相反。

### SC-10【中】客户端 30s 超时与离线长任务失配 + 重试自动作废签核

- **位置**：`server.py`（L90）、`adapter_viz.py`（L32, L435）、`adapter_dpf.py`（L22）、`adapter_plot.py`（L30）、`evidence_io.py`（L465-478）
- **说明**：客户端默认 30s 超时，而离线渲染 `_VIZ_TIMEOUT=1800s`、DPF `_DPF_TIMEOUT=900s`、绘图 `_PLOT_TIMEOUT=120s`，均不在 `SessionLifecycle` 保护内。客户端超时重试 `render_case_figure` 会并发启动新进程；目标目录非空时，`resolve_result_output_dir` 会自动新建 `v2/v3...` 并将 `signoff_status` 重置为 `"pending-signoff"`，静默作废已有签核状态。

### SC-11【中】`wait_for_standbys` 隐藏写副作用与超时翻倍

- **位置**：`_backend_resilience.py`（L356-365）、`tool_session.py`（L22-24）
- **说明**：`wait_for_standbys` 被归类为 `_RESILIENT_ARTIFACT_ACTIONS`（不走 `ApprovedTransaction`），但默认 `resync=True`；首次等待超时未同步时会自动执行 `resilient.checkpoint("auto-resync")` 并再等一次（总等待 `2 * timeout`）。客户端超时重试会反复写入 `auto-resync` checkpoint。

### SC-12【中】`_ReportTranscriptFence` 重叠去重边界导致重复报告行

- **位置**：`_transcript_fence.py`（L41-54）、`backend.py`（L424-436）
- **说明**：当异步 gRPC transcript chunk 与 `stdout` 间出现截断、插入 warning 或换行差异时，前后缀重叠匹配失败，L53-54 直接将整段 `captured` 拼接至 `stdout` 末尾，可能造成报告行重复出现。

### SC-13【中】`persist_result_error_evidence` 位置参数漏识别 `run_dir`

- **位置**：`error_receipt_typed.py`（L476, L493）、`error_receipt.py`（L583）
- **说明**：`receipt_guard` 仅把 `kwargs` 传给 `run_context(arguments)`；若工具调用以位置参数传入 `run_dir`，错误回执会静默降级为 ephemeral，不进入正式 `run_dir` 证据库。

### SC-14【中】其他旁路与恢复门槛问题

- **`simulation_report(export_*)`**：`server.py` L879 存在检查与 L960 写文件间无锁（TOCTOU），且绕过 `ApprovedTransaction`。
- **`refresh_human_views`**：`human_summary.py` L489-523 刷新 `README.md` 与 `INDEX.md` 无锁，并发时旧快照可能覆盖新快照。
- **`InitialState` 失败后锁定**：`transactions/initialization.py` L146-148 与 `approved_transaction.py` L1242-1244 中，若 `standard_initialize()` 已完成但随后 `check_files()` / `observe(True)` 失败且回滚未证实，会话会停在“已初始化”状态，且原 `idempotency_key` 永久锁定在 `replayed-failure`，需人工介入换 key / 重置会话。

---

## 4. 建议修复分批与待确认边界

### 建议分批

1. **P0（证据一致性与权限安全）**：
   - `SC-01`：`commit_receipt` 调整或 `_existing_receipt` 严格以已登记 `manifest.json` 为准（孤儿文件显式报错而非假成功重放）。
   - `SC-04` / `SC-05`：`permission_grant`（`create_grant`/`revoke_grant`）与 `approve_gate_tool` / `promote_round_tool` 统一纳入 `run_transaction` 锁。
2. **P0（重复计算与 worker 卡死）**：
   - `SC-02` / `SC-03`：区分 `WarmWorkerPool`“未发请求”与“已发请求失败/超时”，修复 `_spawn_worker` 超时清理与 `close()` 有界关闭；补 `remaining <= 0` 复查。
3. **P1（并发与状态机对齐）**：
   - `SC-06`：`_enable_resilient` 纳入 `SessionLifecycle` 保护；`disconnect()` 清理 `_case_path`/`_resilient_events`；`run_code` 的 `fluent_tui_error` 判定提前到 `finish(result)` 之前。
   - `SC-08`：`evaluate_recovery_step` 与 `SolverEventLogger` 接入 `run_transaction` 锁并统一 `seq` 来源（及 `fsync`）。
   - `SC-09`：`set_workflow_phase` 增加 `asyncio.Lock` 串行化切换与通知。
4. **P2（超时语义、占位回执与旁路收口）**：
   - `SC-07`：评估 `ApprovedTransaction` 的 `in-progress` 占位回执与取消时不提前放锁语义。
   - `SC-10`–`SC-14`：离线长任务重试防重/显式版本号保护、`wait_for_standbys` 默认 `resync` 策略、transcript 去重边界、`run_context` 参数绑定与 `refresh_human_views` 串行化。

### 动手前待确认边界

1. **`SC-02`**：Warm worker 请求**已发出**后，超时或返回 `ok=False` 时是否一律禁止回退 one-shot（直接透传错误/超时）？
2. **`SC-01`**：遇到 `raw/txn-<key>.json` 存在但未登记 `manifest.json` 时，是报 `integrity` 阻塞人工排查，还是允许校验后补登记？
3. **`SC-11`**：`resilient_control(wait_for_standbys)` 的 `resync` 默认值是否改为 `False`（避免隐藏写 checkpoint 与 `2 * timeout`）？
4. **`SC-10`**：离线渲染超时重试时，是否要求显式指定目标版本或幂等键，禁止静默自动升版本并重置 `signoff_status`？
5. **`SC-07`**：是否引入 `in-progress` 占位状态（以及如何定义崩溃后的人工解锁/恢复流程）？
