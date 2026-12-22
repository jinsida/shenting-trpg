# 深庭协议（PROTOCOL）

**版本**：v1.0-draft
**日期**：2026-12-11
**基线**：v0.3.1 源码包（当前发布包 194 文件；不含 `evals/out`；26 个 COC 模块）
**状态**：草案（2026-12-11 Phase 2 修订：D1=B；Phase 3 修订：强制墙）。本文件只**定义**协议，不改变运行时行为；签名以基线树实际代码为准（核对方法见 §7）。

> 本文件回答：模块 ⇄ AI、AI ⇄ 程序、模块 ⇄ 模块、程序 ⇄ 状态之间**允许怎么通信**。
> 本文件不含：COC 玩法规则、提示词正文、模块清单、前端契约、性能数据。
> 读者是开发者。协议是系统内部知识，**不注入给 AI**（盲 AI 原则：AI 只需要知道职责、可用工具、输出规范、看到的信息）。

---

## 0. 版本与适用范围

| 项 | 值 |
|---|---|
| 协议版本 | v1.0-draft |
| 适用运行时 | v0.3.1 包（`engine/` 主干 + `coc/` 实例层 + `modules/` 基类） |
| 稳定面 | 见 §5；本版冻结 |
| 实验面 | `request_ai_output`（D1=B：async helper，不承诺结果）、场景契约、owner 审计、严格提交内部字段 |
| 强制状态 | **Phase 3 已强制（AST 层）**：`tests/test_protocol_wall.py` 扫 `coc/*.py`，新绕墙即红；运行时断言仍属 Phase 4 |

**版本规则**

- 协议版本只随本文件升级；破坏性变更（改签名、改语义、改失败形态）→ 新原语名，或升 v2 并保留 v1 映射。
- 状态类型有独立版本：核心类型由 `config.CORE_STATE_TYPES` 冻结，扩展类型经
  `StateStore.register_type(name, version=...)` 注册；同名不同类型版本 → `StateStoreError`（禁止覆盖）。
- 工具参数是调用方自带的 JSON Schema，**无版本协商**；工具名是稳定标识，改名等于新工具。
- 本阶段（Phase 1）不改默认值、不改路由、不改模块数。

---

## 1. 层模型：神经层 ⇄ 符号层

```text
┌────────────────────────── 神经层（LLM）──────────────────────────┐
│ 叙事 / 语义判断 / 结构化提案                                      │
│ 概率性、可翻转；只能通过「文本」与「工具调用」影响世界             │
└───────────────▲───────────────────────────────┬──────────────────┘
                │ 五层上下文（只读输入）         │ 工具调用 / 输出文本
                │                               ▼
┌───────────────┴────────────────────────── 符号层（程序）──────────┐
│ StateStore（唯一事实来源）  RulesEngine（判定）                     │
│ ToolGateway（注册/校验/执行） ModuleBus（注册/开关/仲裁/路由）      │
│ ContextAssembler（static/state/scene/tool_result/control 五层）    │
└────────────────────────────────────────────────────────────────────┘
```

**层职责**

| 层 | 管什么 | 不该管什么 |
|---|---|---|
| 神经层 | 叙事、语义判断、提案（“应该是什么”） | 不直接写状态、不直接改数值、不绕过工具 |
| 符号层 | 客观是否、状态裁断、schema 校验、开关、排序、存档 | 不替 AI 做语义判断、不预判剧情、不兜底叙事 |

**输入面（符号层 → 神经层）**：`ContextAssembler` 的五层——`static`（规则/提示词）、`state`（当前事实）、`scene`（场景）、`tool_result`（工具结果）、`control`（隐藏指令，仲裁后按 priority 升序）。另加对话 history 与事实清单尾插；这些都属于“看到的信息”，不暴露模块实现细节。

**输出面（神经层 → 符号层）**：
1. 工具调用 → `ToolGateway.execute`（schema 校验 → handler → 结果回填）；
2. 叙事文本 → 轮末守卫/对账 → 三态提交（§4）；
3. 结构化输出 → `validate_ai_output` 校验后由调用方消费。

