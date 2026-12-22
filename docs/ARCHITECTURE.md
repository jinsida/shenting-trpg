# 深庭 COC 引擎架构（一页纸）

> 本包只含 **COC 线**。伴侣线是独立实现，源码不在本包；`companion/` 只有
> 契约入口（见 `companion/INTERFACE.md`），本文不描述伴侣实现。

## 一、分层

```text
main.py            FastAPI 入口：/coc/ 静态面 + /api/*（SSE 聊天、实例、配置）
web/               COC 前端（KP 桌面，hash 路由，调用 /api/*）
web_landing/       选线落地页（本包只展示 COC 卡）
coc/               L2 · COC 实例层：规则、建卡、检定、骰子、26 个可插拔模块
engine/            L0/L1 · 引擎主干（不含 COC 知识）
engine/narrative/  L1 · 叙事层：事实清单（fact_sheet）
modules/           模块基类（BaseModule / ModuleContext / AIPrimitives）
prompts/ rules/    提示词 / COC 规则数据
scenarios/         沙盒模组配置
config.py          实例配置（路径、开关、TUNABLE）
```

依赖方向：`coc/ → engine/` 合法；`engine/` 不 import `coc/`。
COC 缺省知识集中在 `coc/`，引擎只按接口消费。

## 二、引擎主干

`engine/game_loop.py` 的 `Engine` 是回合编排器，持有六条主干：

| 主干 | 文件 | 职责 |
|---|---|---|
| LLM 适配 | `engine/llm_client.py` | OpenAI 兼容调用、流式、工具调用累积、Mock 剧本注入 |
| 状态存储 | `engine/state_store.py` | 唯一事实来源：实体、事件、标签、类型化数据、地基、审计 |
| 模块总线 | `engine/module_bus.py` | 模块注册/开关/钩子/约束仲裁/依赖/轨迹 |
| 工具网关 | `engine/tool_gateway.py` | 工具注册、schema 校验、执行、错误观察 |
| 上下文装配 | `engine/context_assembler.py` | 提示词分层（static / 动态 / 检索）与预算 |
| 会话管理 | `engine/session_manager.py` | 存档、读档、迁移、快照 |

工程入口 `coc/assembly.py`：

```python
build_default_assembly(llm, **overrides) -> EngineAssembly   # 13 字段满配
build_coc_engine(llm=None, ..., saves_dir=None, **overrides) -> Engine
```

`build_coc_engine` 一行装出 COC 整机：规则引擎、建卡、服务族、主干工具、
阶段钩子、骰子交棒、属性门禁、严格提交、NPC 池会话仓库。`overrides` 是值级
覆盖通道（测试/探针/自定义 fact_sheet 用）。

## 三、模块总线（COC 的 26 个可插拔模块）

`coc/module_registry.py` 按 `execution_order` 声明注册顺序（共 26 个，末位 1 个为
接触记录）。`main.py` 的 `lifespan` 逐类构造、按 `config.MODULE_DEFAULTS`
设初始开关，再注册进总线。

- 钩子：`on_register` / `on_new_session` / `on_round_start` / `on_player_input` /
  `on_tool_result` / `on_round_end` / `pre_persist` 等；
- 开关法：禁用只停行为，不删状态类型/工具定义（运行时可开回）；
- 模块之间不直接调用、不直接拼提示词，只走总线消息/约束/请求池；
- 每轮轻量 trace 记录模块活动，`round_end` 事件带状态摘要。

## 四、状态层与事实层

- **StateStore**：所有世界状态唯一写入口。实体有全局唯一 ID；行为事件追加式；
  标签双向查询；类型化数据支持 `register_type` 扩展；世界地基按 `global/scene`
  分层；每次写入进审计日志。
- **状态写入 owner**：写面清单、writer 来源与 owner 映射/迁移设计见
  [`OWNER-ISOLATION.md`](OWNER-ISOLATION.md)。**owner 硬隔离已实施，P3 起默认开启：**
  `STATE_OWNER_ENFORCE` 缺省 1；显式 `STATE_OWNER_ENFORCE=0` 可急停回退（`STATE_OWNER_AUDIT` 仍缺省 0）。
