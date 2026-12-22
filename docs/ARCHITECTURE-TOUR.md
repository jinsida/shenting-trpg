# 5 分钟看懂深庭的架构

> 这不是“又一个 AI KP”的介绍；这是一套 **LLM 叙事系统的通信协议 + 参考实现**。
> 先跑最小内核，再看 COC 参考实现。

## 1. 一张图

```mermaid
flowchart LR
    U[玩家 / KP UI] --> API[FastAPI]
    API --> E[Engine.process_round]
    E --> B[ModuleBus]
    B --> M[COC 模块]
    M --> AI[ctx.ai 四原语]
    AI --> L[LLM 神经层]
    L --> M
    E --> S[StateStore 唯一写入口]
    E --> C[strict_commit / guards]
    C --> S
    C --> M
```

- **神经层**：LLM 负责理解、叙事、判断、提案；
- **符号层**：Engine / ModuleBus / StateStore / strict_commit 负责流程、状态、校验、裁断；
- **通信墙**：模块与 AI 只经 `ctx.ai` 四原语；例外显式登记（见 `PROTOCOL.md §3.5`）。

## 2. 四原语

| 原语 | 作用 |
|---|---|
| `inject_context` | 把上下文注入五层之一（static/state/scene/tool_result/control） |
| `inject_hidden_instruction` | 注入不可见控制指令 |
| `register_tool` | 注册受控工具（开关法门禁） |
| `validate_ai_output` | 校验 AI 输出是否满足 schema |

`request_ai_output` 是 **async helper**，不是核心原语（D1=B）；它不承诺同步返回。

## 3. 三态提交

```
draft → validate → commit / rollback
```

- 非法写：拒绝，状态不变；
- 文本声称与状态不一致：只标 `unreconciled` + 可见告警，**不代改叙事**；
- 状态唯一写入口：StateStore / 类型化工具。

## 4. 5 分钟体验

```bash
# 1) 最小内核：四原语 + 总线 + StateStore + 提交
python examples/minimal_kernel/demo.py
python examples/minimal_kernel/test_minimal.py

# 2) 不变量：墙 / 单写 / 拒绝 / 回滚
python tests/test_protocol_invariants.py

# 3) COC 参考实现（默认兼容基线）
python main.py
# http://127.0.0.1:8000/coc/

# 4) 架构完整态（opt-in，不是默认）
start_reference.bat
```

## 5. 默认 vs reference

- **默认**：兼容基线，八个目标开关全关；
- **reference**：`start_reference.bat` 开 WB/COMMIT/ADJ/SCENE/LOC；
- 不启用：`COC_STAGE_PIPELINE`（占位）、`STATE_OWNER_*`（表已退役）。

详见 `REFERENCE_PROFILE.md`。

## 6. 边界（必须知道）

- 保证：流程/状态可靠性；不保证语义正确；
- 语义判断仍由 LLM，可能翻转；
- 墙有 19 处历史冻结基线 + 1 个 `character_setup` 例外，测试只保证“新代码不绕墙”；
- 30 轮 Mock 只证明接线稳定，不证明 LOC/ADJ 的真实触发率。

## 7. 文档

- `PROTOCOL.md`：四原语、禁止项、三态提交、例外；
- `REFERENCE_PROFILE.md`：默认 vs reference、逐层开关；
- `ARCHITECTURE.md`：引擎分层；
- `KNOWN-ISSUES` 内容已并入 README“可靠性边界/已知限制”。