**硬边界**：神经层输出永远视为“候选”，不是事实；符号层写入永远经 `StateStore` 公开方法，不认“AI 说了就算”。

---

## 2. 四原语 + 一 async helper（模块 ⇄ AI 的唯一通道）

模块持有 `ModuleContext`（`ctx`）。`ctx.ai` 是 `AIPrimitives` 实例，模块与 AI 的通信**必须**经它。
`ctx.state` 是 `StateStore`（唯一状态读写通道）；`ctx.send` 是模块间消息（经 `ModuleBus.route`）。

**核心协议是四个稳定原语**；`request_ai_output` 按 D1=B 降级为 **async helper（实验面）**，保留方法但不承诺结果，不计入原语数。

### 2.1 总表

| # | 原语 / helper | 签名（v0.3.1 实测） | 输入 → 输出 | 失败语义 | 幂等性 | 版本/状态 |
|---|---|---|---|---|---|---|
| 1 | `inject_context` | `inject_context(self, layer: str, content: str, priority: int = 5) -> None` | `layer/content/priority` → `None` | 层名非法 → `ContextError`（模块钩子内会触发总线熔断）；空内容静默忽略 | **否**：每次调用追加一条，同内容不去重 | v1 / 稳定 |
| 2 | `inject_hidden_instruction` | `inject_hidden_instruction(self, content: str, priority: int = 2) -> None` | `content/priority` → `None` | 不校验、不抛出；空串也会入池（消费时被组装器丢弃） | **否**：每次入池一条；重试=重复指令 | v1 / 稳定 |
| 3 | `register_tool`（§2.5） | `register_tool(self, name: str, description: str, parameters: dict, handler) -> None` | 工具名/描述/JSON Schema/handler → `None` | 名称非法或重复 → `ToolValidationError`；handler 运行期异常被网关包成 `{"error": ...}` 回给 AI，不上抛 | **否**：同名重复注册失败，不覆盖 | v1 / 稳定 |
| 4 | `validate_ai_output`（§2.6） | `validate_ai_output(self, data, schema: dict) -> tuple[bool, str]` | `data/schema` → `(ok, message)` | schema 不符 → `(False, message)`；敏感词 H 级命中 → `(False, "命中硬违规敏感词: …")`；schema 本身非法可能抛 `SchemaError` | **是**：只读纯校验，无状态副作用 | v1 / 稳定 |
| H1 | `request_ai_output`（async helper，§2.4） | `async request_ai_output(self, prompt: str, schema: dict) -> Optional[dict]` | `prompt/schema` → 当前恒 `None` | 不抛出；**helper 不承诺结果**（生产旧行为只把 prompt 作控制层文本入池，无结构化结果、无消费者，见 §2.4） | **否**：每次追加一条请求 | v1 / **实验·helper（D1=B）** |

> 读法：**幂等=否** 表示“调用方重试会产生重复副作用”，不是“原语有 bug”；需要去重的场景由调用方自己保证（协议不代做）。
> **helper 签名**：上表与 §7 是生产签名（无 `call_llm`）；最小内核示例为演示额外接受可选 `call_llm`（见 §2.4），不改变生产签名。

### 2.2 `inject_context`

- **输入**：`layer ∈ {static, state, scene, tool_result, control}`（实现接受五层）；`priority` 数值小=更重要（裁剪时先保留）。
- **输出**：`None`。实际效果是把 `(content, priority, source=模块名, round_no=bus.round_no)` 追加进该层。
- **失败**：`layer` 不在五层 → `engine.errors.ContextError`；若发生在模块钩子内，`ModuleBus.run_hook` 会捕获并把模块标记为不可用（熔断），直到 `enable_module` 复位。空/纯空白内容被组装器 `inject` 静默丢弃，不报错。
- **幂等**：否。同一内容注入两次会出现两次；裁剪只按 priority 排序，不做内容去重。
- **版本**：v1 稳定；签名/层名集合变更属破坏性变更。
- **使用约定**：模块只应写 `state` / `scene` / `tool_result`；`static` / `control` 归引擎（控制层由约束仲裁写入）。此约定在生产运行时当前**无强制**（Phase 3 才加墙）；`examples/minimal_kernel/` 的示例断言提前演示该墙，不属于生产强制。