- **事实清单**：`engine/narrative/fact_sheet.py::build_fact_sheet(state)` 把
  PC 卡、在场实体、物品、时间/地点等投影成一段固定格式文本，供每轮提示词注入。
  它是只读投影，不写状态。
- **COC 判定层**：`coc/rules_engine.py` 持有 COC 规则与 `coc__check` /
  `coc__san_check` 工具；`coc/attr_gate.py`（属性变动前置检定）、
  `coc/dice_offer.py`（骰子交棒给玩家）、`coc/strict_commit.py`（定稿前对账）
  通过 `EngineAssembly` 注入，引擎只按 duck-type 调用。
- **轮级工具意图**：`engine/round_contract.py::ToolIntent` 区分
  proposed/deferred/applied/rejected/expired；`ToolGateway` 绑定 session/round，
  S5 统一重放或终结 deferred，不再把 entity_scan 当作唯一生命周期拥有者。
  生成期工具从直接写迁移到“提案态 → 提交态”的边界、临时 ID/读己写/证据锚点/
  幂等与分期见 [`TOOL-TWO-PHASE.md`](TOOL-TWO-PHASE.md)（**设计稿，未实现**）。

## 五、一轮的骨架

```text
POST /api/chat
  → InstanceRuntime.lock（实例级串行）
  → Engine.process_round(session_id, input)
      S0 轮次/已提交基线 → S1 生成草稿/工具意图 → S2/S3 回检与对账
      → S4 pre_persist 候选/事实写入 → S5 deferred 统一结算
      → S6 commit / forced commit / stash → S7 history/display/存快照
      → SSE: status / delta / tool / round_end / done
```

冲突轮在 S4/S5 之前暂存，骰点续轮结算草稿后复用同一 S4/S5 入口；空候选正文
不执行 deferred 重放。生成期工具仍存在直接写，这是当前尚未完成事务化迁移的
明确例外，不代表工具调用参数本身已成为叙事证据。

`/api/config` 下发 `lines.coc`；落地页据此隐藏缺的线。
COC-only 包没有 `web_companion/`，`/companion/` 静态路由不挂载（404）。

## 六、不变量（本包相关）

- `engine/` 不 import `coc/`（反向依赖是红线）；
- 状态变更只经 `StateStore` 公开方法；
- 模块间通信只经 `ModuleBus`；
- 事实清单是只读投影；
- COC-only 包不构造伴侣：`companion/` 仅 stub（接口契约，不含实现）。

**可靠性边界**：流程 / 状态层面的裁断有实测；语义判断仍由 LLM 给出（可能翻转），
不在本包的保证范围内。

## 七、RoundBlueprint / callback 审计合同

> 审计对象：`#949 RoundBlueprint / callback 方案稿`。以下六问裁决是后续蓝图层与
> callback 切片的开工前置；未落文不动代码。

1. **蓝图是程序对象**：`RoundBlueprint` 由引擎按 state 快照、场景与目标确定性装配。
   事实、目标、前置条件、风险、查询句柄、预算与 provenance 由程序负责；后台 AI
   只能做可选的字段级补注，带模型/轮次 provenance，且不得回写状态。补注缺失时蓝图
   必须降级可用。
2. **获取写面唯一**：PC `core.possessions` 的唯一写入口仍是
   `inventory.ensure_owned`。触发面允许三类既有入口汇入：`take_intent`（业务主触发）、
   `kp_reconcile`（程序对账）、`event_apply.acquire_item`（事件链）。
   `gen__acquire_item` 不作为 KP 常规回调；`gen__register_entity` 与
   `trunk__add_possession` 继续退出 KP 菜单，程序直调实现保留。
3. **只读 callback 唯一入口**：一个只读 `query_state`，参数枚举
   `holding / placement / entity / condition`；`resolve_reference` 作为参数模式，
   不另起工具。工具面只读入口上限 1；与蓝图同一读取路径，返回必须是蓝图字段子集；
   写型 ops 必须经 two-phase 只读通道拒绝。
4. **蓝图叠加不替换**：蓝图是 `ContextAssembler` 的第 6 层（blueprint），与现有五层
   并存；state/scene 层语义与来源不变。禁止平级第二装配路径。