### 2.3 `inject_hidden_instruction`

- **输入**：`content`，`priority` 缺省 2；`kind="hidden"`，`source=模块名`。
- **输出**：`None`。写入 `ModuleBus` 约束池（按 session 隔离，见 `ModuleBus.add_constraint`）。
- **消费**：轮次装配时 `arbitrate_constraints` 取本 session 的条目，按 priority 升序注入 `control` 层；**入池即消费一次**（池中移除）。OOC 轮跳过仲裁，池不排空，IC 指令顺延到下一个 IC 轮。
- **失败**：当前不校验、不抛出；空串也会入池（到控制层注入时被组装器丢弃）。模块被禁用不会撤回已入池条目。
- **幂等**：否。重复调用 = 重复指令；重试前应先确认上一轮是否已消费。
- **版本**：v1 稳定。

### 2.4 `request_ai_output`（async helper，**D1=B**）

- **定位**：**不是原语**。D1 判定 **B**：降级为 async helper，核心协议改为“四原语 + 一 helper”。方法保留、签名不变；不承诺返回结果。
- **输入**：`prompt: str`，`schema: dict`（JSON Schema）。
- **输出**：`Optional[dict]`，但当前实现**恒返回 `None`**。
- **实际行为**（v0.3.1，未改代码）：
  1. `bus.add_constraint(source=模块, priority=3, kind="structured_request", content=prompt)` —— prompt 文本会在本轮或下一次 IC 轮的步 4 作为**普通控制层指令**注入（取决于入池时点；OOC 轮顺延）；
  2. `bus.pending_structured_requests.append({"module", "prompt", "schema"})` —— 请求入池；
  3. 返回 `None`。
- **无消费者**：全树 `request_ai_output(` 只有定义处 1 处调用点（0 个模块使用）；`game_loop.py:2335` 只在轮首把请求池清空；`schema` 从未被读取；没有把结果回填给调用方的通道。轮首清空发生在下一轮装配之前，因此“结果出现在下一轮工具结果层”的注释**与实现不符**。
- **失败语义**：不抛出；“失败”= 请求被记录但永不执行。调用方无法区分“已排队”与“已丢弃”；helper 身份下**不得依赖它返回结果**。
- **幂等**：否。每次调用追加一条请求 + 一条约束。
- **版本**：v1 **实验面 / async helper**。D1=B（见 §8 D1 行）：保留方法但降级为 helper，不计入原语数；B 落地不改代码；Phase 3 只加墙 + 改 docstring，生产旧行为（伪注入 + 请求池）**未清理**；是否停止见 D1 重开条件（出现总线模块的真实“下一轮结构化请求”消费者，且 schema、消费方、失败策略齐备）。
- **最小内核对齐**：`examples/minimal_kernel/protocol.py` 按 B 实现 `request_ai_output(prompt, schema, call_llm=None)`，不建请求池；生产签名仍以 §7 为准。

### 2.5 `register_tool`

- **输入**：`name`（若不以 `gen__` 开头会自动加前缀）、`description`、`parameters`（JSON Schema）、`handler(args: dict) -> Any`（可为 async）。
- **输出**：`None`。注册进 `ToolGateway`；`handler` 被包一层开关门禁：模块被禁用时返回 `{"error": "该工具当前不可用，请继续叙事。"}`（开关法）。
- **失败**：名称不形如 `xxx__yyy` 或重复注册 → `ToolValidationError`；参数 JSON 不合法 / schema 不符 → `execute` 返回 `{"error": ...}`，不抛给 AI；handler 异常同样包成 `{"error": ...}`（对话不中断）。
- **幂等**：否。重复注册是错误，不是覆盖；重试前需先 `unregister_tool`。
- **版本**：v1 稳定；工具名是稳定标识，参数 schema 由调用方维护。

### 2.6 `validate_ai_output`

- **输入**：任意 `data`；`schema` 为 JSON Schema。
- **输出**：`(True, "ok")`；或 `(False, message)`（schema 校验信息 / `"命中硬违规敏感词: X"`）。
- **失败**：校验不通过不抛出；`data` 为文本且 `config.SENSITIVE_WORD_SCAN_ENABLED` 开启时追加 H 级敏感词扫描（结构化 dict/list 不扫，避免字段名误伤）。schema 自身非法时 `jsonschema.SchemaError` 可能外抛，调用方需按“配置错误”处理。
- **幂等**：是。纯校验，不写状态；结果依赖传入数据、schema 与当前配置快照。
- **版本**：v1 稳定。

---

## 3. 禁止项

以下四条是“通信墙”的内容。**Phase 3 起由 `tests/test_protocol_wall.py` 做 AST 强制**（不是运行时断言；运行时断言属 Phase 4）：新文件 / 新函数 / 同一冻结函数里新增直调 → 测试红。例外必须同时登记在测试的 `FILE_ALLOW` / `LEGACY` 与本节 §3.5，**不静默放行**。

### 3.1 模块直写 state（禁止）

- 禁止：模块自己持有/改写状态字典、直接写文件、拼 JSON 落库、绕过 `StateStore` 改实体/标签/地基。
- 必须：经 `ctx.state` 的公开方法（`create_entity` / `update_entity` / `set_entity_field` / `add_tag` / `append_event` / `set_data` / `write_foundation` / `register_type` …）。
- 依据：`StateStore` 是唯一事实来源与唯一写入口（`engine/state_store.py`）；模块的 `writes` 声明只用于归属/审计，不是“可以私写”的许可。
- 已知例外：无。`engine/` 内部装配写入同样走 StateStore 公开方法。

### 3.2 模块直调 LLM（禁止）

- 禁止：模块 import `engine.llm_client`、自己发 HTTP、自己拼 prompt 调模型。
- 必须：经 `ctx.ai`（注入/约束/请求/校验）。
- 已知例外（**引擎侧程序服务，不是总线模块**）：
  - `coc/reviewer.py`：创卡期审卡，无会话、无 `ModuleContext`，用 `self.llm.stream_chat` 同步聚合（`reviewer.py:150`）；
  - `coc/fact_checker.py`：每轮生成前核查，必须同请求同步拿判定（`fact_checker.py:189-196`）；
  - `coc/fact_checker.py::RetconWeaver`、`coc/screenwriter.py`（`screenwriter.py:477`）、`coc/strict_commit.py` 的修补调用（`strict_commit.py:1059`）同族。
  - 这些文件头已注明“引擎侧程序服务”，不属于模块⇄AI 通信墙的守卫对象；但**不得**把该例外扩张给 `coc/` 里的总线模块。
  - 完整 19 条冻结基线见 §3.5；例外不是自动继承——新增直调须先登记 `LEGACY` 并更新本节，否则墙测试红。总线模块（`event_chain` / `memory_recheck` / `npc_pool_generator`）的既有直调已冻结，只减不增。

### 3.3 模块间直连（禁止）

- 禁止：模块 A import 模块 B 并直接调用其函数/方法；直接读写 B 的状态类型；直接拿 `bus` 内部字段做隐式协作。
- 必须：`ctx.send(to, msg_type, payload)` → `ModuleBus.route`；共享信息走约束池/原语或显式状态类型（声明 `reads`/`writes`）。
- 依据：`engine/module_bus.py` 头注“模块间不能直接调用、不能直接拼提示词，必须走总线消息协议”。

### 3.4 绕过 `ctx.ai`（禁止）