5. **七项 CI 断言**：
   - a. `core.possessions` 唯一写入口仍是 `inventory.ensure_owned`；
   - b. KP 经蓝图/callback 的写型意图必被 two-phase 拒绝；
   - c. 菜单冻结：`gen__register_entity`、`trunk__add_possession`、
     `gen__acquire_item` 及四个已退役查询工具均不在 KP 菜单；
   - d. 蓝图生成前后 `state_hash` 零变化，事实字段可逐项复算；
   - e. 装配器层清单含 blueprint 且总数为 6，无第 7 条装配路径；
   - f. 50 轮探针与误记读数不回归，元词 0、场记串隔离 False；
   - g. AI 补注字段若启用，100% 带 provenance 且对 state 零写入。
6. **验收纪律**：垂直切片先行（单 target 蓝图 + 单 callback）；默认 50 轮只在切片
   断言全过后运行；**不以单次 50 轮无错误作为架构通过证据**。M1 佐证三件
   （kp_reconcile 调用记录、终态 possessions 快照、KP 菜单快照；rounds 关键切片）
   与 M2 本文落文为切片前置。

## 八、审计 A 条件落文（M-C）

> 本批审计接受 A 方案（read_context 五通道收编进 query_state）附三条件；
> 本节为条件落文。未满足前不扩蓝图层。

1. **九模式冻结**：`query_state` 的固定模式清单为：
   `holding / placement / entity / condition`（状态四模式）+
   `pc_profile / foundation / content / npc_location / history`（五通道）。
   新增模式须经审计，不得在代码中静默扩展。
2. **history 通道语义变化**：`gen__query_his` 缺省未注册的旧口径，现由
   `query_state` 的 `history` 通道取代；底层复用 `recall_contract` 的只读取数面。
   这是“历史查询由缺省不可用变为缺省可用”的能力变化，不是纯收编。
3. **观测前置**：默认 50 轮中 `query_state` 调用为 0，尚无非测试调用样本；
   首次真实 KP 调用后的轮次须在下一审计包提供读数。

## 当前状态

- 本批审计判定：切片验收通过有保留；架构面 a–e/g 通过，f 拆分。
- f1：元词“记忆”自然叙事命中被接受为例外；泄漏级硬门 0。
- f2（未通过）：切片 50 轮中 K-731/23:40 状态面零捕获，探针叙事否认内袋铜牌；
  已列为下一轮必须项 M-A，定位前不宣称 f 通过。
- CI 托管缺口仍挂起；本轮未实现 AI 补注；`query_state` 仅测试覆盖。
- 根因定位方向：`intent_router` 对“揣进”未判 attempt，`take_intent` 动词表不含
  “揣”；需按 M-A 专项确认，不在本文件下结论。

## 九、玩家输入与事实权威

- 玩家输入必须先做**意图提取**；意图只是**动作提案**，不是世界事实；
- 玩家只能获取 **KP 已描述 / 已登记**的事实；玩家输入不得直接登记新物品、不得直接成为世界事实；
- 新物品登记只来自 KP 叙事后的后台 `entity_scan`（或既有世界事实）；
- 目标未建立 → 拒绝获取，零状态写入；
- `inventory.ensure_owned` 仍是 PC `possessions` 唯一写面；LLM 只做意图理解，不写状态。

## 十、统一提取-路由落档

- 后台统一为 `Source → Extraction → EventProposal → Router → Validator → RoundChangeSet → Single Commit → Projection`；
- 差异归 Source（位置/权限/provenance）；不再按 location/time/HP 各建 LLM 流水线；
- `user_input`=proposal（只抽 PC-实体互动），`kp_output`=fact_proposal，`tool_result`=program_result（不进 LLM Extraction），投影/控制=read_only；
- 采用审计裁决方案 A：扩展现有 `engine/tool_proposal.py` 作为唯一轮级事务内核，不另建平行事务层；
- 下一代码节点只做 Phase 2 契约（读己写视图 M2、双 Source 合并键 M3、pending 生命周期 M4、原子/幂等/零写入/authority 探针）；
- Phase 2 未通过前不迁 time/HP；location/登记获取/静态清理按严格顺序后续推进；
- 五开关退役台账、M1-M6、Phase 0-8、证据缺口见 [UNIFIED-EXTRACT-ROUTE.md](UNIFIED-EXTRACT-ROUTE.md)。