- 禁止：模块直接 `assembler.inject(...)`、直接 `bus.add_constraint(...)`、直接改 `pending_structured_requests`。
- 已知例外（**Phase 3 已定：显式白名单，见 §3.5**）：
  - `engine/`、`coc/assembly.py` 的内部注入是合法内部面；
  - `coc/character_setup.py` 有 4 处直接 `assembler.inject`（`character_setup.py:182/250/288/303`）：它是 Engine 持有的 COC 策略（`build_character_setup()`），不是总线模块，没有 `ctx.ai`。
    **Phase 3 评估结论：保留例外，不改。** 低风险改造不可行：`build_character_setup()` 无参构造，`game_loop` 只传 `state/assembler`，类内拿不到 `bus/gateway`；若自建 `AIPrimitives(bus=None, …)` 只是伪造 `ctx.ai` 让墙测试变绿，不是真走协议（违反“例外显式、不静默放行”）。退出条件见 §3.5。
- 其他“看起来像模块”的 `coc/*.py` 如果注册进 `ModuleBus`，一律按模块对待，不得走例外。

### 3.5 Phase 3 例外登记表（2026-12-11）

墙测试：`tests/test_protocol_wall.py`（AST，扫 `coc/*.py`；规则 W1–W5 见测试头注）。
**0 违规 = 命中处全部在白名单或冻结基线内；新绕墙 = 红。**

**A. 文件级白名单**（按 `(文件, 规则, 处数)` 冻结；同文件其它规则、或该规则多处长出仍红。`engine/` 不在扫描范围）

| 文件 | 放行规则 × 处数 | 为什么暂时例外 | 退出条件 |
|---|---|---|---|
| `coc/assembly.py` | `assembler.write` ×2 | 装配根：引擎装配入口，非总线模块 | 装配根迁入 `engine/` 或改为显式装配 API 后移除 |
| `coc/character_setup.py` | `assembler.inject` ×4 | Engine 持有的 COC 创卡策略，无 `ModuleContext`/`ctx.ai` | `build_character_setup()`/`game_loop.new_game` 能传入真实 `AIPrimitives`（bus+gateway，或现成 `ModuleContext`）且 `inject_context` 与 `assembler.inject` 逐字等价时，改走 `ctx.ai.inject_context` 并删本条 |
| `coc/reviewer.py` | `llm.stream_chat` ×1 | 引擎侧程序服务：创卡审卡无会话、同请求同步聚合 | 审卡迁到会话外服务；或 D1 重开（结构化请求的消费者/schema/失败策略齐备）后改 helper |
| `coc/fact_checker.py` | `llm.stream_chat` ×2 | 引擎侧程序服务：每轮生成前核查，必须同请求同步拿判定 | 同上；或改异步 helper + 轮末消费 |

**B. 冻结基线**（既有直调，只减不增；逐条 `(file, qualname, rule, 处数)` 以测试 `LEGACY` 为准）

类别 B1 · 引擎侧程序服务（16 处，均为 `llm.stream_chat`；同步聚合/判定，无 `ModuleContext` 或必须同请求拿结果）：
`adjudication::_stream_text._run`、`attr_gate::_call_llm_classifier`、`change_recheck::_stream_text._run`、`entity_brief::_call_llm`、`entity_claim::_call_llm`、`entity_coref::_call_llm`、`entity_intake::_stream_text._run`、`entity_scan::EntityMentionScanner._call`、`fact_compare::_stream_text._run`、`fact_writeback::_stream_text._run`、`guards::_check_discipline_hook`、`location_verifier::_call_llm`、`pending_variant::_stream_text._run`、`reference_resolver::_stream_text._run`、`screenwriter::Screenwriter._call_llm`、`strict_commit::_call_repair`。

退出条件（B1 通用）：把同步调用收进引擎侧程序服务层（不进模块墙），或按 D1 重开条件改为 async helper + 显式消费者；完成一条从 `LEGACY` 删一条。

类别 B2 · 模块内 helper 直调（3 处，均为 `llm.stream_chat`；属于墙的守卫对象，历史未收口）：
`event_chain::EventChainScanner._call`、`memory_recheck::MemoryRecheck._stream_text._run`、`npc_pool_generator::NpcPoolGenerator._call`。

退出条件（B2）：改走 `ctx.ai`（结构化请求/异步 helper）或降级为引擎侧程序服务并移出 `LEGACY`；只减不增。

**C. 变更流程**

- 新增例外：先改测试 `FILE_ALLOW`/`LEGACY` + 本节表 + `why/reads/tests/rollback` 申报，再落代码；否则墙测试红。
- 删除例外：代码改完后从 `LEGACY` 删除（实际处数低于登记只提示 `[STALE]`，不判红），并同步本节。
- 规则口径：W4“直接 StateStore 写”只指自建 `StateStore` 或写私有成员；经 `ctx.state` 公开方法写状态**不**算绕墙。
- 覆盖局限：AST 只查**直接调用/直接赋值**；别名转交、`getattr` 反射、跨文件回调不在覆盖内（运行时断言属 Phase 4）。

---

## 4. 三态提交：draft → validate → commit / rollback

### 4.1 规范流程

```text
AI 生成（候选正文/工具调用）
   │
   ├─ draft    候选正文进本轮缓冲；不推给客户端、不进 history/display；
   │           冲突需跨轮恢复时才暂存进 state（随存档，见 §4.2）
   │
   ├─ validate 程序对账 + 轮末守卫 + schema 校验
   │           产出 {commit: bool, conflicts[], unreconciled[]}
   │
   ├─ commit   commit=True → pre_persist 候选/事实写入 → deferred 结算
   │           → 一次性提交（一条全文 delta + round_end）
   │           history/存档对正文只写一次
   │
   └─ rollback commit=False → draft 暂存（可恢复）+ 弹骰/等玩家
               本轮不执行 pre_persist/deferred；骰后 settle 并补跑同一提交阶段
               放弃/换轮 → drop_draft / drop_stale；不提交正文
```

**三态定义**

| 态 | 含义 | 可见性 |
|---|---|---|
| `draft` | 候选正文/候选状态提案，尚未定稿 | 客户端不可见；不写 history/display；可随存档暂存 |
| `validate` | 对账：工具参数 vs 正文声称、属性门禁、格式/人称/越界复核、schema 校验 | 只读（不写世界状态） |
| `commit` | 定稿提交：正文一次性上屏 + 入 history + `pre_persist` 存档 | 对外可见，只写一次 |
| `rollback` | 作废 draft / 等骰后重结算；**不撤销已落库的工具参数** | draft 丢弃或保留至骰点结算 |

**`unreconciled` 只标记**：正文声称“受伤/掉 SAN/拿到物品”但本轮没有对应工具参数时，记入 `unreconciled`
（证据=命中的词/句），**不扣不加、不弹骰、不暂存、不阻断提交**。它是观测标记，不是第二套结算。

### 4.2 当前实现映射（v0.3.1）

| 协议态 | 实现 | 位置 |
|---|---|---|
| draft | `strict_commit.stash(...)` 写入状态类型 `strict_commit.draft`（含 `text/raw_text/tool_log/request_id`），生成期不推 delta | `coc/strict_commit.py`；`engine/game_loop.py` 步 7 |
| validate | `strict_commit.reconcile(...)` + 轮末守卫 5.5/5.6/5.65；返回 `commit/conflicts/unreconciled` | `strict_commit.py::reconcile`；`game_loop.py:3143-3164` |
| commit | `recon.commit=True` → 正文一次性提交 + `pre_persist` 存档；history 只写一次 | `game_loop.py` 步 7 |
| rollback | 冲突 → `stash` + `request_check` 弹骰；本轮不执行 S4/S5；玩家掷后 `settle()` 结算，复用 `_run_commit_stage` 补写候选/事实并结算 deferred，再提交 history | `strict_commit.py`；`game_loop.py::_strict_resume_round` |
| deferred | `ToolIntent` 绑定 session/round；S5 `replay_deferred` 只重放一次，失败 rejected、遗留 expired；空正文不重放 | `engine/round_contract.py`；`engine/tool_gateway.py` |
| `unreconciled` | `reconcile` 的 `unreconciled[]`，只进报告/notice，不参与提交判定 | `strict_commit.py`；`main.py::_strict_unreconciled_notice` |

**开关**：`config.COC_STRICT_COMMIT` 缺省 **1**（严格提交开启）；显式 env=0 回退旧流式（无 draft 暂存）。

### 4.3 边界与已知缺口（必须写明）

1. **三态提交管的是“正文上屏/入档”，不是状态事务。** 工具参数在工具循环中已即时写入 `StateStore`；`validate` 不撤销、`rollback` 也不回滚这些写入。所谓“回滚”只回滚**未提交的正文**，不回滚已落库的属性/物品。
2. `StateStore` 没有通用 `draft/commit/rollback` API；当前只有 COC 的 `strict_commit` 在“正文面”实现三态。Phase 2 最小内核在 `examples/minimal_kernel/` 用 `CommitEngine` 把“状态面 draft→validate→commit/rollback”显式建模（仅示例，不接生产）。
3. 对账轮失败/超时：引擎按“无工具”处理（trace 留痕），不猜数字、不阻断叙事。
4. 严格提交的 `records/draft/baseline` 字段属于**实验面**，不承诺跨版本稳定；读档兼容由 `session_manager` 迁移负责。

---

## 5. 兼容性：稳定面 / 实验面 / 内部面

| 面 | 内容 | 承诺 |
|---|---|---|
| **稳定（v1）** | 四原语签名与语义（`inject_context` / `inject_hidden_instruction` / `register_tool` / `validate_ai_output`）；`ctx.state` 公开写方法；`ToolGateway.execute` 的返回形态（dict / `{"error": …}`）；`ModuleBus` 的 `register/enable/disable/route/run_hook`；控制层按 priority 升序；`StateStore.register_type` 的版本冲突语义 | 不破坏；破坏 → 升协议大版本并给迁移 |
| **实验** | `request_ai_output`（D1=B：async helper，不承诺结果；生产旧“伪注入 + 请求池”行为 Phase 3 未清理，留待 D1 重开）；`BaseModule.on_scene` 的 `state/tools` 字段（只定义、未消费）；`scene` 层；owner 审计（`STATE_OWNER_AUDIT` 缺省 0，声明式表已退役）；`strict_commit` 的 `records/draft` 字段；`character_setup` 直调 assembler（显式例外，见 §3.5） | 可改；改动需在本文件与申报中说明 |
| **内部** | `ContextAssembler.inject` 直接调用（仅 `engine/`、`coc/assembly.py`）；`llm.stream_chat` 直接调用（仅 `engine/` 与引擎侧程序服务；完整例外见 §3.5）；`game_loop` 的轮内实现细节 | 不对外承诺；模块不得使用 |

**兼容性纪律**

- 不改模块数（26）、不改 `config.MODULE_DEFAULTS` 的语义、不改 COC 判定/默认值。
- 新增状态类型只经 `register_type`；不得改核心类型版本。
- 新增工具用新名字；不改已注册工具的参数语义。
- 旧档兼容：`StateStore.restore` 合并类型表；`strict_commit` 旧 draft 字段按缺省兼容。

---

## 6. 模块上下文与声明（速查）

```python
class ModuleContext:
    def __init__(self, state: StateStore, ai: AIPrimitives, bus: ModuleBus,
                 session_id: str, round_no: int, saves_dir: str | None = None)
    def send(self, to: str, msg_type: str, payload: dict) -> None   # 经 bus.route
```

`BaseModule` 必须声明 `name/reads/writes`；可选 `requires/execution_order/priority/default_enabled/scenes`。
钩子：`on_register/on_enable/on_disable/on_new_session/on_player_input/on_round_end/on_tool_result/on_message/on_scene`。
开关法：禁用只停行为（钩子跳过、`gen__` 工具回错误说明），不删状态类型/工具定义，可运行时开回。

---

## 7. 签名核对（v0.3.1 实测）

核对方法：在基线树上对 `modules/base_module.py` 的 `AIPrimitives` / `ModuleContext` 做
`inspect.signature`（2026-12-11），并与本文件逐字对照。结果：

```text
AIPrimitives.__init__            (self, bus: "ModuleBus", gateway: "ToolGateway", assembler: "ContextAssembler", module_name: str)
inject_context                   (self, layer: str, content: str, priority: int = 5) -> None
inject_hidden_instruction        (self, content: str, priority: int = 2) -> None
request_ai_output                (self, prompt: str, schema: dict) -> Optional[dict]   [async helper；D1=B]
register_tool                    (self, name: str, description: str, parameters: dict, handler) -> None
validate_ai_output               (self, data, schema: dict) -> tuple[bool, str]
ModuleContext.send               (self, to: str, msg_type: str, payload: dict) -> None
```

- `request_ai_output` 的 `Optional[dict]` 是**注解**，当前实现恒返回 `None`；D1=B，它是 async helper，不是原语。
- 最小内核 `examples/minimal_kernel/` 与四原语名称/语义一致；其 helper 额外接受可选 `call_llm` 用于演示（见 §2.4），不改变生产签名。
- 本文件不复制 `base_module.py` 的实现；若签名漂移，以代码为准并回改本文件（CI 允许时加签名断言，属 Phase 3/4）。

---

## 8. 未决清单

| 编号 | 未决 | 现状 | 归属 |
|---|---|---|---|
| D1 | `request_ai_output` 升格为原语（A）还是降级 helper（B） | **已定：B**——降级为 async helper，核心改“四原语 + 一 helper”；方法保留、签名不变；生产旧行为待 Phase 3 清理 | Phase 1 已决；Phase 2 已按 B 落最小内核 |
| D2 | 通信墙强制方式（AST/lint/运行时断言）与白名单 | **已定（Phase 3）**：`tests/test_protocol_wall.py` AST 强制（5 规则）；运行时断言仍属 Phase 4；白名单/冻结基线见 §3.5 | Phase 3 已决；Phase 4 补运行时断言 |
| D3 | `character_setup` 直调 assembler：改 `ctx.ai` 还是列例外 | **已定（Phase 3）**：列显式例外（无 `ModuleContext`，低风险改造不可行；伪造 `AIPrimitives` 不做）；退出条件见 §3.5 | Phase 3 已决 |
| D4 | `on_scene` 的 `state/tools` 字段是否接线 | 只定义、未消费 | 待定 |
| D5 | owner 审计是否恢复声明式表 | 表已退役；不复活；P2/P3 已改用统一 owner 判定，`STATE_OWNER_ENFORCE` 缺省 1（显式 0 可急停） | 已定 |

---

## 9. 变更记录

| 版本 | 日期 | 变更 |
|---|---|---|
| v1.0-draft | 2026-12-11 | 初稿：层模型、初版原语表（当时 5 条）、禁止项、三态提交、兼容性；`request_ai_output` 标 D1 待定 |
| v1.0-draft（Phase 2 修订） | 2026-12-11 | D1=B：原语表改为“四原语 + 一 async helper”；§2.1/§2.4/§4.3/§5/§7/§8 同步；最小内核 `examples/minimal_kernel/` 按 B 实现 |
| v1.0-draft（Phase 3 修订） | 2026-12-11 | 强制墙：`tests/test_protocol_wall.py` AST 检查（W1–W5）；§3.5 例外表/退出条件；§0/§3/§5/§8 同步；`request_ai_output` docstring 标 async helper（不改行为）；`character_setup` 保留显式例外（不改代码） |
