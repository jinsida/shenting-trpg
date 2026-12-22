# 生成期工具两阶段设计（提案态 → 提交态）

> 状态：**设计稿 · P1 / P1.5 / 生产工具迁移（bond_event / advance_time / note_time_context / note_location / major_event / undercurrent）已实现**。P1 最小纵向切片已落地：新增
> `engine/tool_proposal.py`，`engine/tool_gateway.py` / `engine/game_loop.py` /
> `config.py` 已接线，`TOOL_TWO_PHASE_ENABLED` 缺省 **0**；P1 仅测试探针工具走通
> 临时实体/读己写/带证据写入/提交回滚/重放幂等，**未迁移任何生产工具、未迁移
> S4/S5、未改提示词/schema**。P1.5 已补 `set_data` / `append_event` 两类写口契约
> （仍只测试探针、未迁移生产工具）。**生产工具迁移**：仅
> `gen__bond_event`（`social_rapport`）、`gen__advance_time`（`time_flow`）、
> `gen__note_time_context`（`time_flow`，核心注册）与 `gen__note_location`
> （`time_flow`，核心注册）声明提案模式，其余生产工具仍为 `direct`；默认开关仍 0。
> **system_record 证据层**：`EvidenceAnchor` 支持
> `kind`（`narrative_quote` / `system_record`）与 `record_id` / `record_tool`，
> `ProposalBuilder.add_system_record()`；已迁移工具在 builder 存在时追加
> 程序侧系统证据，真实时序（工具早于正文、草稿为空）下提交不再
> `evidence_missing`；默认开关仍 0。
> **暗流工具迁移**：`coc/undercurrent.py` 的
> `gen__reveal_undercurrent` 声明提案模式；有 builder 时压力/线索板读取与
> pressure/event 写入只走 builder，并追加 system_record；无 builder 旧路径保留；
> `on_round_end` 不改；默认开关仍 0。
> **第一面墙迁移**：`coc/npc_behavior.py` 的
> `gen__update_npc_state` 声明提案模式；有 builder 时 npc 实体 / `get_tags` /
> `npc_bg` store 读取与 `set_data` / `write_foundation` / `append_event` 只走
> builder，并追加 system_record；无 builder 旧路径保留；`on_player_input` 不改；
> 默认开关仍 0。
> **线索工具迁移**：`coc/clue_chain.py` 的
> `gen__register_clue` 声明提案模式；有 builder 时 clue board/实体引用读取与
> `set_data` / `append_event` 只走 builder，并追加 system_record；无 builder
> 旧路径保留；`on_round_end` / `on_player_input` 不改；默认开关仍 0。
> **印记工具迁移**：`coc/player_imprint.py` 的
> `gen__log_imprint` 声明提案模式；有 builder 时 entity/tags 读取、imprint
> log/counter 读写与高重要性 foundation 只走 builder，并追加 system_record；
> 无 builder 旧路径保留；`on_round_end` 不改；默认开关仍 0。
> **slice 切片工具迁移**：`coc/world_foundation_slice.py` 的
> `gen__set_slice_mode` 声明提案模式；有 builder 时 slice.current / event 写入
> 只经 builder，并追加 system_record；无 builder 旧路径保留；
> `gen__query_foundation` / `on_player_input` / `on_round_end` 不改；默认开关仍 0。
> **NPC 离场工具迁移**：`coc/structured_extraction.py` 的
> `gen__npc_depart` 声明提案模式；有 builder 时 NPC 读取、`npc_location` 读写与
> `append_event` 只经 builder，并追加 system_record；无 builder 旧路径保留；
> 同模块其他工具不改（`register_entity` 见后续实体登记迁移）；默认开关仍 0。
> **实体登记工具迁移**：`coc/structured_extraction.py` 的
> `gen__register_entity` 声明提案模式；有 builder 时 legal/pending/confirmed
> 三路径的 entity / tag / entity_entry / placement / npc_location / event 写
> 只经 builder，并追加 system_record；无 builder 旧路径保留；
> `gen__acquire_item` / `gen__use_ammo` 与其他工具不改；默认开关仍 0。
> **弹药工具迁移**：`coc/structured_extraction.py` 的 `gen__use_ammo`
> 声明提案模式；有 builder 时 PC/item 读取、item `core.count` 更新与
> `append_event` 只经 builder，并追加 system_record；无 builder 旧路径保留；
> `gen__acquire_item` / 其他工具不改；默认开关仍 0。
> **COC 检定工具迁移**：`coc/rules_engine.py` 的 `coc__check` /
> `coc__san_check` 声明提案模式；有 builder 时 `append_event` 与 SAN
> `update_entity` 只经 builder，并追加 system_record；无 builder 旧路径保留；
> 骰点/成功等级/提示/失败信息纪律/返回语义不改；其他规则工具/HP/物品不改；
> 默认开关仍 0。
> **HP 工具迁移**：`coc/trunk_tools.py` 的 `trunk__change_hp` 声明提案模式；
> 有 builder 时 PC/HP 读取经 builder 读己写、change_hp 事件（enqueue=True）、HP变动事件
> 与 system_record 只经 builder，提交时 event_apply 经 rules.set_hp 落 HP 并同事务落
> claim/outbox；无 builder 旧路径保留；`on_round_end` 不改；默认开关仍 0。
> **S4/S5 钩子提案通道**：新增 `ToolGateway.begin_hook_proposal` /
> `finish_hook_proposal`；`game_loop` 仅在执行 `on_round_end` 时绑定钩子 builder，
> 钩子后有 ops 才追加 `system_record` 并登记进同一作用域；`coc/undercurrent.py` 的
> `on_round_end` 有 builder 时压力更新只经 builder，无 builder 旧路径保留；随机风味 /
> 隐藏指令 / trace 保留；`pre_persist` / `on_player_input` / 其他钩子不改；默认开关仍 0。
> **线索钩子迁移**：`coc/clue_chain.py` 的
> `on_round_end` 有 builder 时 clue board 读取（`builder.get_data("clue", "board", {})`）
> 与 `clue_board` foundation 写入（`builder.write_foundation("clue_board", ...)`）只经
> builder，证据由 `game_loop` 在钩子收口时统一追加 `system_record`；无 builder 旧路径保留
> （直接读 clue board、直接 `ctx.state.write_foundation("clue_board", ...)`）；trace 条件 /
> 明细保留；`on_player_input` / 工具 handler 不改；默认开关仍 0。
> **检定触发钩子迁移**：`coc/check_trigger.py` 的
> `on_round_end` 有 builder 时 check_meta 读取（`builder.get_data("check_meta", "rounds_since_check", 0)`）、
> set_data（rounds_since_check / candidates_last_round）与 append_event（主动检定要求识别 /
> 检定候选提示）只经 builder，证据由 `game_loop` 在钩子收口时统一追加 `system_record`；无 builder
> 旧路径保留（直接读 check_meta、直接 `ctx.state.set_data(..., source=self.name)` / `append_event`）；
> 实例镜像 `_rounds_since_check` / 隐藏指令注入 / 频率兜底 / trace 保留；`on_player_input` /
> `on_register` 不改；默认开关仍 0。
> **野性反转钩子迁移**：`coc/wild_reversal.py` 的
> `on_round_end` 有 builder 时 `wildcard.current` 读取（`builder.get_data("wildcard", "current", {})`）
> 与写入（`builder.set_data("wildcard", "current", cur)`）只经 builder，证据由 `game_loop` 在钩子收口时
> 统一追加 `system_record`；无 builder 旧路径保留（直接读 `ctx.state`、直接
> `ctx.state.set_data(..., source=self.name)`）；旧假 AI 无 `current_proposal_builder`
> 访问口时同样走旧路径；停滞规则 / 进度工具判定保留；
> `on_player_input` / `on_register` 不改；默认开关仍 0。
> **世界更新钩子迁移**：`coc/world_update.py` 的
> `on_round_end` 有 builder 时 imprint log / `world_update_cursor` 读取（`builder.get_data`）
> 与两条 foundation 写入（`builder.write_foundation`，`world_update:<round>` +
> `world_update_cursor`）只经 builder，证据由 `game_loop` 在钩子收口时统一追加
> `system_record`；无 builder 旧路径保留（直接读 `ctx.state`、直接
> `ctx.state.write_foundation(..., source=self.name)`）；interval / 按地点聚合 /
> 末三条去重 / 300 字截断 / trace 保留；不改其他钩子 / 不新增 op；默认开关仍 0。
> **世界自洽性钩子迁移**：`coc/consistency_check.py` 的
> `on_round_end` 有 builder 时 `consistency_last_day` / `consistency_report` / `consistency_open`
> 的读取与写入只经 builder，证据由 `game_loop` 在钩子收口时统一追加 `system_record`；无 builder
> 旧路径保留（直接读 `ctx.state`、直接 `ctx.state.write_foundation(..., source=self.name)`）；
> 检测面 / 提示灯 / 同轮报告 / 去重语义保留；`pre_persist`（无据条目前移判定）/ `_emit_extra` /
> `consistency_check_hook` 不改；不新增 op / 工具 / schema；默认开关仍 0。
> **时间流钩子迁移**：`coc/time_flow.py` 的
> `on_round_end` 有 builder 时 `clock.brief_streak` 读取（`builder.get_data("clock", "brief_streak", 0)`）、
> 强制推进 `_advance(..., builder=builder)`、隐藏指令前 `clock.now` 读取（`builder.get_data("clock", "now")`）
> 与 `set_data`（`brief_streak`）/ `append_event`（`时段推进`）只经 builder，证据由 `game_loop` 在钩子收口时
> 统一追加 `system_record`；无 builder 旧路径保留（直接读 `ctx.state`、直接
> `ctx.state.set_data(..., source=self.name)` / `append_event`）；AI 报告 / 连续短行动上限 / 隐藏指令 /
> trace 保留；`on_player_input` 不改；默认开关仍 0。
> **结构化提取钩子迁移**：`coc/structured_extraction.py` 的
> `on_round_end` 有 builder 时 `_count_references`、`_try_upgrade`、extraction temp/contents/conflicts/
> npc_mentions、npc_location、foundation、event 写入只经 builder（`hook__structured_extraction__on_round_end`），
> 证据由 `game_loop` 在钩子收口时统一追加 `system_record`；无 builder 旧路径保留（开关 0 / 无作用域 /
> 旧假 AI 无访问口）；intent gate / TTL / 升级 / 冲突 / 提示 / 名称审计保留；`on_player_input` 不改；
> 默认开关仍 0。
> **位移守卫钩子迁移**：`coc/placement_guard.py` 的
> `on_round_end` 有 builder 时 `_judge(ctx, builder)`：报告 rounds/last（`builder.get_data` /
> `builder.set_data`）与 repair 开启时的 `restore_placement`（新增单一 builder op，提交调
> `entity_model.restore_placement`）只经 builder；无 builder / 开关 0 旧路径保留；
> `check_pre_persist` / pre_persist 主判不改；证据由 `game_loop` 在钩子收口时统一追加
> `system_record`；默认开关仍 0。
> **位移守卫 pre_persist 主判定迁移**：`coc/placement_guard.py` 的
> `placement_guard_hook` 在提案作用域内按需创建 hook builder（`begin_hook_proposal(module="placement_guard",
> hook="pre_persist")`），绑定执行 `check_pre_persist(ctx, builder=...)`，有 ops 才追加 `system_record`
> 并 `finish_hook_proposal` 收口；`_judge` 的 report rounds/last 与 repair 开启时的 `restore_placement`
> 只经 builder；无作用域 / 开关 0 / 无 gateway 访问口走旧直接路径；不改其他 pre_persist 钩子；
> 不新增 op；默认开关仍 0。
> **EntityClaim pre_persist 报告环迁移**：
> `coc/entity_claim.py` 的 `entity_claim_hook` 在提案作用域内按需创建 hook builder
> （`begin_hook_proposal(module="entity_claim", hook="pre_persist")`），绑定执行
> `run_claim(..., builder=...)`，有 ops 才追加 `system_record` 并 `finish_hook_proposal`
> 收口；`_save_report` 的 report rounds/last 读写只经 builder；无 builder / 开关 0 旧路径
> 保留；不改其他 pre_persist 钩子；不新增 op；默认开关仍 0。
> **Entity/Coref pre_persist 报告环迁移**：
> `coc/entity_coref.py` 的 `entity_coref_hook` 在提案作用域内按需创建 hook builder
> （`begin_hook_proposal(module="entity_coref", hook="pre_persist")`），绑定执行
> `run_coref(..., builder=...)`，有 ops 才追加 `system_record` 并 `finish_hook_proposal`
> 收口；`_save_report` 的 report rounds/last 读写只经 builder；无 builder / 开关 0 旧路径
> 保留；不改其他 pre_persist 钩子；不新增 op；默认开关仍 0。
> 除 `undercurrent.on_round_end` / `clue_chain.on_round_end` / `check_trigger.on_round_end` /
> `wild_reversal.on_round_end` / `world_update.on_round_end` / `consistency_check.on_round_end` /
> `time_flow.on_round_end` / `tag_settling.on_round_end` / `player_imprint.on_round_end` /
> `structured_extraction.on_round_end` / `placement_guard.on_round_end` 外，
> 其余 `on_round_end` 等非工具路径未纳入两阶段；`placement_guard.pre_persist` 主判定已单独接入钩子提案通道
> （见下节，不改其他 `pre_persist` 钩子）。P2+ 与本文其余“将 / 拟 / 目标”仍为后续阶段。
> 相关设计：[`NARRATIVE-COORDINATES.md`](NARRATIVE-COORDINATES.md)（叙事坐标系，实验性最小内核，未接生产）。

## P1 实现状态

| 项 | P1 状态 |
|---|---|
| 协议对象/契约 | 已实现 `engine/tool_proposal.py`：`ToolProposal` / `ProposalScope` / `EvidenceAnchor` / `CommitReceipt` / `RoundCommitReport` / 幂等键 / 读己写视图 / `commit_round` 提交口 / `rollback_scope` |
| 开关 | `TOOL_TWO_PHASE_ENABLED` 缺省 0；关态不建作用域、不提案分派、不调提交口，旧路径逐字不变 |
| Gateway | 按 `write_mode`（缺省 `direct`，另支持 `proposal`）分派；仅开关开 + 作用域 open + 声明 `proposal` 的工具进入提案模式；轮末/换轮回滚清理 |
| game_loop | 轮初建作用域；最终文本冻结后 S6 调用 `commit_proposals`；stash/异常/取消/存档失败回滚清理，存档成功后确认退场 |
| 探针工具 | **仅测试注册**（`tests/test_tool_two_phase.py`）：建临时实体 → 读己写 → 带证据写入 → 提交/回滚/幂等 |
| 测试 | 新增 `tests/test_tool_two_phase.py`（P1 验收矩阵 T01–T17/T19 覆盖）；全量 133/133（132 旧 + 1 新） |
| P1 边界 | 回执/幂等仅内存/单进程；不持久化骰点续轮提案；不迁移生产工具；不迁移 S4/S5；不新增状态类型；不改提示词/schema |

## P1.5 实现状态

| 项 | P1.5 状态 |
|---|---|
| 写口补齐 | `ProposalBuilder.set_data(type,key,value)` / `append_event(actor,target,action,detail)`：只记 ops，不碰已提交 `StateStore` |
| 提交应用 | `_apply_ops` 支持两种 op，按 ops 顺序调用 `StateStore.set_data` / `StateStore.append_event` 公开写口；`tmp:` 引用（值/目标等）提交时解析为真实 ID |
| 读己写 | 作用域 `get_data` = 已提交基线 + 未拒绝提案的 `set_data`（后写覆盖）；同一工具调用内自己的 pending `set_data` 也可见；`append_event` 提案期不进入已提交事件日志 |
| 证据/回滚/幂等 | 沿用统一提交口：无证据/陈旧拒绝、提交前快照与失败恢复、回执含 writes/evidence/temp_to_real；同键同内容复用回执、同键异内容 `idempotency_conflict` |
| 开关 | `TOOL_TWO_PHASE_ENABLED` 缺省 0；关态既有路径不变 |
| 测试 | 新增 `tests/test_tool_proposal_ops.py`（O01–O10）；全量 134/134（133 旧 + 1 新） |
| P1.5 边界 | 仅补契约；不迁移生产工具；不补 add_tag/clear_data/outbox/hp_change；不跑 50；不打包；无 logs/saves/pyc |

## 首支生产工具迁移

| 项 | 状态 |
|---|---|
| 模块 API | `AIPrimitives.register_tool` 增加可选 `write_mode="direct"`（缺省，旧调用兼容）；非 direct 时向网关登记写入模式 |
| 提案访问口 | `AIPrimitives.current_proposal_builder()` 返回当前工具调用的 `ProposalBuilder` 或 `None`（开关 0 / 未声明工具为 `None`） |
| 工具声明 | 仅 `coc/social_rapport.py` 的 `gen__bond_event` 以 `write_mode="proposal"` 注册；其他生产工具仍 `direct` |
| handler 路径 | 有 builder：状态读写只走 builder（`get_entity` / `get_data` / `set_data` / `append_event`）；同一调用内 `set_data` 后可经 builder 读回；同轮后续调用读到前序提案。无 builder：旧直接路径逐字保留 |
| 证据 | 工具参数 schema 不改（盲 AI）；提案时以当前草稿全文作为证据引文（`builder.add_evidence`），提交时按最终文本逐字重解析；终稿改写使引文失效 → 既有 `evidence_stale` 拒写 |
| 开关 | `TOOL_TWO_PHASE_ENABLED` 缺省 0；关态不建作用域，`gen__bond_event` 直接写 rapport/event，行为与改前一致 |
| 测试 | 新增 `tests/test_bond_event_two_phase.py`（开关 0 / 提案不落盘 / 提交落 rapport+event / 回滚 / 读己写 / 幂等 / owner）；全量 135/135 |
| 边界 | 只迁移这一支；不做 20 轮 / 强制冲突 / 开关对比；不跑 50；不打包；目标树仅申报文件、无 logs/saves/pyc |

## 第二支生产工具迁移

| 项 | 状态 |
|---|---|
| 工具声明 | 仅 `coc/time_flow.py` 的 `gen__advance_time` 以 `write_mode="proposal"` 注册；`on_round_end` 等非工具路径不改 |
| handler 路径 | 有 builder：handler 的读（clock now/travel_remaining）与写（`set_data` / `append_event`）及 `_advance` 都只走 builder（`get_data` / `set_data` / `append_event`）；无 builder：旧直接路径逐字保留 |
| 写口映射 | `set_data("clock", ...)`（now / travel_remaining / brief_streak）与 `append_event("时间流", "时钟", "时段推进", ...)` 进提案 ops；S6 提交后经 StateStore 公开写口落盘 |
| 证据 | 工具 schema 不改（盲 AI）；提案时以当前草稿全文作为证据引文（`builder.add_evidence`），提交时按最终文本逐字重解析；终稿改写使引文失效 → 既有 `evidence_stale` 拒写 |
| 开关 | `TOOL_TWO_PHASE_ENABLED` 缺省 0；关态不建作用域，`gen__advance_time` 直接推进 clock 并追加 event，行为与改前一致 |
| 测试 | 新增 `tests/test_advance_time_two_phase.py`（40/40：开关 0 / 提案不落盘 / S6 提交 clock+event / 回滚 / 读己写 / 幂等 / owner）；全量 136：135 通过 / 1 未通过（`test_bond_event_two_phase.py` 的 B08 旧断言“仅 social_rapport.py 声明 proposal”因本支新增 proposal 而过期；该文件不在本次申报范围，未改） |
| 边界 | 只迁移这一支；`on_round_end` 仍直接写（不宣称整个 time_flow 模块两阶段化）；不迁移其他工具；不跑 50；不打包；目标树仅申报文件、无 logs/saves/pyc |
| 未决 | 首支迁移测试 `tests/test_bond_event_two_phase.py` 的 B08 静态断言需在申报后更新为 `social_rapport + time_flow`，才能恢复全量 136/136 |

## system_record 证据层

| 项 | 状态 |
|---|---|
| 协议对象 | `EvidenceAnchor` 增加 `kind`（缺省 `narrative_quote`，另支持 `system_record`）、`record_id`、`record_tool`；`public()` 带出三字段；非法 `kind` 明确报错 |
| 构造 | `ProposalBuilder.add_system_record(record_id="", record_tool="")`：缺省取本次工具调用的 `intent_id` / `tool`；`build()` 追加 `kind="system_record"` 锚点（不绑定文本修订/位置） |
| 校验 | `_resolve_evidence` 对 `system_record` 校验可定位且与提案匹配：`record_id` / `record_tool` 缺失 → `evidence_record_missing`；`record_tool` ≠ 提案 tool 或 `record_id` ≠ 提案 `intent_id` → `evidence_record_mismatch`。`narrative_quote` 逐字语义不回归（缺失 `evidence_missing` / 陈旧 `evidence_stale` / 重解析 `active`） |
| 工具接入 | `coc/time_flow.py`、`coc/social_rapport.py` 在 builder 存在时调用 `add_system_record()`；`draft_text` 非空时仍追加叙事引文（原证据顺序保留）；无 builder 旧路径逐字保留 |
| 开关/边界 | `TOOL_TWO_PHASE_ENABLED` 缺省 0；不改工具 schema；不迁移其他工具；不改默认；`system_record` 仅程序侧证据，不用于叙事事实 |
| 测试 | 新增 `tests/test_system_record_evidence.py`（S01–S06 + 静态断言共 32 条：系统证据提交、缺失/错配拒绝、narrative_quote 回归、两工具真实时序、无 builder 旧路径）；全量 137/137 |
| 回滚点 | 上一版本 |

## 时间切片迁移

| 项 | 状态 |
|---|---|
| 工具声明 | `engine/game_loop.py::_setup_core_tools` 在 `gen__note_time_context` 注册后调用 `gateway.set_tool_write_mode("gen__note_time_context", "proposal")`；注册位置、工具 schema、`source="trunk"`、owner（`set_tool_owner → time_flow`）均不改；未迁移 `gen__note_location` / 其他工具 |
| handler 路径 | 有 builder：只经 `builder.get_data("clock", "now", None)` / `builder.set_data("clock", "now", now)` 读写 clock.now（提案期不碰已提交 StateStore）；无 builder（开关 0 / 无作用域 / 未声明）：`self.state.get_data` / `set_data(..., source="trunk")` 旧路径逐字保留 |
| 证据 | 工具 schema 不改（盲 AI）；写入时若 `builder.draft_text` 非空则追加叙事引文（`builder.add_evidence`），并始终追加程序侧 `builder.add_system_record()`；真实时序（草稿为空）仅 system_record 也能提交，不再 `evidence_missing` |
| 开关 | `TOOL_TWO_PHASE_ENABLED` 缺省 0；关态不建作用域，`gen__note_time_context` 直接写 clock.now，返回形状/错误原文不变 |
| 测试 | 新增 `tests/test_note_time_context_two_phase.py`（46/46：开关 0 / 无 builder 旧路径 / 提案不落盘 / 提交 year+season / 回滚 / 读己写 / system_record / owner / 静态断言）；全量 138/138 |
| 边界 | 只迁移这一支；`gen__note_location` 与 `time_flow.on_round_end` 等非工具路径仍直接写；不做阶段审计；不跑 50；不打包；目标树仅申报文件、无 logs/saves/pyc |
| 回滚点 | 上一版本 |
| 未决 | 时间切片其余写入面（note_location / on_round_end）未迁移，不宣称整个时间切片两阶段化 |

## 位置切片迁移

| 项 | 状态 |
|---|---|
| 工具声明 | `engine/game_loop.py::_setup_core_tools` 在 `gen__note_location` 注册后调用 `gateway.set_tool_write_mode("gen__note_location", "proposal")`；注册位置、工具 schema、`source="trunk"`、owner（`set_tool_owner → time_flow`）均不改；不改 `LOCATION_AUTHORITY_ENABLED` / `LOCATION_SCENE_GRAPH_ENABLED` 装配分支 |
| handler 路径 | 有 builder：clock.now 读取（`builder.get_data`）、place 实体/别名读取（`builder.list_entities(only_world=False)` 与 `builder.get_data("entity_entry", ...)`）以及 clock.now.place 写入（`builder.set_data("clock", "now", now)`）只走 builder；无 builder（开关 0 / 无作用域 / 未声明）：`self.state` 读、`self.state.set_data(..., source="trunk")` 旧路径逐字保留 |
| 证据 | 工具 schema 不改（盲 AI）；写入时若 `builder.draft_text` 非空则追加叙事引文（`builder.add_evidence`），并始终追加程序侧 `builder.add_system_record()`；真实时序（草稿为空）仅 system_record 也能提交，不再 `evidence_missing` |
| 保留语义 | `place_not_registered` / `place_ambiguous` / 空 place / 时钟不可用 / 截断帽 `fact_sheet.place_max_chars` 原文不变；authority A=1 或 B=1 的 handler 首行 no-op 保留在 builder 之前（不写、不产提案） |
| 开关 | `TOOL_TWO_PHASE_ENABLED` 缺省 0；关态不建作用域，`gen__note_location` 直接写 clock.now，返回形状/错误原文不变 |
| 测试 | 新增 `tests/test_note_location_two_phase.py`（63/63：开关 0 / 无 builder 旧路径 / 提案不落盘 / 提交 place / 回滚 / 读己写 / system_record / 拒绝/歧义/no-op / owner / 静态断言）；既有 `test_note_location_authority` 19/19、`variants` 37/37、`variants_extra` 46/46 |
| 边界 | 只迁移这一支；不迁移 `location_authority` / `pre_persist`；不做单独阶段审计；不跑 50；不打包；目标树仅申报文件、无 logs/saves/pyc |
| 回滚点 | 上一版本 |
| 未决 | 既有 `tests/test_note_time_context_two_phase.py` 的 N08 旧静态断言（“仅 1 处 `set_tool_write_mode` / `note_location` 未迁移”）因本支迁移而过期；该文件不在本次申报范围，未改；待后续约定同步后恢复全量 139/139 |

## 重大变故工具迁移

| 项 | 状态 |
|---|---|
| 工具声明 | `coc/major_event.py` 的 `gen__stage_major_event` 以 `write_mode="proposal"` 注册；工具名/描述/schema/返回形状不改；`on_player_input` / `_burst` 等非工具路径不改 |
| handler 路径 | 有 builder：`major_event.current` 读（`builder.get_data("major_event", "current", None)`）、写（`builder.set_data("major_event", "current", cur)`）、`builder.append_event("重大变故", "世界", "进入预兆", ...)` 只走 builder（不碰已提交 StateStore）；轮次取 `builder.scope.round_no`。无 builder（开关 0 / 无作用域）：旧直接路径逐字保留（`ctx.state.get_data` / `set_data(..., source=self.name)` / `append_event` / `get_round`） |
| 拒绝语义 | 进行中 / 冷却拒绝原文两路一致；拒绝不产提案、不写；名称 ≤16 字截断保留 |
| 证据 | 工具 schema 不改（盲 AI）；`builder.draft_text` 非空时追加叙事引文，始终追加程序侧 `builder.add_system_record()`；真实时序（草稿为空）仅 system_record 也能提交，不再 `evidence_missing`；终稿改写使叙事锚点 stale 时 system_record 仍有效 |
| 开关 | `TOOL_TWO_PHASE_ENABLED` 缺省 0；关态/无作用域走旧直接路径 |
| 测试 | 新增 `tests/test_major_event_two_phase.py`（49/49：开关 0 / 无 builder 旧路径 / 提案不落盘 / 提交 major_event+event / 回滚 / 读己写 / system_record / owner / 拒绝语义 / schema 与静态断言） |
| 全量 | 140 个测试文件：**136/140 通过**；4 个未通过均为既有静态断言“仅 social_rapport/time_flow 声明 proposal”过期（`test_bond_event_two_phase` B08、`test_advance_time_two_phase` A08、`test_note_time_context_two_phase` N08、`test_note_location_two_phase` L09）；这 4 个测试文件不在本次申报范围，未改 |
| 边界 | 只迁移这一支；`on_player_input` / `_burst` 仍直接写；不做阶段审计；不跑 50；不打包；目标树仅申报文件、无 logs/saves/pyc |
| 回滚点 | 上一版本 |
| 未决 | 上述 4 个测试文件的静态断言需后续“测试断言同步”任务更新为 `major_event + social_rapport + time_flow`，才能恢复全量 140/140 |

## 暗流工具迁移

| 项 | 状态 |
|---|---|
| 工具声明 | `coc/undercurrent.py` 的 `gen__reveal_undercurrent` 以 `write_mode="proposal"` 注册；工具名/描述/schema/返回形状不改；`on_round_end` 不改 |
| handler 路径 | 有 builder：压力读（`builder.get_data("undercurrent", "pressure", 0)`）、线索板读（`_gather_material(ctx, builder)` → `builder.get_data("clue", "board", {})`）、写 pressure（`builder.set_data("undercurrent", "pressure", new_pressure)`）、`builder.append_event("暗流涌动", "玩家", "主动关注揭示", ...)` 只走 builder（不碰已提交 StateStore）；无 builder（开关 0 / 无作用域）：旧直接路径逐字保留 |
| 拒绝语义 | 压力不足且未命中小型风味概率 → 拒绝原文/返回形状两路一致；拒绝不产提案、不写。随机风味判据保留 |
| 证据 | 工具 schema 不改（盲 AI）；`builder.draft_text` 非空时追加叙事引文，始终追加程序侧 `builder.add_system_record()`；真实时序（草稿为空）仅 system_record 也能提交，不再 `evidence_missing` |
| 开关 | `TOOL_TWO_PHASE_ENABLED` 缺省 0；关态/无作用域走旧直接路径 |
| 测试 | 新增 `tests/test_undercurrent_two_phase.py`（47/47：开关 0/1、无 builder 旧路径、提案不落盘、提交 pressure+event、回滚、读己写（压力+线索板）、system_record、owner、压力不足拒绝、schema 与静态断言） |
| 边界 | 只迁移这一支；`on_round_end` 仍直接写（不宣称整个 undercurrent 模块两阶段化）；不迁移其他工具；不做阶段审计；不跑 50；不打包；目标树仅申报文件、无 logs/saves/pyc |
| 回滚点 | 上一版本 |
| 未决 | 全量 141 文件：**136/141 通过**；5 个未通过均为既有静态断言过期（`test_bond_event_two_phase` B08、`test_advance_time_two_phase` A08、`test_note_time_context_two_phase` N08、`test_note_location_two_phase` L09 引用 `tests/_proposal_tools.py`，及 `test_major_event_two_phase` M08 硬编码清单），它们仍只列 `major_event / social_rapport / time_flow`；这些测试文件未在本任务申报范围，未改；待后续“测试断言同步”任务更新并恢复全量 141/141 |

## 第一面墙迁移


| 项 | 状态 |
|---|---|
| 工具声明 | `coc/npc_behavior.py` 的 `gen__update_npc_state` 以 `write_mode="proposal"` 注册；工具名/描述/schema/返回形状不改；`on_player_input` 不改 |
| handler 路径 | 有 builder：npc 实体（`builder.get_entity`）、标签（`builder.get_tags`）、`npc_bg` store 读取（`builder.get_data`）、`builder.set_data("npc_bg", "store", store)`、`builder.write_foundation("npc_bg:<id>", ...)`、`builder.append_event("NPC后台", ...)` 只走 builder；轮次取 `builder.scope.round_no`；无 builder（开关 0 / 无作用域）：旧直接路径逐字保留 |
| 保留语义 | 未登记 NPC 拒绝原文/返回形状两路一致（拒绝不产提案、不写）；高粒度判定仍走 `get_tags`（「关键人物」/「线索」或互动次数 ≥ 阈值）；低粒度提示与返回字段不变 |
| 证据 | 工具 schema 不改（盲 AI）；`builder.draft_text` 非空时追加叙事引文，始终追加程序侧 `builder.add_system_record()`；真实时序（草稿为空）仅 system_record 也能提交，不再 `evidence_missing` |
| 开关 | `TOOL_TWO_PHASE_ENABLED` 缺省 0；关态/无作用域走旧直接路径 |
| 测试 | 新增 `tests/test_npc_behavior_two_phase.py`（53/53：开关 0/1、无 builder 旧路径、提案不落盘、提交 npc_bg store + world_foundation + event、回滚、读己写、get_tags、system_record、owner 审计、拒绝语义、schema 与静态断言）；`tests/_proposal_tools.py` 清单加入 `coc/npc_behavior.py`；全量 144/144（逐文件 `python -X utf8 -B`，每文件后清运行期 logs/saves 与 pyc/__pycache__） |
| 边界 | 只迁移这一支；不迁移 clue/imprint/slice；不新增通用层；`on_player_input` 仍直接写（不宣称整个 npc_behavior 模块两阶段化）；不跑 50；不打包；目标树仅申报文件、无 logs/saves/pyc |
| 回滚点 | 上一版本 |

## 线索工具迁移


| 项 | 状态 |
|---|---|
| 工具声明 | `coc/clue_chain.py` 的 `gen__register_clue` 以 `write_mode="proposal"` 注册；工具名/描述/schema/返回形状不改；`on_round_end` / `on_player_input` 不改 |
| handler 路径 | 有 builder：线索板读（`builder.get_data("clue", "board", {})`）、实体引用读（`builder.get_entity(linked)`）、线索板写（`builder.set_data("clue", "board", board)`）、事件写（`builder.append_event("线索链", "线索板", "线索登记", ...)`）只走 builder（不碰已提交 StateStore）；轮次取 `builder.scope.round_no`；无 builder（开关 0 / 无作用域）：旧直接路径逐字保留 |
| 保留语义 | 本轮上限（`max_clues_per_round`）拒绝原文/返回形状两路一致；前置线索缺失（`known_clues` 一并返回）、实体引用缺失拒绝原文两路一致；反线索分层（缺省 `mislead` / `undercurrent` 保留 / 非反线索清空层）与 note 文案不变；拒绝不产提案、不写 |
| 证据 | 工具 schema 不改（盲 AI）；`builder.draft_text` 非空时追加叙事引文，始终追加程序侧 `builder.add_system_record()`；真实时序（草稿为空）仅 system_record 也能提交，不再 `evidence_missing` |
| 开关 | `TOOL_TWO_PHASE_ENABLED` 缺省 0；关态/无作用域走旧直接路径 |
| 测试 | 新增 `tests/test_clue_chain_two_phase.py`（54/54：开关 0/1、无 builder 旧路径、提案不落盘、提交 board + event、回滚、读己写（board + pending 实体引用）、system_record、owner、上限/前置/实体引用拒绝、反线索语义、schema 与静态断言）；`tests/_proposal_tools.py` 清单加入 `coc/clue_chain.py`；全量 145/145（逐文件 `python -X utf8 -B`，每文件后清运行期 logs/saves 与 pyc/__pycache__） |
| 边界 | 只迁移这一支；不迁移 imprint/slice；不新增通用层；`on_round_end` / `on_player_input` 仍直接写（不宣称整个 clue_chain 模块两阶段化）；不跑 50；不打包；目标树仅申报文件、无 logs/saves/pyc |
| 回滚点 | 上一版本 |

## 印记工具迁移


| 项 | 状态 |
|---|---|
| 工具声明 | `coc/player_imprint.py` 的 `gen__log_imprint` 以 `write_mode="proposal"` 注册；工具名/描述/schema/返回形状不改；`on_round_end` 不改 |
| handler 路径 | 有 builder：entity 名称查找 + `get_tags`（`_judge_importance`）、imprint counter/log 读写（`_next_id` / `_append`）、高重要性 `write_foundation` 只走 builder（不碰已提交 StateStore）；轮次取 `builder.scope.round_no`；无 builder（开关 0 / 无作用域）：旧直接路径逐字保留 |
| 保留语义 | importance 四条规则（world_verbs=高 / 关键人物·危险源·线索 tag=中高 / 有意接触已注册对象=中 / 其余=低）、action≤30 / target≤20 / place≤20 截断、`max_log` 上限、空 action 拒绝与返回字段/note 文案两路一致；拒绝不产提案、不写 |
| 证据 | 工具 schema 不改（盲 AI）；`builder.draft_text` 非空时追加叙事引文，始终追加程序侧 `builder.add_system_record()`；真实时序（草稿为空）仅 system_record 也能提交，不再 `evidence_missing` |
| 开关 | `TOOL_TWO_PHASE_ENABLED` 缺省 0；关态/无作用域走旧直接路径 |
| 测试 | 新增 `tests/test_player_imprint_two_phase.py`（57/57：开关 0/1、无 builder 旧路径、提案不落盘、提交 log+counter+高重要性 foundation（低重要性不写 foundation）、回滚（含 foundation 回退）、读己写、get_tags、system_record、owner、importance/截断/上限/返回语义、schema 与静态断言）；`tests/_proposal_tools.py` 清单加入 `coc/player_imprint.py`；全量 146/146（逐文件 `python -X utf8 -B`，每文件后清运行期 logs/saves 与 pyc/__pycache__） |
| 边界 | 只迁移这一支；不迁移 slice/其他工具；不新增通用层；`on_round_end` 仍直接写（不宣称整个 player_imprint 模块两阶段化）；不跑 50；不打包；目标树仅申报文件、无 logs/saves/pyc |
| 回滚点 | 上一版本 |

## slice 切片工具迁移


| 项 | 状态 |
|---|---|
| 工具声明 | `coc/world_foundation_slice.py` 的 `gen__set_slice_mode` 以 `write_mode="proposal"` 注册；工具名/描述/schema/返回形状不改；`gen__query_foundation` / `on_player_input` 不改（模块本无 `on_round_end`） |
| handler 路径 | 有 builder：slice.current 写入（`builder.set_data("slice", "current", cur)`）与事件写入（`builder.append_event("地基切片", "AI", "模式切换", ...)`）只走 builder（不碰已提交 StateStore）；轮次取 `builder.scope.round_no`；无 builder（开关 0 / 无作用域）：旧直接路径逐字保留（`ctx.state.get_round` / `set_data(..., source=self.name)` / `append_event`） |
| 保留语义 | 返回 `{"mode", "scope", "note"}` 两路一致；scope 缺省 `全局`、截断 20 字；`完全独立` 的 note 追加写入规则说明；`_MODE_NOTES` 文案不变 |
| 证据 | 工具 schema 不改（盲 AI）；`builder.draft_text` 非空时追加叙事引文，始终追加程序侧 `builder.add_system_record()`；真实时序（草稿为空）仅 system_record 也能提交，不再 `evidence_missing` |
| 开关 | `TOOL_TWO_PHASE_ENABLED` 缺省 0；关态/无作用域走旧直接路径 |
| 测试 | 新增 `tests/test_world_foundation_slice_two_phase.py`（S01–S09：开关 0/1、无 builder 旧路径、提案不落盘、提交 slice.current + event、回滚、读己写、system_record、owner、query 只读不变、schema 与静态断言）；`tests/_proposal_tools.py` 清单加入 `coc/world_foundation_slice.py` |
| 边界 | 只迁移这一支；不迁移 query/其他工具；不新增通用层；目标树仅申报文件、无 logs/saves/pyc；不跑 50；不打包 |
| 回滚点 | 上一版本 |

## extraction 内容工具迁移


| 项 | 状态 |
|---|---|
| 工具声明 | `coc/structured_extraction.py` 的 `gen__register_content` 以 `write_mode="proposal"` 注册；工具名/描述/schema/返回形状不改；同模块 `gen__register_entity` / `gen__acquire_item` / `gen__use_ammo` / `gen__note_temp` / `gen__query_content` / `gen__npc_depart` / `gen__query_npc_location` 等其余工具不改；`on_round_end` / `on_player_input` / `_try_upgrade` / `_mark_pending` 不改 |
| handler 路径 | 有 builder：实体引用读（`builder.get_entity`）、extraction contents 读（`builder.get_data("extraction", "contents", {})`）、contents 写（`builder.set_data("extraction", "contents", contents)`）、事件写（`builder.append_event("内容提取", ...)`）只走 builder（不碰已提交 StateStore）；轮次取 `builder.scope.round_no`；无 builder（开关 0 / 无作用域）：旧直接路径逐字保留（`ctx.state.get_entity` / `get_data` / `set_data(..., source=self.name)` / `append_event` / `get_round`） |
| 保留语义 | 本轮上限（`max_contents_per_round`）、实体引用缺失（含空 `entity_id` 原文）、空 `content_data` 拒绝原文/返回形状两路一致；`content_type` 合法枚举保留、非白名单兜底 `other`（schema enum 仍先拦截）；`content_data` 字符串/对象 `json.dumps` 120 字截断、事件 detail 40 字截断、`cont_{len+1}` 编号与字段不变；拒绝不产提案、不写 |
| 证据 | 工具 schema 不改（盲 AI）；`builder.draft_text` 非空时追加叙事引文，始终追加程序侧 `builder.add_system_record()`；真实时序（草稿为空）仅 system_record 也能提交，不再 `evidence_missing` |
| 开关 | `TOOL_TWO_PHASE_ENABLED` 缺省 0；关态/无作用域走旧直接路径 |
| 测试 | 新增 `tests/test_register_content_two_phase.py`（63/63：开关 0/1、无 builder 旧路径、提案不落盘、提交 contents + event、回滚、读己写（contents + pending 实体引用）、system_record、owner、拒绝/上限/截断/内容类型语义、schema 与静态断言）；`tests/_proposal_tools.py` 清单加入 `coc/structured_extraction.py`；全量 148/148（逐文件 `python -X utf8 -B`，每文件后清运行期 logs/saves 与 pyc/__pycache__） |
| 边界 | 只迁移这一支；不迁移 `gen__register_entity` 或同模块其他工具；不新增 builder op / 通用层；不扩大强制策略；`on_round_end` 等非工具路径仍直接写（不宣称整个 structured_extraction 模块两阶段化）；不跑 50；不打包；目标树仅申报文件、无 logs/saves/pyc |
| 回滚点 | 上一版本 |
| 未决 | `gen__register_entity` 需 add_tag/placement/identity 等未支持能力，未迁移；模块其他写入面（note_temp / acquire_item / use_ammo / npc_depart / on_round_end 等）仍直接写 |

## extraction 临时记忆工具迁移


| 项 | 状态 |
|---|---|
| 工具声明 | `coc/structured_extraction.py` 的 `gen__note_temp` 以 `write_mode="proposal"` 注册；工具名/描述/schema/返回形状不改；同模块 `gen__register_entity` / `gen__acquire_item` / `gen__use_ammo` / `gen__query_content` 等其余工具不改；`on_round_end` / `on_player_input` / `_try_upgrade` 不改 |
| handler 路径 | 有 builder：extraction temp 读（`builder.get_data("extraction", "temp", [])`）、temp_counter 读（`builder.get_data("extraction", "temp_counter", 0)`）、temp_counter 写（`builder.set_data("extraction", "temp_counter", n)`）、temp 写（`builder.set_data("extraction", "temp", temp)`）只走 builder（不碰已提交 StateStore）；轮次取 `builder.scope.round_no`；无 builder（开关 0 / 无作用域）：旧直接路径逐字保留（`ctx.state.get_data` / `set_data(..., source=self.name)` / `get_round`） |
| 保留语义 | 空内容拒绝原文/返回形状两路一致（共享前置守卫，拒绝不产提案、不写）；text 先 strip 再 60 字截断；计数 `temp_counter + 1` 与 `note_{n}` 编号顺延；kind 缺省 `观察` / 传值保留；`refs=0`、round 字段、返回 `note_id` 与 note 文案不变 |
| 证据 | 工具 schema 不改（盲 AI）；`builder.draft_text` 非空时追加叙事引文，始终追加程序侧 `builder.add_system_record()`；真实时序（草稿为空）仅 system_record 也能提交，不再 `evidence_missing` |
| 开关 | `TOOL_TWO_PHASE_ENABLED` 缺省 0；关态/无作用域走旧直接路径 |
| 测试 | 新增 `tests/test_note_temp_two_phase.py`（55/55：开关 0/1、无 builder 旧路径、提案不落盘、提交 temp_counter + temp、回滚、读己写（含基线计数/轮次）、system_record、owner、空内容拒绝/截断/计数、schema 与静态断言） |
| 全量 | 149 个测试文件：**148 通过 / 1 未通过**；`tests/test_register_content_two_phase.py` 的 R09 两条既有静态断言过期（`write_mode="proposal"` 计数 1→2、`current_proposal_builder()` 计数 1→2），该文件不在本次申报范围，未改；待后续测试断言同步恢复 149/149 |
| 边界 | 只迁移这一支；不迁移 `gen__register_entity` / `gen__acquire_item` / `gen__use_ammo` 或同模块其他工具；不新增 builder op / 通用层；不扩大强制策略；`on_round_end` 等非工具路径仍直接写（不宣称整个 structured_extraction 模块两阶段化）；不跑 50；不打包；目标树仅申报文件、无 logs/saves/pyc |
| 回滚点 | 上一版本 |
| 未决 | 上述 `test_register_content_two_phase.py` R09 静态断言需在后续同步任务更新为 2 处 proposal 声明 / 2 处 `current_proposal_builder()`，才能恢复全量 149/149；`gen__register_entity` 仍需 add_tag/placement/identity 等未支持能力，其他写面未迁移 |

## extraction NPC 离场工具迁移


| 项 | 状态 |
|---|---|
| 工具声明 | `coc/structured_extraction.py` 的 `gen__npc_depart` 以 `write_mode="proposal"` 注册；工具名/描述/schema/返回形状不改；同模块 `gen__register_entity` / `gen__acquire_item` / `gen__use_ammo` / `gen__query_content` / `gen__query_npc_location` 等其余工具不改；`on_round_end` / `on_player_input` / `_try_upgrade` / `_mark_pending` 不改 |
| handler 路径 | 有 builder：NPC 读取（`_resolve_npc(args, builder)` → `builder.get_entity` / `builder.find_entity_by_name`）、`npc_location` 读写（`_loc_write(..., builder=builder)` → `builder.get_data("npc_location", "locations", {})` / `builder.set_data("npc_location", "locations", locs)`，轮次取 `builder.scope.round_no`）、`builder.append_event("NPC 位置", ...)` 只走 builder（不碰已提交 StateStore）；无 builder（开关 0 / 无作用域）：旧直接路径逐字保留（`ctx.state.get_entity` / `get_data` / `set_data(..., source=self.name)` / `append_event` / `get_round`）；共享 `_loc_write` 默认无 builder 时行为不变 |
| 保留语义 | 未命中/非 NPC/场外 NPC 拒绝原文 `{"allowed": False, "error": "npc_id/name 未命中已登记的世界级 NPC。"}`、本轮上限 `max_depart_per_round` 拒绝原文 `{"allowed": False, "error": "本轮离场标记已达上限。"}` 两路一致；拒绝不产提案、不写；`to` 缺省/非枚举回退 `nearby`（schema enum 先拦非法值）、`reason` ≤60、`place` ≤40 截断、`last_known_place` 空值保留旧地点、返回 `{"allowed", "npc_id", "name", "status", "note"}` 与 note 文案不变 |
| 证据 | 工具 schema 不改（盲 AI）；`builder.draft_text` 非空时追加叙事引文，始终追加程序侧 `builder.add_system_record()`；真实时序（草稿为空）仅 system_record 也能提交，不再 `evidence_missing` |
| 开关 | `TOOL_TWO_PHASE_ENABLED` 缺省 0；关态/无作用域走旧直接路径 |
| 测试 | 新增 `tests/test_npc_depart_two_phase.py`（59/59：开关 0/1、无 builder 旧路径、提案不落盘、提交 npc_location + event、回滚、读己写（npc_location 保留旧地点 / 前序提案 NPC / 轮次）、system_record、owner、拒绝/上限/截断、schema 与静态断言） |
| 全量 | 150 个测试文件：**148/150 通过**；2 个未通过均为既有静态断言过期：`tests/test_register_content_two_phase.py` R09、`tests/test_note_temp_two_phase.py` N09 仍断言全文件 `write_mode="proposal"` / `current_proposal_builder()` 计数为 2（本支迁移后为 3）；这两个测试文件不在本次申报范围，未改；待后续“测试断言同步”任务更新后恢复 150/150 |
| 边界 | 只迁移这一支；不迁移 `gen__register_entity` 或同模块其他工具；不新增 builder op / 通用层；不扩大强制策略；`on_round_end` 等非工具路径仍直接写（不宣称整个 structured_extraction 模块两阶段化）；不跑 50；不打包；目标树仅申报文件、无 logs/saves/pyc |
| 回滚点 | 上一版本 |
| 未决 | 上述 2 个测试文件的静态断言需在后续同步任务更新为 3 处 proposal 声明 / 3 处 `current_proposal_builder()`；`gen__register_entity` 仍需 add_tag/placement/identity 等未支持能力，同模块其他写入面未迁移 |

## foundation 能力


| 项 | 状态 |
|---|---|
| 写口补齐 | `ProposalBuilder.write_foundation(key,value,layer="global")`：只记 op（key/value/layer），不碰已提交 `StateStore` |
| 读己写 | `ProposalScope.get_data` / `ProposalBuilder.get_data` 把 `write_foundation` 视为 `world_foundation` 的读己写（同 key 后写覆盖；基线回落 `StateStore.get_data`） |
| get_tags | `ProposalBuilder.get_tags(eid)` 委托 `scope.get_tags(eid)` → `StateStore.get_tags(eid)`（只读；不新增 tag 写 op） |
| 提交应用 | `_apply_ops` 支持 `write_foundation`：调用 `StateStore.write_foundation(key,value,source=proposal.tool or "tool_proposal",layer=layer)` 公开写口；值/键中的 `tmp:` 引用提交时解析 |
| writes | 回执 `writes` 记 `{"op":"write_foundation","type":"world_foundation","key":key,"layer":layer}` |
| 提交/回滚 | 提交/回滚快照沿用 `StateStore.snapshot/restore`，覆盖 `foundation_layers` 侧表；生成期回滚不落盘，提交后 restore 回滚恢复 value+layer |
| 证据 | 沿用统一提交口：无证据/陈旧拒绝（`evidence_missing` / `evidence_stale`），不绕过 P1 |
| 开关/边界 | `TOOL_TWO_PHASE_ENABLED` 缺省 0；不改默认；不迁移工具；不新增 tag 写 op；不补 layer 读接口（`get_foundation_layer` / `list_foundation` 走 StateStore）；不跑 50；不打包；目标树仅申报文件、无 logs/saves/pyc |
| 测试 | 新增 `tests/test_foundation_write_ops.py`（F01–F07，30/30：提案隔离 / 读己写 / 提交 world_foundation+layer / 回滚清 layer / 无证据拒绝 / get_tags 委托 / 静态断言）；全量 143/143（142 旧 + 1 新；逐文件 `python -X utf8 -B`，每文件后清运行期 logs/saves 文件与 pyc/__pycache__） |
| 回滚点 | 上一版本 |

## 实体登记三 op


| 项 | 状态 |
|---|---|
| 写口补齐 | `ProposalBuilder.add_tag(entity_id, tag)`、`ProposalBuilder.add_entity_entry(entity_id, kind, content, quote="", source="", round=None)`、`ProposalBuilder.set_placement(entity_id, **kwargs)`：只记 ops，不碰已提交 `StateStore`；`add_entity_entry` 的 `round=None` 提交时取作用域轮次 |
| 提交应用 | `_apply_ops` 支持三个 op：`add_tag` 调 `StateStore.add_tag(target, tag, source=proposal.tool or "tool_proposal")` 公开写口；`add_entity_entry` 调 `coc.entity_model.add_entry` 公开写口；`set_placement` 调 `coc.entity_model.set_placement(state, target, **kwargs)` 公开写口（合并语义/校验沿用 entity_model）。模块加载期仍不导入 coc，仅在提交口惰性解析 `coc.entity_model`；不碰 StateStore 私有字典 |
| 临时 ID 解析 | `target` / `content` / `quote` / `source` / `set_placement` 的 `kwargs`（如 `scene_id`/`parent_id`/`owner_id`）中的 `tmp:` 引用提交时按现有 `_resolve_value` 规则解析；目标仍为 `tmp:` → `temp_id_unresolved` 拒绝 |
| writes | 回执 `writes` 记：`{"op":"add_tag","target","tag"}`；`{"op":"add_entity_entry","target","kind","entry_id"}`；`{"op":"set_placement","target","placement"}`（placement 为落库后的合并结果） |
| 读己写 | `ProposalBuilder.get_tags` / `ProposalScope.get_tags` 纳入未拒绝的 open `add_tag` 提案并按 tag 去重；`ProposalBuilder.get_data` / `ProposalScope.get_data` 对 `entity_entry` 纳入 open `add_entity_entry` 提案（按 entity_model 条目 schema 顺序追加）；提交后不再叠加；原有 `set_data` / `write_foundation` 读己写不变 |
| 证据/回滚/幂等 | 沿用统一提交口：无证据 → `evidence_missing` 不写入；`entity_model` 的条目/坐标校验失败（非法 kind、未注册实体、非法 placement 等）→ 整批 `snapshot/restore` 回滚、`report.error` 保留原始异常原文；快照覆盖 `tags`/`tag_index`、`entity_entry`、实体 `placement`；同键同内容复用回执、同键异内容 `idempotency_conflict` |
| 开关/边界 | `TOOL_TWO_PHASE_ENABLED` 缺省 0；不改默认；不迁移 `gen__register_entity` 或其他工具；不新增这三个之外的 builder op；不改提示词/schema；不跑 50；不打包；目标树仅申报文件、无 logs/saves/pyc |
| 测试 | 新增 `tests/test_entity_ops.py`（E01–E09，33/33：三 op 提案隔离/提交/回滚/回执、临时 ID 解析、tag 幂等、entry 校验、placement 合并、无证据拒绝、get_data/读己写、静态断言）；全量 151/151 |
| 回滚点 | 上一版本 |

## 工具义务/强制调用层


| 项 | 状态 |
|---|---|
| LLM 适配层 | `engine/llm_client.py`：`stream_chat(..., tool_choice=None)` → `_real_stream` 透传；缺省 `None` 不写请求参数（旧调用请求体零变化）；显式传入原样放进请求 kwargs。强制接口报错按既有 `LLMError` 上抛（保留失败原文），不静默降级、不吞错 |
| 网关义务 | `engine/tool_gateway.py`：`require_tool(name)` 只允许已注册工具（未注册抛 `ToolValidationError`，原文 `工具 '<name>' 未注册，不能声明工具义务`）；同轮第二个不同义务拒绝（不静默覆盖）、同工具重复幂等；`take_required_tool()` 一次性取用并清空；`required_tool()` 只读窥视；`begin_round`/`close_round` 清空义务；`unregister_tool` 清除同名义务 |
| 模块原语 | `modules/base_module.py`：`AIPrimitives.require_tool(name)` 委托网关，模块不直接触碰网关内部（AI-程序通信墙） |
| 主循环接线 | `engine/game_loop.py`：`Engine._main_stream(messages, tools, first_hop=...)`；仅 `_loop == 0` 取用义务，有义务传 `tool_choice={"type": "function", "function": {"name": name}}`，无义务/非首跳逐字旧调用 `stream_chat(messages, tools)`（不传 `tool_choice`）；不写状态、不兜底；`LLMError` 由既有 `EngineError` 分支回滚本轮生成期写入 |
| 触发策略 | `coc/time_flow.py`：`on_player_input` 对玩家明确问年份/哪年/季节做字面问句预筛（`_asks_time_context`），命中则 `ctx.ai.require_tool("gen__note_time_context")`；只声明义务，不替 AI 作答、不直接写状态；非问句不触发；不强制 `gen__bond_event`/`gen__stage_major_event` 等可选工具 |
| 测试 | 新增 `tests/test_tool_obligation.py`（46/46：义务注册/一次性/缺省无 tool_choice/未注册拒绝/问年份与季节触发/非问句不触发/接口报错不吞错且不降级重发/首跳取用/错误路径不改状态）；全量测试文件 142/142 通过（本任务新增后 142 个；新增前 141 个；既有 5 条静态断言过期由同期“迁移静态断言集中化”落地修复，不在本任务申报范围） |
| 边界 | 只接“年份/季节询问”一个触发；不改工具 schema/提示词；不强制可选工具；不跑 50；不打包；目标树仅申报文件、无 logs/saves/pyc |
| 回滚点 | 上一版本 |
| 未决/真实 API 限制 | DeepSeek thinking 模式可能不支持强制 `tool_choice`（本次未连接真实 API 验证）；若接口拒绝，错误经 `LLMError` 上抛并回滚本轮生成期写入，不静默丢弃强制；强制调用只保证“调用发生”，不保证工具内容/参数正确；不宣称解决全部工具调用率问题 |

## 实体登记工具迁移


| 项 | 状态 |
|---|---|
| 工具声明 | `coc/structured_extraction.py` 的 `gen__register_entity` 以 `write_mode="proposal"` 注册；工具名/描述/schema/返回形状不改；同模块 `gen__acquire_item` / `gen__use_ammo` / `gen__query_content` / `gen__query_npc_location` 等其余工具不改；`on_round_end` / `on_player_input` / `_try_upgrade` 不改 |
| handler 路径 | 有 builder：legal / pending / confirmed 三条路径的实体读（`builder.find_entity_by_name` / `builder.get_entity`）、entity 写（`builder.create_entity`）、tag 写（`builder.add_tag`）、entry 写（`builder.add_entity_entry`，存在性读同经 `builder.get_data("entity_entry", ...)`）、placement 写（`builder.set_placement`）、event 写（`builder.append_event`）、`npc_location` / extraction temp 写（`builder.set_data`）只经 builder（不碰已提交 StateStore）；轮次取 `builder.scope.round_no`；无 builder（开关 0 / 无作用域 / 旧假 AI 无访问口）：旧直接路径逐字保留（`ctx.state.find_entity_by_name` / `create_entity` / `add_tag` / `append_event` / `get_round` 等） |
| 保留语义 | 来源合法性校验（检定成功 / 本轮 KP 叙事提及 / 玩家引入且有记录 / 临时记忆或内容档案 / 模组预设 / 待确认）不变；本轮上限 `max_entities_per_round` 与空名拒绝原文/返回形状两路一致；同名确认（`confirmed_existing`）不重复建实体、identity 条目幂等（已有则不重写）；pending 返回 `temp_id = temp_{n}` 与 note 文案不变；`scope=scene`（场外氛围）不写 placement / `npc_location`；`person`→`npc` 归一、`personality_seed`、`brief≤40`、`name≤20` 保留；拒绝不产提案、不写 |
| 证据 | 工具 schema 不改（盲 AI）；`builder.draft_text` 非空时追加叙事引文，始终追加程序侧 `builder.add_system_record()`；真实时序（草稿为空）仅 system_record 也能提交，不再 `evidence_missing`；终稿改写使叙事锚点 stale 时 system_record 仍有效 |
| 开关 | `TOOL_TWO_PHASE_ENABLED` 缺省 0；关态/无作用域/旧假 AI 无 `current_proposal_builder` 访问口时走旧直接路径 |
| 测试 | 新增 `tests/test_register_entity_two_phase.py`（58/58：开关 0/1、无 builder 旧路径、提案不落盘、legal 提交 create_entity+tags+entry+placement+event+npc_location、回滚（含提交后 restore）、pending/confirmed、读己写（同作用域新实体同名确认 / pending 计数顺延 / 轮次）、system_record、owner、拒绝/上限、schema 与静态断言）；`tests/_proposal_tools.py` 已含 `coc/structured_extraction.py` |
| 全量 | 152 个测试文件：**149/152 通过**；3 个未通过均为既有静态断言过期（`tests/test_register_content_two_phase.py` R09、`tests/test_note_temp_two_phase.py` N09、`tests/test_npc_depart_two_phase.py` D09 仍断言全文件 `write_mode="proposal"` / `current_proposal_builder()` 计数为 3 且 `register_entity` 未迁移；本支迁移后为 4）；这 3 个测试文件不在本次申报范围，未改；待后续“测试断言同步”任务更新后恢复 152/152 |
| 边界 | 只迁移这一支；不迁移 `gen__acquire_item` / `gen__use_ammo` / 同模块其他工具；不新增 builder op / 通用层；不扩大强制策略；`on_round_end` 等非工具路径仍直接写（不宣称整个 structured_extraction 模块两阶段化）；不跑 50；不打包；目标树仅申报文件、无 logs/saves/pyc |
| 回滚点 | 上一版本 |
| 未决 | 上述 3 个测试文件的静态断言需在后续同步任务更新为 4 处 proposal 声明 / 4 处 `current_proposal_builder()` 且 `register_entity` 已迁移，才能恢复全量 152/152 |

## extraction 弹药工具迁移


| 项 | 状态 |
|---|---|
| 工具声明 | `coc/structured_extraction.py` 的 `gen__use_ammo` 以 `write_mode="proposal"` 注册；工具名/描述/schema/返回形状不改；同模块 `gen__acquire_item` / `gen__query_content` / `gen__query_npc_location` 等未迁移或只读工具不改；`on_round_end` / `on_player_input` 不改 |
| handler 路径 | 有 builder：PC 读（`builder.list_entities()`）、item 读（`builder.get_entity(item_id)`，含读己写视图）、item `core.count` 更新（`builder.update_entity(item_id, {"core": {"count": remaining}})`）、事件写（`builder.append_event("弹药消耗", ...)`）只经 builder（不碰已提交 StateStore）；无 builder（开关 0 / 无作用域）：旧直接路径逐字保留（`ctx.state.list_entities` / `get_entity` / `inventory.adjust_count` / `ctx.state.append_event`） |
| 保留语义 | PC/物品引用（`item_id` 缺失/空/非 item）、物品须在 PC 随身（`inventory.owns`）、`core.count` 必须是非 bool int、`rounds` 正整数、`quote` strip 后非空且按事实写回同口径逐字在本轮原文、不超额；拒绝原文/返回形状两路一致；成功返回 `{"allowed", "status": "used", "item_id", "item_name", "rounds", "remaining"}` 不变；事件 `弹药消耗 / 消耗弹药 / {item_name} -{rounds} → 剩 {remaining}` 不变；拒绝不产提案、不写 |
| 证据 | 工具 schema 不改（盲 AI）；`builder.draft_text` 非空时追加叙事引文，始终追加程序侧 `builder.add_system_record()`；真实时序（草稿为空、quote 经当前跳正文校验）仅 system_record 也能提交，不再 `evidence_missing`；终稿改写使叙事锚点 stale 时 system_record 仍有效 |
| 开关 | `TOOL_TWO_PHASE_ENABLED` 缺省 0；关态/无作用域走旧直接路径 |
| 测试 | 新增 `tests/test_use_ammo_two_phase.py`（58/58：开关 0/1、无 builder 旧路径、提案不落盘、提交 count+event、回滚、读己写、system_record、owner、拒绝/错误原文/数量、schema 与静态断言）；`tests/_proposal_tools.py` 的 structured_extraction 计数改为 5；`tests/test_note_temp_two_phase.py` / `tests/test_npc_depart_two_phase.py` / `tests/test_register_entity_two_phase.py` 移除 use_ammo 未迁移断言；全量 153/153（逐文件 `python -X utf8 -B`，每文件后清运行期 logs/saves 与 pyc/__pycache__） |
| 边界 | 只迁移这一支；不迁移 `gen__acquire_item` 或同模块其他工具；不新增 builder op（复用既有 `update_entity` / `append_event`）/通用层；不扩大强制策略；`on_round_end` 等非工具路径仍直接写（不宣称整个 structured_extraction 模块两阶段化）；不跑 50；不打包；目标树仅申报文件、无 logs/saves/pyc |
| 回滚点 | 上一版本 |
| 未决 | `gen__acquire_item` 仍需多步入栏/归属/造物路径，未迁移；`on_round_end` 等非工具路径未纳入 |

## COC 检定工具迁移


| 项 | 状态 |
|---|---|
| 工具声明 | `coc/rules_engine.py` 注册 `coc__check` / `coc__san_check` 后声明提案模式（`gateway.set_tool_write_mode(...)`）；工具名/描述/schema/source=`rule` 不改；其他规则工具/HP/物品不改 |
| handler 路径 | 有 builder：PC 读取（`builder.find_entity_by_name` / `_default_pc(builder)` → `builder.list_entities()`）、`builder.append_event`（检定事件）与 SAN `builder.update_entity(pc["id"], {"core": {"san": max(0, new_san)}})`（理智检定，保留 `>=0` 兜底）只经 builder；无 builder（开关 0 / 无作用域）：旧直接路径逐字保留（`state_store.find_entity_by_name` / `_default_pc(state_store)` / `state_store.append_event` / `self.set_san`） |
| 保留语义 | 骰点（含 `//mock` 强制骰一次性槽位与 `coc__san_check` 不读槽位）、`roll` / `skill_value` / `success_level` / `success` / `skill_type`、SAN `san_before/loss/san_after`、成功/失败/解读类加严提示原文、无 PC 拒绝原文 `未找到玩家角色实体` 两路一致；拒绝不产提案、不写 |
| 证据 | 工具 schema 不改（盲 AI）；`builder.draft_text` 非空时追加叙事引文，始终追加程序侧 `builder.add_system_record()`；真实时序（草稿为空）仅 `system_record` 也能提交，不再 `evidence_missing`；终稿改写使叙事锚点 stale 时 `system_record` 仍有效 |
| 开关 | `TOOL_TWO_PHASE_ENABLED` 缺省 0；关态/无作用域走旧直接路径 |
| 测试 | 新增 `tests/test_coc_checks_two_phase.py`（42/42：开关 0/1、无 builder 旧路径、提案不落盘、提交 event+SAN、回滚（生成期/提交后）、读己写（连续 SAN 50→48→46）、system_record（草稿空/混合/终稿改写）、owner、无 PC 拒绝、schema 与静态断言）；全量 154/154（逐文件 `python -X utf8 -B`，每文件后清运行期 logs/saves 与 pyc/__pycache__） |
| 边界 | 只迁移 `coc__check` / `coc__san_check`；不迁移其他规则工具/HP/物品；不新增 builder op / 通用层；不扩大强制策略；不跑 50；不打包；目标树仅申报文件、无 logs/saves/pyc |
| 回滚点 | 上一版本 |
| 未决 | 其他规则工具/HP/物品写面仍直接写（未迁移）；`coc__check` / `coc__san_check` 的提案仅在提案作用域内生效，作用域外仍走旧直写 |

## 物品切片迁移


| 项 | 状态 |
|---|---|
| 工具声明 | `coc/trunk_tools.py` 的 `trunk__add_possession` 在注册后以 `gateway.set_tool_write_mode("trunk__add_possession", "proposal")` 声明提案模式（gateway 无 AIPrimitives 的 `write_mode` 形参）；工具名/描述/schema/返回形状不改；`trunk__change_hp` / `gen__query_pc_profile` / `gen__read_context` 不改 |
| handler 路径 | 有 builder：PC 读取（`builder.list_entities` / `builder.get_entity`）、已登记 item 与场景读取随 builder 读己写视图；PC 物品栏更新（`builder.update_entity(pc_id, {"core": {"possessions": cur_ids}})`）与 item 归属（`_claim_item_owner(..., builder=builder)` → `builder.set_placement(entity_id, owner_kind="holder", owner_id=pc_id)`）只经 builder（不碰已提交 StateStore，不调 `inventory.ensure_owned` / `state.transaction`）；无 builder（开关 0 / 无作用域）：旧直接路径逐字保留（`inventory.ensure_owned` + `state.transaction` + `entity_model.set_placement`） |
| 保留语义 | 名称帽（空名/超 40 字拒）、总量帽（`possessions_max_items=30` 栏满拒）、身份解析（`resolve_item_mention` 歧义拒）、登记门槛（`item_not_registered`）、场景权威（`item_not_in_scene`）、已拥有幂等（`existing: true`，栏满时幂等成功）、入栏/转归属错误回滚与错误原文两路一致；旧路径首次添加返回的 `possessions` 仍为写前投影（未改变旧语义）；拒绝不产提案、不写 |
| 证据 | 工具 schema 不改（盲 AI）；`builder.draft_text` 非空时追加叙事引文（`builder.add_evidence(builder.draft_text)`），始终追加程序侧 `builder.add_system_record()`；真实时序（草稿为空）仅 system_record 也能提交，不再 `evidence_missing`；终稿改写使叙事锚点 stale 时 system_record 仍有效 |
| 开关 | `TOOL_TWO_PHASE_ENABLED` 缺省 0；关态/无作用域/无 builder 走旧直接路径 |
| 测试 | 新增 `tests/test_add_possession_two_phase.py`（52/52：开关 0/1、无 builder 旧路径、提案不落盘、提交 PC possessions + item placement、回滚（生成期/提交后）、读己写（连续添加/幂等）、system_record（草稿空/混合/终稿改写）、owner 审计、拒绝（缺参/空名/超帽/未登记/不在场景/栏满/无角色）两路原文一致、schema 与静态断言）；`tests/_proposal_tools.py` 清单加入 `coc/trunk_tools.py`；全量 155/155（逐文件 `python -X utf8 -B`，每文件后清运行期 logs/saves 与 pyc/__pycache__） |
| 边界 | 只迁移 `trunk__add_possession`；不迁移 `trunk__change_hp` / `gen__acquire_item` / 其他工具；不新增 builder op / 通用层；不扩大强制策略；`inventory` / `item_identity` / `entity_model` / `event_apply` 不改（物品实体/身份/场景读取仍只读既有公开面）；不跑 50；不打包；目标树仅申报文件、无 logs/saves/pyc |
| 回滚点 | 上一版本 |
| 未决 | `trunk__change_hp` 与其他物品/HP 写面仍直接写；`character_setup` / `strict_commit` 的 `_claim_item_owner` 直接写路径不在两阶段作用域（保留旧路径）；提案仅在提案作用域内生效，作用域外仍走旧直写 |

## extraction 物品工具迁移


| 项 | 状态 |
|---|---|
| 写口补齐（apply_event op） | `ProposalBuilder.apply_event(event)` 只记录 op：`{"op":"apply_event","event":event}`；`item_appeared` 造物事件提交前无真实实体 ID，分配作用域临时 ID（写入 op 的 `temp_id`、归入本提案 `temp_ids`）并返回，提交时映射为真实 item ID；其他事件不分配临时 ID、不扩事件种类 |
| 提交应用 | `_apply_ops` 支持 `apply_event`：惰性 import `coc.event_apply`，调用 `event_apply.apply_event(state, event, round_no=scope.round_no)`；`item_appeared` 成功后按 `item_name` 查 item 实体并写 `temp_to_real` / `scope.temp_map`；事件 `ok=False` 或造物实体缺失 → 抛 `ValueError("apply_event_failed: <reason>")`，提交口按提案失败恢复快照、清空回执；回执 `writes` 记 `{"op":"apply_event","type","event_id","applied","target"}`；不改其他 op/证据语义 |
| 读己写 | `ProposalScope._overlay` 对未拒绝的 `apply_event(item_appeared)` 暴露临时 item 实体（core.name/brief）；既有 `update_entity` / `set_placement` / `get_data` / `get_tags` 读己写不变；`item_not_registered` 的 `history_gap` 保持读已提交事件日志（旧口径） |
| 工具声明 | `coc/structured_extraction.py` 的 `gen__acquire_item` 以 `write_mode="proposal"` 注册；工具名/描述/schema/返回形状不改；`on_round_end` / `on_player_input` / `_try_upgrade` 不改；同模块其他工具不改 |
| handler 路径 | 有 builder：`viewer=builder`；PC/身份/物品/场景读取经 builder（`resolve_item_mention` / `pc_owns` / `_registered_item` / `_active_scene_pair` / `_item_reachable` 的 viewer 参数）；写入经 `builder.update_entity`（PC possessions）、`builder.set_placement`（item holder）、`builder.append_event("物品获取", ...)`；未登记 + 检定成功经 `builder.apply_event(item_appeared, event_id=plot_check:{round}:{name})`，提交时由 `event_apply` 造物并映射真实 ID；无 builder（开关 0 / 无作用域）：旧直接路径逐字保留（`ctx.state.transaction` + `inventory.ensure_owned` + `entity_model.set_placement` + `append_event`） |
| 保留语义 | 无角色 / 空名 / 身份歧义 / 未登记 / 不在场景 / 已拥有幂等拒绝原文与开关 0 一致；未登记 + 检定成功但无当前场景先在 handler 按 plot_check 失败原文 `detail=no_current_scene` 拒、不产提案；造物成功后场景校验与旧路径等价；拒绝不产提案、不写；事件失败提交口整体回滚；旧档字符串/卡面已拥有分支保留 |
| 证据 | 工具 schema 不改（盲 AI）；`builder.draft_text` 非空时追加叙事引文，始终追加程序侧 `builder.add_system_record()`；真实时序（草稿为空）仅 system_record 也能提交 |
| 开关 | `TOOL_TWO_PHASE_ENABLED` 缺省 0；关态/无作用域走旧直接路径 |
| owner | `structured_extraction.writes` 声明加入 `event_apply`（apply_event 提交时 event_apply 幂等标记/造物写入归属）；提交写入仍记在 `structured_extraction` 名下 |
| 测试 | 新增 `tests/test_acquire_item_two_phase.py`（63/63：开关 0/1、已登记提交 possessions+placement+event、未登记+检定成功提交 apply_event(item_appeared)+possessions+placement+event、回滚（生成期/提交后/事件失败）、读己写（possessions / tmp 造物）、system_record、owner、身份/场景/幂等/错误原文、schema 与静态断言）；`tests/_proposal_tools.py` 的 structured_extraction 计数改为 6；`tests/test_note_temp_two_phase.py` / `test_npc_depart_two_phase.py` / `test_register_entity_two_phase.py` / `test_use_ammo_two_phase.py` 移除 acquire_item 未迁移断言 |
| 全量 | 156 个测试文件：**156/156 通过**（逐文件 `python -X utf8 -B`，每文件后清运行期 logs/saves 与 pyc/__pycache__） |
| 边界 | 只迁移 `gen__acquire_item`；不迁移 `trunk__change_hp` / 其他工具；不扩其他 event；不新增通用层；`on_round_end` 等非工具路径仍直接写（不宣称整个 structured_extraction 模块两阶段化）；不跑 50；不打包；目标树仅申报文件、无 logs/saves/pyc |
| 回滚点 | 上一版本 |
| 未决 | `trunk__change_hp` 与其他写面仍直接写；提案仅在提案作用域内生效，作用域外仍走旧直写；apply_event 的临时 ID 映射仅覆盖 `item_appeared` 造物事件 |

## apply_event rules 通道


| 项 | 状态 |
|---|---|
| Gateway | `ToolGateway.set_rules(rules)` / `get_rules()`：保存 Engine 注入的 rules 引用；`begin_proposal_scope` 把 `rules` 传入 `ProposalScope`（未注入 → None，不伪造） |
| game_loop | `rules` 装配（`self.rules = _asm.rules`）后立即 `self.gateway.set_rules(self.rules)`（同一实例；裸核心 rules=None 同值透传）；不迁移 `trunk__change_hp` |
| 作用域/提交段 | `ProposalScope.rules`（缺省 None）；`_apply_ops` 的 `apply_event` 经 `_EventApplyChannel` 把 `scope.rules` 透传 `coc.event_apply.apply_event(..., rules=...)`；`change_hp` 只走 `rules.set_hp`、`change_san` 只走 `rules.set_san`、`change_mp` 只走 `rules.set_mp` |
| 无 rules 拒绝 | `scope.rules is None` 且事件为 `change_hp` / `change_san` / `change_mp` → 调 `event_apply` 之前 `ValueError("apply_event_rules_missing: <type>")`；提交口按整批失败 `snapshot/restore` 回滚、`report.error` 含原文、无回执、零写入（不落入 test-only 直写）；作用域恢复 open 可重试 |
| item_appeared | 路径不变：提案分配 `tmp:` 临时 ID、提交建 item 并落场景、temp→真实 ID；有/无 rules 两路一致；无场景仍 `apply_event_failed: no_current_scene` |
| 开关/边界 | `TOOL_TWO_PHASE_ENABLED` 缺省 0；不改 `coc/event_apply.py`（test-only 直写分支保留，但提案路径无 rules 不再进入）；不改其他事件/工具/默认；不迁移 `trunk__change_hp`；不跑 50；不打包；目标树仅申报文件、无 logs/saves/pyc |
| 测试 | 新增 `tests/test_apply_event_rules.py`（R01–R05，31/31：通道 / rules.set_hp·set_san·set_mp / 无 rules 拒绝且零写入 / item_appeared 回归 / 静态断言）；全量 157/157 |
| 回滚点 | 上一版本 |
| 未决 | `trunk__change_hp` 仍直接写（未迁移）；提案路径外的 `apply_event(rules=None)` test-only 直写仍保留（未改事件层默认）；`change_hp` 无 rules 的提交段拦截只在提案提交层生效，其他调用方直接调 `event_apply` 时仍维持旧口径 |

## HP 工具迁移


| 项 | 状态 |
|---|---|
| 写口补齐（apply_event enqueue） | `ProposalBuilder.apply_event(event, enqueue=False)` 可选透传；显式 `enqueue=True` 时 op 保存 `"enqueue": True`（缺省不写该键，既有 `item_appeared` op 形状不变）；`_EventApplyChannel` 保存 rules+enqueue，提交段 `event_apply.apply_event(..., rules=..., enqueue=...)` 原样透传；不改其他 op / 证据语义 |
| 读己写 | `ProposalScope._overlay` 对未拒绝提案的 `apply_event(change_hp)` 按 event_apply 同口径（clamp 0..hp_max）叠加到 PC `core.hp`，同轮后续调用读到前序 HP；`_injury_claims` 叠加本作用域 pending `change_hp` 负 delta 事件的 claim（同 key / 同 evidence 判重），不写已提交 StateStore |
| 工具声明 | `coc/trunk_tools.py` 的 `trunk__change_hp` 在注册后以 `gateway.set_tool_write_mode("trunk__change_hp", "proposal")` 声明提案模式；工具名/描述/schema/返回形状不改；`trunk__add_possession` / 只读工具不改 |
| handler 路径 | 有 builder：PC/HP 读取经 builder（读己写）；`change_hp` 事件（含 source/event_id/claim 字段，`enqueue=True`）与 `HP变动` 世界事件只经 `builder.apply_event` / `builder.append_event`（不碰已提交 StateStore）；提交时 event_apply 经 `rules.set_hp` 落 HP、同事务落 injury_claims 与 outbox；无 builder：旧直接路径逐字保留（`resource_change(state, "hp", ..., rules=rules, enqueue=True)` + 回读 + `state.append_event`） |
| 保留语义 | 显式 delta 优先 / severity 映射 / 负 delta 与 severity 路径举证 / evidence 原文逐字校验 / `injury_key` 派生与同 key 同 evidence 判重（`duplicate_injury`）/ 正 delta 不举证 / delta=0 no-op 但补 HP变动事件 / 每次调用唯一 `trunk-hp:{round}:{uuid}` event_id / 无角色、缺参、非法参数的拒绝原文 / 返回 `hp_before/hp_after/hp_max/hint`；拒绝不产提案、不写；提交失败整批回滚可重试 |
| 证据 | 工具 schema 不改（盲 AI）；`builder.draft_text` 非空时追加叙事引文（`builder.add_evidence`），始终追加程序侧 `builder.add_system_record()`；真实时序（草稿为空）仅 system_record 也能提交；终稿改写使叙事锚点 stale 时 system_record 仍有效 |
| 开关 | `TOOL_TWO_PHASE_ENABLED` 缺省 0；开关 0 / 开关 1 无作用域走旧直接路径（双臂行为/错误原文一致） |
| 测试 | 新增 `tests/test_change_hp_two_phase.py`（51/51：开关 0/1、提案不落盘、提交 HP+rules.set_hp+claim+outbox+event、回滚（生成期/提交后/事件失败）、读己写（连续 HP + pending claim 判重）、system_record（草稿空/混合/终稿改写）、owner、错误与 rules 缺失门、schema 与静态断言）；全量 158 个测试文件：**155/158 通过**，3 个未通过均为既有静态断言过期（`test_acquire_item_two_phase.py` A09 断言 `apply_event(self, event: dict)` 旧签名；`test_add_possession_two_phase.py` A08 断言 `set_tool_write_mode` / `current_builder` 计数各 1 且 `change_hp` 未迁移；`test_apply_event_rules.py` R05 断言通道调用串与 `change_hp` 未迁移），这些测试文件不在本次申报范围，未改 |
| 边界 | 只迁移 `trunk__change_hp`；不迁移 `on_round_end` / 其他工具；不改其他事件；不新增通用层；不跑 50；不打包；目标树仅申报文件、无 logs/saves/pyc |
| 回滚点 | 上一版本 |
| 未决 | 上述 3 个既有测试文件的静态断言需在后续同步任务更新（apply_event 新签名、`set_tool_write_mode` / `current_builder` 计数、change_hp 已迁移），才能恢复全量 158/158；`on_round_end` 等非工具路径仍直接写（不宣称整个 trunk/HP 写面两阶段化）；提案仅在提案作用域内生效，作用域外仍走旧直写 |

## S4/S5 钩子提案通道


| 项 | 状态 |
|---|---|
| Gateway 钩子 builder | `ToolGateway.begin_hook_proposal(module, hook)`：仅 `TOOL_TWO_PHASE_ENABLED=1` 且当前 `ProposalScope` open 时创建 `ProposalBuilder`；无作用域 / 开关 0 → None（旧路径）。tool=`hook__<module>__<hook>`、intent_id=`hook:<module>:<hook>:r<round>:<call_seq>`、writer=模块名、call_seq 与工具共用同一计数器并递增（每次钩子调用唯一，幂等键不撞车）。`finish_hook_proposal(builder)`：有 ops 才 build 并 `add_proposal` 到同一作用域；无 ops 不改作用域；不新增 op、不直接写 StateStore |
| game_loop 绑定 | 仅 `on_round_end` 路径（`Engine._run_round_end_hooks`）：每个模块钩子执行期间 `tool_proposal.bind_builder(hook_builder)`；钩子结束后仅当 builder 有 ops 才 `add_system_record()` + `finish_hook_proposal`；无作用域 / 无 ops 不改。`pre_persist` / `on_player_input` / 其他钩子路径不动 |
| undercurrent 迁移 | `coc/undercurrent.py::on_round_end`：有 builder 时 pressure / clue board 读取与 pressure 写入只经 builder（`_pressure_via_builder`，不碰已提交 StateStore）；无 builder 旧直接路径保留；随机风味 / 隐藏指令 / trace 保留；不新增 op / 不改工具 schema |
| 证据 / 提交 | 钩子提案证据为程序侧 `system_record`（由 game_loop 在钩子收口时追加；record_id=proposal.intent_id、record_tool=proposal.tool）；沿用 `commit_round` 统一提交，与同轮工具提案同一作用域、按提案顺序提交（钩子可读己写同轮工具提案） |
| 开关 / 边界 | 默认开关仍 0；仅最小钩子通道（只 `undercurrent.on_round_end`）；不迁移 `pre_persist` / `on_player_input` / 其他钩子；不新增 op；不跑 50；目标树仅申报文件、无 logs/saves/pyc |
| 测试 | 新增 `tests/test_hook_proposal_channel.py`（H01–H08，35/35：P1=0 / 无作用域 / 无 builder 旧路径；钩子提案进入同一作用域并提交；与工具提案同作用域读己写 + 提交顺序；回滚；system_record 证据；owner 审计；风味/隐藏指令/trace 保留；其他钩子不破坏；静态断言）；全量 159 个测试文件：**158/159 通过**，1 个未通过为既有整机断言过期（`tests/test_tool_two_phase.py` 的“整机：S6 提交口被调用并提交 1 个提案”：undercurrent.on_round_end 钩子提案进入同一作用域后 `committed` 由 1 变 2；该测试文件不在本次申报范围，未改）；逐文件 `python -X utf8 -B`，每文件后清运行期 logs/saves 与 pyc/__pycache__ |
| 回滚点 | 上一版本 |
| 未决 | 只迁移 `undercurrent.on_round_end` 一条钩子；其他模块 `on_round_end`（time_flow 等）与 S4 `pre_persist` / `on_player_input` / S5 deferred 重放仍直接写；不宣称 S4/S5 全量两阶段化。`tests/test_tool_two_phase.py` 整机断言需同步为 2 个提案（探针工具 + undercurrent 钩子）或按工具过滤；`tests/test_undercurrent_two_phase.py` 的 U08 旧静态断言（“on_round_end 未被本支改动”）已过期，当前因钩子 builder 经 `_hook_proposal` 访问而仍通过，需在后续同步任务更新其语义 |

## 线索钩子迁移


| 项 | 状态 |
|---|---|
| 钩子迁移 | `coc/clue_chain.py::on_round_end`：有 builder 时 clue board 读取（`builder.get_data("clue", "board", {})`）与 `clue_board` foundation 写入（`builder.write_foundation("clue_board", {...})`）只经 builder（`_foundation_via_builder`），不碰已提交 StateStore；无 builder 旧直接路径逐字保留（`ctx.state.get_data` / `ctx.state.write_foundation(..., source=self.name)`，保留原缩进） |
| 保留语义 | trace 条件与明细保留（`gen__register_clue` 且 `registered` 才 trace）；foundation 值 `{total, counters, round}` 不变，提案态 `round` 取 `builder.scope.round_no`、旧路径取 `ctx.round_no`；`on_player_input` / `gen__register_clue` handler 不改 |
| 证据 / 提交 | 钩子提案证据为程序侧 `system_record`（game_loop 在钩子收口时统一追加）；沿用 `commit_round` 与同作用域工具提案同批提交；`write_foundation` 经 `_apply_ops` → `StateStore.write_foundation` 公开写口落盘（layer 进 snapshot/restore） |
| 开关 / 边界 | 默认开关仍 0；只迁移 `clue_chain.on_round_end`；不迁移其他钩子 / `on_player_input` / 工具；不新增 op；不跑 50；不打包；目标树仅申报文件、无 logs/saves/pyc |
| 测试 | 新增 `tests/test_clue_hook_two_phase.py`（K01–K07，32/32：开关 0 / 开关 1 无作用域 / 直接调用无 builder 旧路径；钩子提案不落盘、同作用域提交 clue_board foundation；与 `gen__register_clue` 工具提案同作用域读己写 + 提交顺序；回滚（生成期 / 提交后 restore）；system_record；owner；静态断言）；全量 160 个测试文件：**159/160 通过**，1 个未通过为既有整机断言过期（`tests/test_tool_two_phase.py` 的“整机：S6 提交口被调用并提交 2 个提案（工具提案 + 钩子提案）”只列工具提案 + undercurrent 钩子提案，clue_chain 钩子提案进入同一作用域后 `committed` 由 2 变 3；该测试文件不在本次申报范围，未改）；逐文件 `python -X utf8 -B`，每文件后清运行期 logs/saves 与 pyc/__pycache__ |
| 回滚点 | 上一版本 |
| 未决 | `tests/test_tool_two_phase.py` 整机断言需后续同步为 3 个提案（探针工具 + undercurrent 钩子 + clue_chain 钩子）或按工具名过滤，才能恢复全量 160/160；其他模块 `on_round_end`（time_flow 等）、S4 `pre_persist` / `on_player_input` / S5 deferred 仍直接写；不宣称 S4/S5 全量两阶段化；`undercurrent` 段“未决”中提到的旧静态断言仍待后续同步任务处理，不在本次范围 |

## 检定触发钩子迁移


| 项 | 状态 |
|---|---|
| 钩子迁移 | `coc/check_trigger.py::on_round_end`：有 builder 时 `check_meta` 读取（`builder.get_data("check_meta", "rounds_since_check", 0)`）、`set_data`（`rounds_since_check` / `candidates_last_round`）与 `append_event`（`主动检定要求识别` / `检定候选提示`）只经 builder（`_round_end_via_builder`），不碰已提交 StateStore；无 builder 旧直接路径逐字保留（`ctx.state.get_data` / `set_data(..., source=self.name)` / `append_event`） |
| 保留语义 | 实例镜像 `_rounds_since_check` 与 state 同值；`on_player_input` 的候选/主动要求识别与【检定触发】隐藏指令不变；轮末【检定候选】/【频率兜底】隐藏指令（priority=4）、未调用/未交棒 warn trace、`dice_offer.handoff_round` 交棒判定与 `candidates_last_round` 写入不变；`on_register` 不改 |
| 证据 / 提交 | 钩子提案证据为程序侧 `system_record`（game_loop 在钩子收口时统一追加）；沿用 `commit_round` 与同作用域工具提案同批提交；`set_data` / `append_event` 经 `_apply_ops` → StateStore 公开写口落盘 |
| 开关 / 边界 | 默认开关仍 0；只迁移 `check_trigger.on_round_end`；不迁移 `on_player_input` / 其他钩子 / 工具；不新增 op；不跑 50；不打包；目标树仅申报文件、无 logs/saves/pyc |
| 测试 | 新增 `tests/test_check_trigger_hook_two_phase.py`（C01–C08，41/41：开关 0 / 开关 1 无作用域 / 直接调用无 builder 旧路径；钩子提案不落盘、同作用域提交 check_meta + event；读己写（5→6→7）；回滚（生成期 / 提交后 restore）；system_record；owner；注入/频率兜底/主动要求；静态断言与卫生）；`tests/_proposal_tools.py` 的 `EXPECTED_HOOK_TOOLS` 加入 `hook__check_trigger__on_round_end`；全量 161/161（逐文件 `python -X utf8 -B`，每文件后清运行期 logs/saves 与 pyc/__pycache__） |
| 回滚点 | 上一版本 |
| 未决 | 其他模块 `on_round_end`（time_flow 等）、S4 `pre_persist` / `on_player_input` / S5 deferred 仍直接写；不宣称 S4/S5 全量两阶段化；check_trigger 提案仅在提案作用域内生效，作用域外仍走旧直写 |

## 野性反转钩子迁移


| 项 | 状态 |
|---|---|
| 钩子迁移 | `coc/wild_reversal.py::on_round_end`：有 builder 时 `wildcard.current` 读取（`builder.get_data("wildcard", "current", {})`）与写入（`builder.set_data("wildcard", "current", cur)`）只经 builder（`_round_end_via_builder`），不碰已提交 StateStore；无 builder / 旧假 AI 无访问口时旧直接路径逐字保留（`ctx.state.get_data` / `ctx.state.set_data(..., source=self.name)`） |
| 保留语义 | 停滞规则（无进展递增 / 进度工具归零）与进度工具集合（`coc__check` / `coc__san_check` / `gen__register_entity` / `gen__register_clue` / `gen__reveal_undercurrent` / `gen__acquire_item`）保留；读己写保留既有字段（`last_reversal_round` / `triggered` 等）；`on_player_input` / `on_register` 不改 |
| 证据 / 提交 | 钩子提案证据为程序侧 `system_record`（game_loop 在钩子收口时统一追加）；沿用 `commit_round` 与同作用域工具提案同批提交；`set_data` 经 `_apply_ops` → StateStore 公开写口落盘 |
| 开关 / 边界 | 默认开关仍 0；只迁移 `wild_reversal.on_round_end`；不迁移 `on_player_input` / 其他钩子 / 工具；不新增 op；不跑 50；不打包；目标树仅申报文件、无 logs/saves/pyc |
| 测试 | 新增 `tests/test_wild_reversal_hook_two_phase.py`（C01–C08：开关 0 / 开关 1 无作用域 / 直接调用无 builder 旧路径；钩子提案不落盘、同作用域提交 wildcard.current；读己写（5→6→7）；回滚（生成期 / 提交后 restore）；system_record；owner；停滞规则 / 进度工具判定 / on_player_input 不改；静态断言与卫生）；`tests/_proposal_tools.py` 的 `EXPECTED_HOOK_TOOLS` 加入 `hook__wild_reversal__on_round_end`；全量 162/162（逐文件 `python -X utf8 -B`，每文件后清运行期 logs/saves 与 pyc/__pycache__） |
| 回滚点 | 上一版本 |
| 未决 | 其他模块 `on_round_end`（time_flow 等）、S4 `pre_persist` / `on_player_input` / S5 deferred 仍直接写；不宣称 S4/S5 全量两阶段化；wild_reversal 提案仅在提案作用域内生效，作用域外仍走旧直写；`on_player_input` 仍直接写 |

## 世界更新钩子迁移


| 项 | 状态 |
|---|---|
| 钩子迁移 | `coc/world_update.py::on_round_end`：有 builder 时 imprint log 读取（`builder.get_data("imprint", "log", [])`）、cursor 读取（`builder.get_data("world_foundation", "world_update_cursor", 0)`）与两条 foundation 写入（`builder.write_foundation("world_update:<round>", {...})` / `builder.write_foundation("world_update_cursor", <round>)`）只经 builder（`_round_end_via_builder`），不碰已提交 StateStore；无 builder / 旧假 AI 无访问口时旧直接路径逐字保留（`ctx.state.get_data` / `ctx.state.write_foundation(..., source=self.name)`，`_write_summary` 不改） |
| 保留语义 | interval 间隔（`ctx.round_no % interval`）、按地点聚合、行为去重取末三条（`dict.fromkeys`）、摘要 300 字截断、`round > cursor` 过滤、trace 明细（`压缩写入 N 条印记（M 地点）`）保留；提案态轮次取 `builder.scope.round_no`、旧路径取 `ctx.round_no`；无 recent 不写不 trace；不改其他钩子 / 工具 |
| 证据 / 提交 | 钩子提案证据为程序侧 `system_record`（game_loop 在钩子收口时统一追加）；沿用 `commit_round` 与同作用域工具提案同批提交；`write_foundation` 经 `_apply_ops` → `StateStore.write_foundation` 公开写口落盘（layer 进 snapshot/restore） |
| 开关 / 边界 | 默认开关仍 0；只迁移 `world_update.on_round_end`；不迁移其他钩子 / 工具；不新增 op；不跑 50；不打包；目标树仅申报文件、无 logs/saves/pyc |
| 测试 | 新增 `tests/test_world_update_hook_two_phase.py`（W01–W08，44/44：开关 0 / 开关 1 无作用域 / 直接调用无 builder / 旧假 AI 旧路径；钩子提案不落盘、同作用域提交 `world_update:<round>` + cursor（layer=global）；读己写（同作用域第二次钩子读到前序 cursor，不再追加提案）；回滚（生成期 / 提交后 restore）；system_record（草稿为空仍提交）；owner；interval / 聚合 / 截断 / cursor 过滤两路一致；静态断言与卫生）；`tests/_proposal_tools.py` 的 `EXPECTED_HOOK_TOOLS` 加入 `hook__world_update__on_round_end`；全量 163 个测试文件：**162/163 通过**，1 个未通过为既有整机断言 `tests/test_tool_two_phase.py`（`EXPECTED_HOOK_TOOLS` 加入 world_update 后整机按清单期望第 1 轮提交该钩子提案，但 world_update `interval=5` 在第 1 轮不产提案；该测试文件不在本次申报范围，未改）；逐文件 `python -X utf8 -B`，每文件后清运行期 logs/saves 与 pyc/__pycache__ |
| 回滚点 | 上一版本 |
| 未决 | 其他模块 `on_round_end`（time_flow 等）、S4 `pre_persist` / `on_player_input` / S5 deferred 仍直接写；不宣称 S4/S5 全量两阶段化；world_update 提案仅在提案作用域内生效，作用域外仍走旧直写；`tests/test_tool_two_phase.py` 整机断言需后续同步（`interval=5` 的钩子不应按“第 1 轮必产提案”列入同一期望，或整机场景推进到 interval 轮）才能恢复全量 163/163 |

## 世界自洽性钩子迁移


| 项 | 状态 |
|---|---|
| 钩子迁移 | `coc/consistency_check.py::on_round_end`：有 builder 时 `consistency_last_day` / `consistency_report` / `consistency_open` 的读取与写入只经 builder（`builder.get_data("world_foundation", ...)` / `builder.write_foundation(...)`，读己写覆盖同作用域前序钩子提案；`_carried_assertion_findings(ctx, builder)` 读己写 `consistency_open`），不碰已提交 StateStore；无 builder / 开关 0 / 无作用域 / 旧假 AI 无访问口时旧直接路径保留（直接读 `ctx.state`、直接 `ctx.state.write_foundation(..., source=self.name)`） |
| 保留语义 | 检测面（数值 / 实体重名 / 标签矛盾 / 引用 / 时间倒流 / entity_entry / entity_card / slot_binding / 无据条目）与阈值不变；提示灯【自洽性提示灯】（只对 new 注入、priority=2）、冲突 trace、`consistency_report` 只带 new 的增量口径、同轮续写累加 new/resolved 与 findings 合并去重、同轮无新增/解除且 open 未变不重写、解除轮 findings=[]/resolved=N/open 清空全部保留；`_base_findings` / `_round_end_output` 两路共用同一检测与输出语义 |
| 其它钩子不改 | `pre_persist` 主判点 `check_pre_persist` / `_emit_extra`（无据条目前移判定，仍直接写 `consistency_report` / `consistency_open`）与 `consistency_check_hook` 不改；不迁移 `on_player_input`（本模块无） / 其他模块钩子 |
| 证据 / 提交 | 钩子提案证据为程序侧 `system_record`（game_loop 在钩子收口时统一追加）；沿用 `commit_round` 与同作用域工具提案同批提交；`write_foundation` 经 `_apply_ops` → `StateStore.write_foundation` 公开写口落盘（layer 进 snapshot/restore）；owner 归属 `consistency_check`（`writes` 已声明 `world_foundation`） |
| 开关 / 边界 | 默认开关仍 0；只迁移 `consistency_check.on_round_end`；不迁移其他钩子 / 工具；不新增 op；不跑 50；不打包；目标树仅申报文件、无 logs/saves/pyc |
| 测试 | 新增 `tests/test_consistency_hook_two_phase.py`（T01–T08，40/40：开关 0 / 开关 1 无作用域 / 直接调用无 builder / 旧假 AI 旧路径；钩子提案不落盘、同作用域提交三条 foundation（last_day/report/open，layer=global）；读己写（前序 last_day/open/report 提案可见）；同轮报告不重写/不重复注入 + 下一轮解除；回滚（生成期 / 提交后 restore）；system_record（草稿为空仍提交）；owner（enforce=1 + audit 均无 violation）；静态断言与卫生）；`tests/_proposal_tools.py` 的 `EXPECTED_HOOK_TOOLS` 与 `ROUND1_HOOK_TOOLS` 加入 `hook__consistency_check__on_round_end`；全量 164/164（逐文件 `python -X utf8 -B`，每文件后清运行期 logs/saves 与 pyc/__pycache__） |
| 回滚点 | 上一版本 |
| 未决 | 其他模块 `on_round_end`（time_flow 等）、S4 `pre_persist` / `on_player_input` / S5 deferred 仍直接写；不宣称 S4/S5 全量两阶段化；`UNSUPPORTED_ENTRY_REPAIR_ENABLED=1` 时 on_round_end 兜底检出的条目隔离仍经 `entity_model.mark_entry_unsupported` 直接写 `entity_entry`（不在本次三个 foundation 写入范围内）；consistency_check 提案仅在提案作用域内生效，作用域外仍走旧直写；其他模块 `on_round_end` 未迁移 |

## 时间流钩子迁移


| 项 | 状态 |
|---|---|
| 钩子迁移 | `coc/time_flow.py::on_round_end`：有 builder 时 `clock.brief_streak` 读取（`builder.get_data("clock", "brief_streak", 0)`）、强制推进 `_advance(..., builder=builder)`、隐藏指令前 `clock.now` 读取（`builder.get_data("clock", "now")`）与 `set_data`（`brief_streak`）/ `append_event`（`时段推进`）只经 builder，不碰已提交 StateStore；无 builder / 开关 0 / 无作用域 / 旧假 AI 无访问口时旧直接路径逐字保留（直接读 `ctx.state`、直接 `ctx.state.set_data(..., source=self.name)` / `append_event`） |
| 保留语义 | AI 报告优先（`gen__advance_time` 的 advanced 重置连击）、启发词命中未报告只 trace 不兜底推进、连续短行动上限（`brief_action_limit=3`）强制推进与【时间流逝】隐藏指令（priority=2）、`_brief_streak` 实例镜像、advance / heuristic trace 全部保留；`on_player_input`（启发词隐藏指令 / 时间问句工具义务）不改 |
| 证据 / 提交 | 钩子提案证据为程序侧 `system_record`（game_loop 在钩子收口时统一追加）；沿用 `commit_round` 与同作用域工具提案同批提交；`set_data` / `append_event` 经 `_apply_ops` → StateStore 公开写口落盘 |
| 开关 / 边界 | 默认开关仍 0；只迁移 `time_flow.on_round_end`；不迁移 `on_player_input` / 其他钩子 / 工具；不新增 op；不跑 50；不打包；目标树仅申报文件、无 logs/saves/pyc |
| 测试 | 新增 `tests/test_time_flow_hook_two_phase.py`（F01–F08，40/40：开关 0 / 开关 1 无作用域 / 直接调用无 builder / 旧假 AI 旧路径；钩子提案不落盘、同作用域提交 clock.now + brief_streak + event；读己写（工具提案先写 clock.now，钩子续推）；回滚（生成期 / 提交后 restore）；system_record（草稿为空仍提交）；owner（enforce=1 + audit 无 violation）；强制推进 / 隐藏指令 / AI 报告重置 / 启发词只 trace；静态断言与卫生）；`tests/_proposal_tools.py` 的 `EXPECTED_HOOK_TOOLS` 与 `ROUND1_HOOK_TOOLS` 加入 `hook__time_flow__on_round_end`；全量 165 个测试文件：**164/165 通过**，1 个未通过为既有静态断言过期（`tests/test_advance_time_two_phase.py` 的 A08“on_round_end 不改（无 builder，仍直接读写 state）”，本任务迁移 time_flow.on_round_end 后该断言过期；该测试文件不在本次申报范围，未改）；逐文件 `python -X utf8 -B`，每文件后清运行期 logs/saves 与 pyc/__pycache__ |
| 回滚点 | 上一版本 |
| 未决 | `tests/test_advance_time_two_phase.py` 的 A08 旧静态断言（“on_round_end 不改（无 builder，仍直接读写 state）”）因本支迁移而过期，需后续测试断言同步任务更新为双路径语义才能恢复全量 165/165；该测试文件不在本次申报范围，未改；S4 `pre_persist` / `on_player_input` / S5 deferred 与其他模块 `on_round_end` 仍直接写；不宣称 S4/S5 全量两阶段化；time_flow 提案仅在提案作用域内生效，作用域外仍走旧直写；`on_player_input` 仍直接写（不宣称整个 time_flow 模块两阶段化） |

## 标签沉底钩子迁移


| 项 | 状态 |
|---|---|
| 写口补齐（reinforce_tag op） | `ProposalBuilder.reinforce_tag(entity_id, tag, amount=1.0)` 只记录 op `{"op":"reinforce_tag","target","tag","amount"}`，不碰已提交 `StateStore`；不新增其他 tag 写口 |
| 提交应用 | `_apply_ops` 支持 `reinforce_tag`：调用 `StateStore.reinforce_tag(target, tag, amount=amount, source=proposal.tool or "tool_proposal")` 公开写口；目标 `tmp:` 引用提交时解析，未解析拒绝 `temp_id_unresolved`；标签不存在时沿用 StateStore 语义（不隐式创建）；回执 `writes` 记 `{"op":"reinforce_tag","target","tag","amount"}` |
| 读己写 | `ProposalScope.get_tags` / `ProposalBuilder.get_tags` 对未拒绝提案的 `reinforce_tag` 按 op 顺序叠加 weight（`round(weight + amount, 2)`，与 StateStore 同口径）；仅作用于已存在（或同作用域 pending `add_tag`）的标签；不创建不存在的标签 |
| 钩子迁移 | `coc/tag_settling.py::on_round_end`：有 builder 时实体/tag 读取（`builder.list_entities(only_world=True)` / `builder.get_tags`）、`builder.reinforce_tag`、`builder.write_foundation("settled_tags", ...)`、`builder.append_event("标签沉底", ...)` 只经 builder（`_settle_via_builder`），不碰已提交 StateStore；无 builder / 开关 0 / 无作用域 / 旧假 AI 无访问口时旧直接路径逐字保留（`ctx.state.list_entities` / `get_tags` / `reinforce_tag(..., source=self.name)` / `write_foundation` / `append_event`） |
| 保留语义 | interval=10（`TUNABLE["tag_settling"]["settle_interval"]`，在 builder 分支之前门控）、成熟标签门槛 `settle_min_entities=2`、排除 `场外氛围`、`settled_tags` 值 `{round, tags}`、事件 `标签沉底 / 世界 / 沉底结算`、trace `settle` 明细保留；提案态轮次取 `builder.scope.round_no`、旧路径取 `ctx.round_no`；不新增 tag op / 工具 / schema，不改其他钩子 |
| 证据 / 提交 | 钩子提案证据为程序侧 `system_record`（game_loop 在钩子收口时统一追加）；沿用 `commit_round` 与同作用域工具提案同批提交；`reinforce_tag` / `write_foundation` / `append_event` 经 `_apply_ops` → StateStore 公开写口落盘 |
| 开关 / 边界 | 默认开关仍 0；只迁移 `tag_settling.on_round_end` 并补 `reinforce_tag` 单一 op；不迁移其他钩子 / 工具；不新增其他 tag op；不跑 50；不打包；目标树仅申报文件、无 logs/saves/pyc |
| 测试 | 新增 `tests/test_tag_settling_hook_two_phase.py`（T01–T08：开关 0 / 开关 1 无作用域 / 直接调用无 builder / 旧假 AI 旧路径；钩子提案不落盘、同作用域提交 reinforce_tag×2 + settled_tags foundation + event；读己写（连续两次钩子 1.0→2.0→3.0、builder 自身 ops 读回、不存在标签不创建）；回滚（生成期 / 提交后 restore）；system_record（草稿为空仍提交）；owner（tag / world_foundation / event_log 归 tag_settling、无 violation）；interval=10 / 成熟标签门槛 / 排除场外氛围 / trace；静态断言与卫生）；`tests/_proposal_tools.py` 的 `EXPECTED_HOOK_TOOLS` 加入 `hook__tag_settling__on_round_end`（ROUND1 不加：interval=10）；全量 166/166（逐文件 `python -X utf8 -B`，每文件后清运行期 logs/saves 与 pyc/__pycache__） |
| 回滚点 | 上一版本 |
| 未决 | 其他模块 `on_round_end` 与 S4 `pre_persist` / `on_player_input` / S5 deferred 仍直接写；不宣称 S4/S5 全量两阶段化；tag_settling 提案仅在提案作用域内生效，作用域外仍走旧直写；`tag_settling` 的遗忘接口 `remove_tag` 仍未接入两阶段 |

## 玩家印记钩子迁移


| 项 | 状态 |
|---|---|
| 钩子迁移 | `coc/player_imprint.py::on_round_end`：有 builder 时 tool_calls 捕获（`coc__san_check` / `trunk__change_hp` / `coc__check` / `gen__register_entity`）、extreme checks 台账补记、`_age`、imprint log/counter 读写与高重要性 `write_foundation` 只经 builder（`_hook_proposal` 取得，经 `_make` / `_append` / `_next_id` / `_age` 的既有 builder 分支）；不碰已提交 StateStore；无 builder / 开关 0 / 无作用域 / 旧假 AI 无访问口时旧直接路径保留（直接读 `ctx.state`、直接 `ctx.state.set_data(..., source=self.name)` / `write_foundation`） |
| 保留语义 | seen 同轮同 `(skill, level)` 去重（tool_calls 与检定台账同轮去重）、极端档位（`大成功`/`大失败`/`失败大`）、importance 分级（SAN/HP 变化=高、极端检定=中高、接触新对象=中）、`max_log` 上限、老化阈值（低 30 / 中 60，`_age` 轮次提案态取 `builder.scope.round_no`、旧路径取 `ctx.round_no`）、`imprint:<id>` 地基痕迹不随老化删除；trace event（`imprint` / `age`）保留；`on_register` / `gen__log_imprint` handler 不改 |
| 证据 / 提交 | 钩子提案证据为程序侧 `system_record`（game_loop 在钩子收口时统一追加）；沿用 `commit_round` 与同作用域工具提案同批提交；`set_data` / `write_foundation` 经 `_apply_ops` → StateStore 公开写口落盘（layer 进 snapshot/restore）；原模块无 `append_event` 写入，未新增 event_log 写口 |
| 开关 / 边界 | 默认开关仍 0；只迁移 `player_imprint.on_round_end`；不迁移 on_player_input / 其他钩子 / 工具；不新增 op；不跑 50；不打包；目标树仅申报文件、无 logs/saves/pyc |
| 测试 | 新增 `tests/test_player_imprint_hook_two_phase.py`（T01–T08：开关 0 / 开关 1 无作用域 / 开关 1 有作用域但直接调用（无 builder）/ 旧假 AI 旧路径；钩子提案不落盘、同作用域提交 imprint log + counter + 高重要性 foundation + trace event；回滚（生成期 / 提交后 restore）；读己写（连续钩子 counter 1→2、log 累积）；system_record（草稿为空仍提交）；owner（enforce=1 + audit 无 violation）；seen 去重 / importance / aging / 地基痕迹保留；静态断言与卫生）；`tests/_proposal_tools.py` 的 `EXPECTED_HOOK_TOOLS` 加入 `hook__player_imprint__on_round_end`（ROUND1 不加：无捕获/老化时不产提案）；全量 167/167（逐文件 `python -X utf8 -B`，每文件后清运行期 logs/saves 与 pyc/__pycache__） |
| 回滚点 | 上一版本 |
| 未决 | 其他模块 `on_round_end` 与 S4 `pre_persist` / `on_player_input` / S5 deferred 仍直接写；不宣称 S4/S5 全量两阶段化；player_imprint 提案仅在提案作用域内生效，作用域外仍走旧直写；原有 `tests/test_player_imprint_two_phase.py` P08 静态断言通过 `_hook_proposal` 间接访问保持通过（未改该文件） |

## 结构化提取钩子迁移


| 项 | 状态 |
|---|---|
| 钩子迁移 | `coc/structured_extraction.py::on_round_end` 经 `_hook_proposal` 取 builder（旧假 AI 无访问口 → None）：有 builder 时 `_count_references`（temp 读己写）、`_try_upgrade`（temp/conflicts/contents 读取与写、`create_entity` / `add_tag` / `append_event` / `_record_appearance`）、最近交流轮 `npc_location` 读写、临时记忆 TTL 清除、`npc_mentions` 读写、世界级实体 `foundation` 写入只经 builder，不碰已提交 StateStore；无 builder / 开关 0 / 无作用域时旧直接路径逐字保留（`ctx.state` 直接读写、`ctx.state.write_foundation(..., source=self.name)`） |
| 保留语义 | 意图路由门控（仅 meta 跳过待确认/内容处理 + trace skipped）、TTL 过期清除（`temp_ttl_rounds=40` + expire trace）、待确认引用计数与升级阈值（`upgrade_references=2`）、同名冲突（status=conflict / conflicts 账本 / 总线广播 / 非 KP_READONLY 隐藏指令 / conflict trace）、硬性提取补登记与 NPC 提前登记隐藏指令、名称一致性审计（`_names_this_round` + audit trace）、`on_player_input`（route 记录 / 隐藏指令 / 档案注入）不改；升级事件 detail 提案态用登记名，不把临时 ID 写入已提交事件账本 |
| 证据 / 提交 | 钩子提案证据为程序侧 `system_record`（game_loop 在钩子收口时统一追加；record_id=proposal.intent_id、record_tool=hook__structured_extraction__on_round_end）；沿用 `commit_round` 与同作用域工具提案同批提交；`set_data` / `create_entity` / `add_tag` / `append_event` / `write_foundation` 经 `_apply_ops` → StateStore 公开写口落盘，提交后 `tmp:` 不残留 |
| 开关 / 边界 | 默认开关仍 0；只迁移 `structured_extraction.on_round_end`；不迁移 `on_player_input` / 其他钩子 / 工具；不新增 op；不跑 50；不打包；目标树仅申报文件、无 logs/saves/pyc |
| 测试 | 新增 `tests/test_structured_extraction_hook_two_phase.py`（T01–T08，51/51：开关 0 / 开关 1 无作用域 / 直接调用无 builder / 旧假 AI 旧路径；钩子提案不落盘、同作用域提交 extraction temp + contents + npc_location + entity + foundation + event；读己写（连续两次钩子 refs 0→1→2 触发升级）；回滚（生成期 / 提交后 restore）；system_record（草稿为空仍提交）；owner（enforce=1 + audit 无 violation）；升级 / 冲突 / TTL / 提示 / 名称审计；静态断言与卫生）；`tests/_proposal_tools.py` 的 `EXPECTED_HOOK_TOOLS` 加入 `hook__structured_extraction__on_round_end`（ROUND1 不加：第 1 轮无待确认/无写入时不产提案）；全量 168/168（逐文件 `python -X utf8 -B`，每文件后清运行期 logs/saves 与 pyc/__pycache__） |
| 回滚点 | 上一版本 |
| 未决 | 其他模块 `on_round_end`（若仍有）与 S4 `pre_persist` / `on_player_input` / S5 deferred 仍直接写；不宣称 S4/S5 全量两阶段化；structured_extraction 的提案仅在提案作用域内生效，作用域外仍走旧直写；`_try_upgrade` 提案态事件 detail 为 `temp_id → 登记名`（不嵌入临时 ID） |

## on_player_input 钩子通道与 chaos_seed 迁移


| 项 | 状态 |
|---|---|
| game_loop 绑定 | `engine/game_loop.py::_run_player_input_hooks`：每个模块 `on_player_input` 执行期间绑定 hook `ProposalBuilder`（`gateway.begin_hook_proposal(module, hook="on_player_input")` → `tool_proposal.bind_builder` → `await bus.run_hook_async`）；钩子结束后仅当 builder 有 ops 才 `add_system_record()` + `gateway.finish_hook_proposal`；开关 0 / 无作用域 / 无 open scope → builder 为 None，旧路径逐字不变。只改 `on_player_input` 路径；`on_round_end` 执行器、`pre_inject` / `pre_persist` 不动 |
| chaos_seed 迁移 | `coc/chaos_seed.py::on_player_input`：有 builder 时 `chaos.current` 读取（`builder.get_data("chaos", "current", None)`）与写入（`builder.set_data("chaos", "current", cur)`）只经 builder；偏离分支的 `undercurrent.pressure` 读取也走 builder（读己写）；无 builder / 开关 0 / 无作用域时旧直接路径保留（`ctx.state.get_data` / `ctx.state.set_data(..., source=self.name)`） |
| 保留语义 | 偏离概率（`TUNABLE["chaos_seed"]["deviation_probability"]`）、种子/倾向/范围字段、暗流压力提示句（`render_chaos_pressure_line`）、倾向隐藏指令（priority=4）、偏离隐藏指令（priority=2）、`deviate` trace 全部保留；`on_register` / `on_new_session` 不改 |
| 证据 / 提交 | 钩子提案证据为程序侧 `system_record`（game_loop 在钩子收口时统一追加；record_id=proposal.intent_id、record_tool=`hook__chaos_seed__on_player_input`）；沿用 `commit_round` 与同作用域工具提案同批提交；`set_data` 经 `_apply_ops` → StateStore 公开写口落盘，回执 writer/actor 归 `chaos_seed` |
| 开关 / 边界 | 默认开关仍 0；只迁移 `chaos_seed.on_player_input`；不迁移其他 `on_player_input` / `pre_persist` / 其他钩子；不新增 op / 工具 / schema；不跑 50；不打包；目标树仅申报文件、无 logs/saves/pyc |
| 测试 | 新增 `tests/test_on_player_input_hook_two_phase.py`（P01–P08，35/35：开关 0 / 开关 1 无作用域 / 开关 1 有作用域但直接调用无 builder；钩子提案不落盘、同作用域提交 `chaos.current`；读己写；回滚（生成期 / 提交后 restore）；system_record（草稿为空仍提交）；owner（ENFORCE=1 + audit 无 violation）；偏离概率 / 暗流压力 / 隐藏指令 / trace；静态断言与卫生）；`tests/_proposal_tools.py` 新增 `ROUND1_PLAYER_INPUT_HOOK_TOOLS`（含 `hook__chaos_seed__on_player_input`）；`tests/test_tool_two_phase.py` 整机断言按 `ROUND1_HOOK_TOOLS + ROUND1_PLAYER_INPUT_HOOK_TOOLS` 清单（73/73）；全量 **169/169**（逐文件 `python -X utf8 -B`，每文件后清运行期 logs/saves 与 pyc/__pycache__） |
| 回滚点 | 上一版本 |
| 未决 | 其他 `on_player_input` 钩子仍直接写（未迁移）；在提案未提交前，它们直接读 `chaos.current` 仍看到已提交基线（本支不宣称全量 `on_player_input` 两阶段化）；`pre_persist` / 其他 `on_round_end` / S5 deferred 仍直接写；既有 `tests/test_hook_proposal_channel.py` 的 H08 文案仍称钩子 builder 只覆盖 `on_round_end`（该文件不在本次申报范围，未改），本支通道由新测试覆盖 |

## 离谱行为检定钩子迁移


| 项 | 状态 |
|---|---|
| 钩子迁移 | `coc/absurdity_check.py::on_player_input`：有 builder 时 `wildcard.current` / `chaos.current` / `world_foundation.module_config` 读取（`builder.get_data(...)`）、`set_data`（`builder.set_data("wildcard", "current", cur)`）与 `append_event`（`builder.append_event("离谱行为", "KP", "程序裁定", ...)`）只经 builder（读己写），不碰已提交 StateStore；无 builder / 开关 0 / 无作用域 / 直接调用无 builder 时旧直接路径保留（`ctx.state.get_data` / `ctx.state.set_data(..., source=self.name)` / `ctx.state.append_event(...)`）；`on_register` 不改 |
| 保留语义 | 关键词触发（`TUNABLE["absurdity_check"]["keywords"]`；未命中只写 `wildcard.current` 的 triggered/round/allowed 并早退，无事件 / 隐藏指令 / trace）、放行概率（基础 × 混沌偏离联动 × 基调联动，`max_probability` 封顶）、`wildcard.current` 原字段保留（triggered/round/allowed 就地更新）、放行 / 婉拒隐藏指令（priority=3）、`离谱行为 / KP / 程序裁定` 事件、`ruled` trace（含 `p=...`）全部保留；混沌与基调读取同样走 builder 读己写 |
| 证据 / 提交 | 钩子提案证据为程序侧 `system_record`（game_loop 在钩子收口时统一追加；record_id=proposal.intent_id、record_tool=`hook__absurdity_check__on_player_input`）；沿用 `commit_round` 与同作用域工具提案同批提交；`set_data` 经 `_apply_ops` → StateStore 公开写口落盘，`append_event` 经同一 ops 应用追加事件，回执 writer/actor 归 `absurdity_check` |
| 开关 / 边界 | 默认开关仍 0；只迁移 `absurdity_check.on_player_input`；不迁移其他 `on_player_input` / `pre_persist` / 其他钩子；不新增 op / 工具 / schema；不跑 50；不打包；目标树仅申报文件、无 logs/saves/pyc |
| 测试 | 新增 `tests/test_absurdity_player_input_two_phase.py`（P01–P08，36/36：开关 0 / 开关 1 无作用域 / 开关 1 直接调用无 builder；钩子提案不落盘、同作用域提交 `wildcard.current` + `离谱行为` 事件；读己写（wildcard/chaos/tone 三处前序提案）；回滚（生成期 / 提交后 restore）；system_record（草稿为空仍提交）；owner（enforce=1 + audit 无 violation，wildcard/event_log 归 absurdity_check）；关键词未命中 / 基础概率 / 混沌联动 / 基调联动 / 上限封顶 / 隐藏指令 / trace；静态断言与卫生）；`tests/_proposal_tools.py` 的 `ROUND1_PLAYER_INPUT_HOOK_TOOLS` 加入 `hook__absurdity_check__on_player_input`；`tests/test_tool_two_phase.py` 整机断言按清单提交 9 个提案（73/73）；全量 **170/170**（逐文件 `python -X utf8 -B`，每文件后清运行期 logs/saves 与 pyc/__pycache__） |
| 回滚点 | 上一版本 |
| 未决 | 其他 `on_player_input` 钩子（wild_reversal 等）仍直接写（未迁移）；在提案未提交前，它们直接读 `wildcard.current` 仍看到已提交基线（本支不宣称全量 `on_player_input` 两阶段化）；`pre_persist` / 其他 `on_round_end` / S5 deferred 仍直接写；`on_register` 保持原样（仍 `register_type` 直写） |

## 玩家状态感知钩子迁移


| 项 | 状态 |
|---|---|
| 钩子迁移 | `coc/player_state_awareness.py::on_player_input`：有 builder 时 `player_state.current` 读取（`builder.get_data("player_state", "current", {})`）与三处写入（PC rest / PL fatigue / 主路径，`builder.set_data("player_state", "current", st)`）只经 builder，不碰已提交 StateStore；无 builder / 开关 0 / 无作用域 / 直接调用无 builder 时旧直接路径逐字保留（`ctx.state.get_data` / `ctx.state.set_data(..., source=self.name)`）；`on_register` 不改 |
| 保留语义 | PC rest（`fatigue=False` + priority=4 隐藏指令 + 提前返回）、PL fatigue（`fatigue=True` + priority=1 隐藏指令 + `fatigue` trace + 提前返回）、重复输入分流阈值（`repeat_hint_threshold` 信息缺口提示 + `repeat` trace / `delinquent_threshold` 刁民确认提示）、连续短输入投入度（`short_streak_threshold`）、即兴倾向（`improv_words`）与对应隐藏指令全部保留；默认状态字段 `last_input/repeat_count/short_streak/fatigue/improv` 不变 |
| 证据 / 提交 | 钩子提案证据为程序侧 `system_record`（game_loop 在钩子收口时统一追加；record_id=proposal.intent_id、record_tool=`hook__player_state_awareness__on_player_input`）；沿用 `commit_round` 与同作用域工具提案同批提交；`set_data` 经 `_apply_ops` → StateStore 公开写口落盘，回执 writer/actor 归 `player_state_awareness` |
| 开关 / 边界 | 默认开关仍 0；只迁移 `player_state_awareness.on_player_input`；不迁移其他 `on_player_input` / `pre_persist` / 其他钩子；不新增 op / 工具 / schema；不跑 50；不打包；目标树仅申报文件、无 logs/saves/pyc |
| 测试 | 新增 `tests/test_player_state_awareness_hook_two_phase.py`（P01–P08，37/37：开关 0 / 开关 1 无作用域 / 开关 1 直接调用无 builder；钩子提案不落盘、同作用域提交 `player_state.current`；读己写（前序提案字段 short_streak 2→3、fatigue→False、marker 保留）；回滚（生成期 / 提交后 restore）；system_record（草稿为空仍提交）；owner（enforce=1 + audit 无 violation，player_state 归 player_state_awareness）；PC rest / PL fatigue 提前返回 / 重复 2/3 阈值 / 短输入 / 即兴 / 隐藏指令 / trace；静态断言与卫生）；`tests/_proposal_tools.py` 的 `ROUND1_PLAYER_INPUT_HOOK_TOOLS` 加入 `hook__player_state_awareness__on_player_input`；`tests/test_tool_two_phase.py` 整机断言按清单提交 10 个提案（73/73）；全量 **171/171**（逐文件 `python -X utf8 -B`，每文件后清运行期 logs/saves 与 pyc/__pycache__） |
| 回滚点 | 上一版本 |
| 未决 | 其他 `on_player_input` 钩子（wild_reversal 等）仍直接写（未迁移）；在提案未提交前，它们直接读 `player_state.current` 仍看到已提交基线（本支不宣称全量 `on_player_input` 两阶段化）；`pre_persist` / 其他 `on_round_end` / S5 deferred 仍直接写；`on_register` 保持原样（仍 `register_type` 直写） |

## 威胁评估钩子迁移


| 项 | 状态 |
|---|---|
| 钩子迁移 | `coc/threat_rhythm.py::on_player_input`：有 builder 时 `player_state.current` / `undercurrent.pressure` 读取（`builder.get_data`）、PC 实体与危险源 tag 读取（`builder.list_entities` / `builder.get_tags`）、`threat.level` 读取（`builder.get_data("threat", "level", -1)`）与两处写入（疲惫让位 / 主路径，`builder.set_data("threat", "level", ...)`）只经 builder（读己写），不碰已提交 StateStore；无 builder / 开关 0 / 无作用域 / 直接调用无 builder 时旧直接路径逐字保留（`ctx.state.get_data` / `list_entities` / `entities_with_tag` / `set_data(..., source=self.name)`）；`on_register` 不改 |
| 保留语义 | PL 疲惫让位（priority=1 隐藏指令、level=0、提前返回）、压力阈值 `pressure_level`、PC HP/SAN 低比例 `low_ratio`（两者同时低只 +1）、危险源 tag +1、等级封顶 3、等级>0 才注入（priority=3、`render_threat_level`）、等级变化才 trace（`level`，含前序提案读己写）、等级未变仍注入但不 trace 全部保留；`threat` 状态类型注册不变 |
| 证据 / 提交 | 钩子提案证据为程序侧 `system_record`（game_loop 在钩子收口时统一追加；record_id=proposal.intent_id、record_tool=`hook__threat_rhythm__on_player_input`）；沿用 `commit_round` 与同作用域工具/钩子提案同批提交；`set_data` 经 `_apply_ops` → StateStore 公开写口落盘，回执 writer/actor 归 `threat_rhythm` |
| 开关 / 边界 | 默认开关仍 0；只迁移 `threat_rhythm.on_player_input`；不迁移其他 `on_player_input` / `pre_persist` / 其他钩子 / 工具；不新增 op / 工具 / schema；不跑 50；不打包；目标树仅申报文件、无 logs/saves/pyc |
| 测试 | 新增 `tests/test_threat_rhythm_hook_two_phase.py`（P01–P08，40/40：开关 0 / 开关 1 无作用域 / 开关 1 直接调用无 builder；钩子提案不落盘、同作用域提交 `threat.level`；读己写（threat.level / player_state / undercurrent 三处前序提案）；回滚（生成期 / 提交后 restore）；system_record（草稿为空仍提交）；owner（enforce=1 + audit 无 violation，threat 归 threat_rhythm）；PL 疲惫让位 / 压力 / PC HP/SAN / 危险源 / 等级 / 注入 / trace；静态断言与卫生）；`tests/_proposal_tools.py` 的 `ROUND1_PLAYER_INPUT_HOOK_TOOLS` 加入 `hook__threat_rhythm__on_player_input`；全量 **172/172**（逐文件 `python -X utf8 -B`，每文件后清运行期 logs/saves 与 pyc/__pycache__） |
| 回滚点 | 上一版本 |
| 未决 | 其他 `on_player_input` 钩子仍直接写（未迁移）；在提案未提交前，它们直接读 `threat.level` / `player_state.current` 等仍看到已提交基线（本支不宣称全量 `on_player_input` 两阶段化）；`pre_persist` / 其他 `on_round_end` / S5 deferred 仍直接写；`on_register` 保持原样（仍 `register_type` 直写） |

## 野性反转 player_input 钩子迁移


| 项 | 状态 |
|---|---|
| 钩子迁移 | `coc/wild_reversal.py::on_player_input`：有 builder 时 `wildcard.current` / `world_foundation.module_config` 读取（`builder.get_data`）、`builder.set_data("wildcard", "current", cur)` 与 `builder.append_event("野性反转", "KP", "触发反转", ...)` 只经 builder（读己写），不碰已提交 StateStore；无 builder / 开关 0 / 无作用域 / 直接调用无 builder 时旧直接路径逐字保留（`ctx.state.get_data` / `set_data(..., source=self.name)` / `append_event`）；`on_round_end` 已迁移分支不改；`on_register` 不改 |
| 保留语义 | 互斥（本轮离谱已裁定 → mutual trace、不写）/ 停滞阈值 `stall_rounds` / 冷却 `cooldown_rounds` / 基调联动 `tone_chance` / 基础概率 `base_chance` / 隐藏指令（priority=3）/ reversal trace 全部保留；两路仅写入载体不同 |
| 证据 / 提交 | 钩子提案证据为程序侧 `system_record`（game_loop 在钩子收口时统一追加；record_id=proposal.intent_id、record_tool=`hook__wild_reversal__on_player_input`）；沿用 `commit_round` 与同作用域工具/钩子提案同批提交；`set_data` / `append_event` 经 `_apply_ops` → StateStore 公开写口落盘，回执 writer/actor 归 `wild_reversal` |
| 开关 / 边界 | 默认开关仍 0；只迁移 `wild_reversal.on_player_input`；不迁移其他 `on_player_input` / `pre_persist` / 其他钩子 / 工具；不新增 op / 工具 / schema；不跑 50；不打包；目标树仅申报文件、无 logs/saves/pyc |
| 测试 | 新增 `tests/test_wild_reversal_player_input_two_phase.py`（P01–P08，42/42：开关 0 / 开关 1 无作用域 / 开关 1 直接调用无 builder；钩子提案不落盘、同作用域提交 `wildcard.current` + 触发反转事件；读己写（wildcard / world_foundation.module_config / 冷却字段）；回滚（生成期 / 提交后 restore）；system_record（草稿为空仍提交）；owner（enforce=1 + audit 无 violation，wildcard/event_log 归 wild_reversal）；互斥 / 停滞 / 冷却 / 基调 / 概率 / 注入 / trace；静态断言与卫生）；第 1 轮停滞阈值未达、不产提案，`ROUND1_PLAYER_INPUT_HOOK_TOOLS` 不改；全量 **173/173**（逐文件 `python -X utf8 -B`，每文件后清运行期 logs/saves 与 pyc/__pycache__） |
| 回滚点 | 上一版本 |
| 未决 | 其他 `on_player_input` 钩子仍直接写（未迁移）；在提案未提交前，它们直接读 `wildcard.current` / `world_foundation.module_config` 仍看到已提交基线（本支不宣称全量 `on_player_input` 两阶段化）；其他钩子与 S5 deferred 仍直接写；`on_register` 保持原样（仍 `register_type` 直写） |

## 重大变故 player_input 钩子迁移


| 项 | 状态 |
|---|---|
| 钩子迁移 | `coc/major_event.py::on_player_input`：经 `_player_input_proposal` 取得 builder；有 builder 时 `major_event.current` / `undercurrent.pressure` 读取、`_burst`、`set_data`、`append_event` 与 PC 实体读取（`builder.list_entities`）只经 builder，不碰已提交 StateStore；无 builder / 开关 0 / 无作用域 / 直接调用无 builder / 旧假 AI 无访问口时旧直接路径保留（`ctx.state.get_data` / `set_data(..., source=self.name)` / `append_event` / `list_entities`） |
| 保留语义 | 状态机阶段推进（预兆 → 爆发 → 收束 → 冷却 → 无）、预兆轮数/暗流压力提前爆发、爆发持续、收束冷却、冷却到期、被动触发提示、隐藏指令（预兆/收束 priority=2、爆发 priority=1、被动 priority=2）、`event_burst` 总线广播（含 pc_id）、`settle` / `burst` / `passive` trace 全部保留；`on_register` / `gen__stage_major_event` handler 不改 |
| 证据 / 提交 | 钩子提案证据为程序侧 `system_record`（game_loop 在钩子收口时统一追加；record_id=proposal.intent_id、record_tool=`hook__major_event__on_player_input`）；沿用 `commit_round` 与同作用域工具/钩子提案同批提交；`set_data` / `append_event` 经 `_apply_ops` → StateStore 公开写口落盘 |
| 开关 / 边界 | 默认开关仍 0；只迁移 `major_event.on_player_input`；不迁移其他 `on_player_input` / `pre_persist` / 其他钩子 / 工具；不新增 op / 工具 / schema；不跑 50；不打包；目标树仅申报文件、无 logs/saves/pyc |
| 测试 | 新增 `tests/test_major_event_hook_two_phase.py`（P01–P08，40/40：开关 0 / 开关 1 无作用域 / 开关 1 直接调用无 builder；钩子提案不落盘、同作用域提交 `major_event.current` + 爆发事件；读己写（`major_event.current` / `undercurrent.pressure` 前序提案）；回滚（生成期 / 提交后 restore）；system_record（草稿为空仍提交）；owner（enforce=1 + audit 无 violation）；阶段/注入/bus route/trace；静态断言与卫生）；第 1 轮无阶段/压力不达阈值不产提案，`ROUND1_PLAYER_INPUT_HOOK_TOOLS` 不改；全量 **174/174**（逐文件 `python -X utf8 -B`，每文件后清运行期 logs/saves 与 pyc/__pycache__） |
| 回滚点 | 上一版本 |
| 未决 | 其他 `on_player_input` 钩子仍直接写（未迁移）；在提案未提交前，它们直接读 `major_event.current` / `undercurrent.pressure` 仍看到已提交基线（本支不宣称全量 `on_player_input` 两阶段化）；其他钩子与 S5 deferred 仍直接写；`on_register` 保持原样（仍 `register_type` 直写）；既有 `tests/test_major_event_two_phase.py` M08 静态断言通过 `_player_input_proposal` 间接访问保持通过（未改该文件） |

## 位移守卫钩子迁移


| 项 | 状态 |
|---|---|
| 写口补齐（restore_placement op） | `ProposalBuilder.restore_placement(entity_id, placement)` 只记录 op `{"op":"restore_placement","target","placement"}`，不碰已提交 `StateStore`；返回快照副本供调用方在提案态记录 `restored` / trace（最终落库以提交口回执为准）；不新增其他 op |
| 提交应用 | `_apply_ops` 支持 `restore_placement`：调 `coc.entity_model.restore_placement(state, target, placement, source=proposal.tool or "tool_proposal")` 公开写口（只恢复 `scene_id / parent_id / coord`；importance/owner 规则沿用 entity_model）；目标 `tmp:` 未解析拒绝 `temp_id_unresolved`；`placement` 非对象拒绝；回执 `writes` 记 `{"op":"restore_placement","target","placement"}`（落库后完整 placement）；提交异常整批 `snapshot/restore` 回滚、清回执、作用域回 open |
| 钩子迁移 | `coc/placement_guard.py::on_round_end` 经 `_hook_proposal`（`getattr(ctx.ai, "current_proposal_builder", None)`，旧假 AI 无访问口 → None）取 builder；有 builder 时 `_judge(ctx, builder)`：`_save_report` 的 rounds 读取（`builder.get_data("placement_guard", "rounds", [])`）与 rounds/last 写入（`builder.set_data`）只经 builder；`PLACEMENT_REPAIR_ENABLED=1` 时修复 `builder.restore_placement(eid, before)` 只经 builder；无 builder / 开关 0 / 无作用域 / 直接调用时旧路径逐字保留（直接 `ctx.state` 读写 + `entity_model.restore_placement(..., source=self.name)`） |
| 不改路径 | `check_pre_persist(ctx)` 仍 `return self._judge(ctx)`（pre_persist 主判不接 builder、直接写报告）；`placement_guard_hook` 不改；不迁移其他钩子 / 工具；`_ensure_type` 仍为幂等 schema 注册（非 rounds/last 报告数据；提交前确保类型已注册） |
| 保留语义 | 轮初基线（`on_player_input`）、已判段（`_judged` 同轮同坐标跳过不双报）、有非 echo `move_event` → 放行（零写入/零 trace）、echo 不算凭据、finding 文本（`describe_finding`）、默认 finding-only、修复开关开才恢复、trace（finding / `unexplained_move_repair` / `repair_error` / `report_error`）、`judge_count` 保留；修复后以当前实际坐标记账 |
| 证据 / 提交 | 钩子提案证据为程序侧 `system_record`（`game_loop` 在钩子收口时统一追加；record_id=proposal.intent_id、record_tool=`hook__placement_guard__on_round_end`）；沿用 `commit_round` 与同作用域工具提案同批提交；rounds/last 经 `_apply_ops` → `StateStore.set_data` 公开写口落盘，restore_placement 经 `entity_model.restore_placement` 公开写口落盘 |
| 开关 / 边界 | 默认开关仍 0；只迁移 `placement_guard.on_round_end` 并补 `restore_placement` 单一 op；不迁移 `pre_persist` / 其他钩子 / 工具；不新增其他 op / 工具 / schema；不跑 50；不打包；目标树仅申报文件、无 logs/saves/pyc |
| 测试 | 新增 `tests/test_placement_guard_hook_two_phase.py`（T01–T08：开关 0 / 开关 1 无作用域 / 直接调用无 builder / 旧假 AI 旧路径；钩子提案不落盘、同作用域提交 rounds+last；读己写（同轮两次 finding 追加 rounds）；修复开 restore_placement 只经 builder + 提交恢复坐标；回滚（生成期 / 提交后 restore）；system_record（草稿为空仍提交）；owner（enforce=1 + audit 无 violation，placement_guard / entity 归 placement_guard）；事件放行 / echo / 已判段 / 基线门 / 无变化；静态断言与卫生）；`tests/_proposal_tools.py` 的 `EXPECTED_HOOK_TOOLS` 加入 `hook__placement_guard__on_round_end`（ROUND1 不加：第 1 轮无未解释位移不产提案）；全量 175/175（逐文件 `python -X utf8 -B`，每文件后清运行期 logs/saves 与 pyc/__pycache__） |
| 回滚点 | 上一版本 |
| 未决 | 其他模块 `on_round_end` 与 S4 `pre_persist` / `on_player_input` / S5 deferred 仍直接写；不宣称 S4/S5 全量两阶段化；placement_guard 提案仅在提案作用域内生效，作用域外仍走旧直写；`check_pre_persist` 主判仍直接写报告（本次按要求不改；pre_persist 主判定由后续任务迁移，见下节）；修复在提交口失败时整批回滚（report 不落盘、坐标不改） |

## 位移守卫 pre_persist 主判定迁移


| 项 | 状态 |
|---|---|
| 钩子迁移 | `coc/placement_guard.py::placement_guard_hook`（pre_persist order 2.1）：在提案作用域内按需创建 hook builder（`ctx.gateway.begin_hook_proposal(module="placement_guard", hook="pre_persist")`），`tool_proposal.bind_builder(builder)` 绑定后调用 `mod.check_pre_persist(ctx, builder=builder)`；钩子结束后仅当 `builder.ops` 非空才 `builder.add_system_record()` + `ctx.gateway.finish_hook_proposal(builder)`；无 ops 不产提案、不登记。无 gateway 访问口 / 开关 0 / 无作用域 → builder 为 None，走旧直接路径；其他 `pre_persist` 钩子不改 |
| 主判定透传 | `PlacementGuard.check_pre_persist(ctx, builder=None)` → `return self._judge(ctx, builder)`；`_judge` 的 `_save_report` rounds/last 读取与写入、`PLACEMENT_REPAIR_ENABLED=1` 时的 `restore_placement` 只经 builder（不碰已提交 StateStore）；无 builder 旧直接路径逐字保留（直接 `ctx.state` 读写 + `entity_model.restore_placement(..., source=self.name)`） |
| 保留语义 | 轮初基线（`on_player_input`）、已判段（`_judged` 同轮同坐标跳过不双报）、有非 echo `move_event` → 放行（零写入/零 trace）、echo 不算凭据、finding 文本（`describe_finding`）、默认 finding-only、修复开关开才恢复、trace（finding / `unexplained_move_repair` / `repair_error` / `report_error`）、`judge_count` 保留；修复后以当前实际坐标记账；`on_round_end` 兜底分支与 `_hook_proposal` 不改 |
| 证据 / 提交 | 钩子提案证据为程序侧 `system_record`（由本钩子在有 ops 时追加；record_id=proposal.intent_id、record_tool=`hook__placement_guard__pre_persist`）；沿用 `commit_round` 与同轮工具提案同一作用域、同批提交；rounds/last 经 `_apply_ops` → `StateStore.set_data` 公开写口落盘，restore_placement 经 `entity_model.restore_placement` 公开写口落盘 |
| 开关 / 边界 | 默认开关仍 0；只迁移 `placement_guard` 的 `pre_persist` 主判定；不迁移其他 `pre_persist` 钩子 / 工具；不新增 op / 工具 / schema；不跑 50；不打包；目标树仅申报文件、无 logs/saves/pyc |
| 测试 | 新增 `tests/test_placement_guard_pre_persist_two_phase.py`（P01–P09，45/45：开关 0 / 开关 1 无作用域 / 开关 1 有作用域但直接调用（无 builder）/ 钩子 ctx 无 gateway 旧路径；pre_persist 钩子提案不落盘、同作用域提交 report rounds+last；读己写（同作用域第二次钩子 rounds 追加）；修复开 restore_placement 只经 builder + 提交恢复坐标 + finding/repair trace；回滚（生成期 / 提交后 restore）；system_record（草稿为空仍提交）；owner（enforce=1 + audit 无 violation，placement_guard / entity 归 placement_guard）；事件放行 / echo / 已判段 / 基线门 / 无变化；静态断言与卫生）；全量 176 个测试文件：**175/176 通过**，1 个未通过为既有静态断言过期（`tests/test_placement_guard_hook_two_phase.py` T08 仍断言“check_pre_persist / pre_persist 钩子不改（无 builder，仍 _judge(ctx)）”；该测试文件不在本次申报范围，未改）；逐文件 `python -X utf8 -B`，每文件后清运行期 logs/saves 与 pyc/__pycache__ |
| 回滚点 | 上一版本 |
| 未决 | 其他 `pre_persist` 钩子与 S4/S5 deferred 仍直接写，不宣称 S4 全量两阶段化；pre_persist 提案仅在提案作用域内生效，作用域外仍走旧直写；既有 `tests/test_placement_guard_hook_two_phase.py` 的 T08 旧静态断言（“pre_persist 钩子不改（无 builder）”）因本支迁移而过期，待后续测试断言同步任务更新 |

## EntityClaim pre_persist 报告环迁移（entity_claim.pre_persist）


| 项 | 状态 |
|---|---|
| 钩子迁移 | `coc/entity_claim.py::entity_claim_hook`（pre_persist order 2.1，即 entity_claim pre_persist报告环）：在提案作用域内按需创建 hook builder（`ctx.gateway.begin_hook_proposal(module="entity_claim", hook="pre_persist")`），`tool_proposal.bind_builder(builder)` 绑定后调用 `run_claim(..., builder=builder)`；钩子结束后仅当 `builder.ops` 非空才 `builder.add_system_record()` + `ctx.gateway.finish_hook_proposal(builder)`；无 ops 不产提案、不登记。无 gateway 访问口 / 开关 0（`ENTITY_CLAIM_ENABLED=0`）/ 无作用域 → builder 为 None，走旧直接路径；其他 `pre_persist` 钩子不改 |
| 报告环透传 | `run_claim(state, draft, round_no, llm=None, bus=None, save=True, builder=None)` 增加 builder，finally 调 `_save_report(state, report, builder=builder)`；`_save_report` 有 builder 时 rounds 读取（`builder.get_data("entity_claim", "rounds", [])`）与 rounds/last 写入（`builder.set_data`）只经 builder（读己写看到同作用域前序报告提案，不碰已提交 StateStore）；无 builder 旧直接路径逐字保留（`state.get_data` / `state.set_data(..., source=MODULE_NAME)`）；`last_report(state)` 外部只读面不改 |
| 保留语义 | 触发门（开关开 ∧ 非 OOC ∧ 正文非空且非 `//` 场外 ∧ round_no>0）、一次 LLM 调用（`stream_chat`，JSON 不通过不重发）、`parse_claims` / span/quote 逐字定位 / `resolve_entity` / `resolve_value_entity` / 去重 / 模态分流 / `classify_claim`、报告字段（claims / report_claims / dropped / counts / attributes / flags / rates / conflicts / coref / index_* / entries_*）、claim 统计与 `llm_calls` 镜像、trace（extract / warn）、LLM 超时/异常/坏 JSON/无 LLM 只落报告不抛不阻断（有序度）全部保留 |
| 证据 / 提交 | 钩子提案证据为程序侧 `system_record`（由本钩子在有 ops 时追加；record_id=proposal.intent_id、record_tool=`hook__entity_claim__pre_persist`）；沿用 `commit_round` 与同轮工具提案同一作用域、同批提交；rounds/last 经 `_apply_ops` → `StateStore.set_data` 公开写口落盘，owner 记在 `entity_claim` 名下 |
| 开关 / 边界 | 默认开关仍 0（`TOOL_TWO_PHASE_ENABLED` / `ENTITY_CLAIM_ENABLED`）；只迁移 `entity_claim_hook` 报告环；不迁移其他 `pre_persist` 钩子 / 工具；不新增 op / 工具 / schema；不改索引 / coref / 条目读取与 LLM 提示词；不跑 50；不打包；目标树仅申报文件、无 logs/saves/pyc |
| 测试 | 新增 `tests/test_entity_claim_pre_persist_two_phase.py`（E01–E08：开关 0 / 开关 1 无作用域 / 无 builder / 无 gateway 旧路径；pre_persist 钩子提案不落盘、同作用域提交 report rounds/last + 报告内容；读己写（同作用域连续两次钩子 rounds 追加）；回滚（生成期 / 提交后 restore）；system_record（草稿为空仍提交）；异常降级（LLM 异常 / 坏 JSON / 无 LLM / 空正文）；owner（enforce=1 + audit 无 violation，entity_claim 归 entity_claim）；静态断言与卫生）；全量 178/178（逐文件 `python -X utf8 -B`，每文件后清运行期 logs/saves 与 pyc/__pycache__） |
| 回滚点 | 上一版本 |
| 未决 | 其他 `pre_persist` 钩子与 S4/S5 deferred 仍直接写，不宣称 S4 全量两阶段化；entity_claim 报告仅在提案作用域内生效，作用域外仍走旧直写；位置真源 / fact_writeback / claim_to_entry 等下游读取已提交 `entity_claim.last`，提案未提交前看不到本轮新报告（本支只迁移报告环自身写入面） |

## Entity/Coref pre_persist 报告环迁移（entity_claim.pre_persist / entity_coref.pre_persist）


| 项 | 状态 |
|---|---|
| 钩子迁移 | `coc/entity_coref.py::entity_coref_hook`（pre_persist order 1.3，即 entity_coref pre_persist报告环）：在提案作用域内按需创建 hook builder（`ctx.gateway.begin_hook_proposal(module="entity_coref", hook="pre_persist")`），`tool_proposal.bind_builder(builder)` 绑定后调用 `run_coref(..., builder=builder)`；钩子结束后仅当 `builder.ops` 非空才 `builder.add_system_record()` + `ctx.gateway.finish_hook_proposal(builder)`；无 ops 不产提案、不登记。无 gateway 访问口 / 开关 0（`ENTITY_COREF_ENABLED=0`）/ 无作用域 → builder 为 None，走旧直接路径；其他 `pre_persist` 钩子不改 |
| 报告环透传 | `run_coref(state, player_input, draft, round_no=0, llm=None, bus=None, save=True, builder=None)` 增加 builder，finally 调 `_save_report(state, report, builder=builder)`；`_save_report` 有 builder 时 rounds 读取（`builder.get_data("entity_coref", "rounds", [])`）与 rounds/last 写入（`builder.set_data`）只经 builder（读己写看到同作用域前序报告提案，不碰已提交 StateStore）；无 builder 旧直接路径逐字保留（`state.get_data` / `state.set_data(..., source=MODULE_NAME)`）；`last_report(state)` 外部只读面不改 |
| 保留语义 | 触发门（开关开 ∧ 非 OOC ∧ 正文非空且非 `//` 场外 ∧ round_no>0）、一次 LLM 调用（`stream_chat`，JSON 不通过不重发）、实体索引读取（`build_entity_index`）、`parse_mentions` / span 定位重定位 / `validate_mention`（entity_id/alias_of/antecedent 校验）/ 去重 / 报告汇总（mentions / counts / flags / rates / alias / antecedent / entity_texts / multi_text_entities / bound_entity_ids / index_*）、`llm_calls` 镜像、trace（extract / warn）、LLM 超时/异常/坏 JSON/无 LLM/报告落盘失败只落报告不抛不阻断（有序度）全部保留 |
| 证据 / 提交 | 钩子提案证据为程序侧 `system_record`（由本钩子在有 ops 时追加；record_id=proposal.intent_id、record_tool=`hook__entity_coref__pre_persist`）；沿用 `commit_round` 与同轮工具提案同一作用域、同批提交；rounds/last 经 `_apply_ops` → `StateStore.set_data` 公开写口落盘，owner 记在 `entity_coref` 名下 |
| 开关 / 边界 | 默认开关仍 0（`TOOL_TWO_PHASE_ENABLED` / `ENTITY_COREF_ENABLED`）；只迁移 `entity_coref_hook` 报告环；不迁移其他 `pre_persist` 钩子 / 工具；不新增 op / 工具 / schema；不改 LLM 提示词 / 实体抽取 / 指代校验语义；不跑 50；不打包；目标树仅申报文件、无 logs/saves/pyc |
| 测试 | 新增 `tests/test_entity_coref_pre_persist_two_phase.py`（C01–C08：开关 0 / 开关 1 无作用域 / 无 builder / 无 gateway 旧路径；pre_persist 钩子提案不落盘、同作用域提交 report rounds/last + 报告内容；读己写（同作用域连续两次钩子 rounds 追加）；回滚（生成期 / 提交后 restore）；system_record（草稿为空仍提交）；异常降级（LLM 异常 / 坏 JSON / 无 LLM / 空正文）；owner（enforce=1 + audit 无 violation，entity_coref 归 entity_coref）；静态断言与卫生）；全量 179/179（逐文件 `python -X utf8 -B`，每文件后清运行期 logs/saves 与 pyc/__pycache__） |
| 回滚点 | 上一版本 |
| 未决 | 其他 `pre_persist` 钩子与 S4/S5 deferred 仍直接写，不宣称 S4 全量两阶段化；entity_coref 报告仅在提案作用域内生效，作用域外仍走旧直写；`entity_claim` 等下游在 `run_claim` 内经 `last_report(state)` 读取已提交 `entity_coref.last`，提案未提交前看不到本轮新报告（本支只迁移报告环自身写入面） |

## 一、现状（证据锚）

### 1.1 ToolIntent 生命周期

`engine/round_contract.py::ToolIntent` 是纯数据对象，状态为
`proposed / deferred / applied / rejected / expired`，字段含 `intent_id / tool / args /
session_id / round_no / origin / attempts / result`。

- `intent_id` 来自进程内 `itertools.count(1)`，不跨进程稳定，只用于本轮/本进程关联。
- `engine/tool_gateway.py::ToolGateway` 在 `execute()` 中创建并终结 intent：
  handler 返回无 `error` 且 `status` 不是 `rejected/failed/error` 时置
  `applied`；否则 `rejected`。**`applied` 目前只表示“handler 执行成功”，
  不表示“世界状态已提交”或“已有持久提交回执”。**
- `deferred` 只来自三个既定时序原因
  （`item_not_registered / item_not_in_scene / place_not_registered`），且只在
  `ENTITY_SCAN_ENABLED` 开态入队；`begin_round` / `close_round` 会把未结算项置
  `expired`；S5 `replay_deferred` 每项最多再执行一次，重放复用原 intent，不新建、
  不重复入队。

### 1.2 轮级事务

`engine/round_transaction.py::RoundStateTransaction` 在生成期工具循环开始前取一次
`StateStore.snapshot()`，成功落盘后 `commit()` 只丢弃快照；strict 冲突/暂存、明确
失败、异常、生成器提前关闭时 `rollback()` 恢复快照并保留
`typed_data["dice_check"]` 与 `strict_commit.draft`。

现状性质：

- 生成期工具成功路径**直接写同一个 StateStore**，后续工具/读取方立即看到；
- 回滚是整轮快照恢复，粒度是“整轮”，不是“单个工具调用/单个提案”；
- 回滚没有逐笔提交回执，也没有逐笔证据记录；`restore()` 会把 `_audit`
  一并恢复，被回滚写入的 StateStore 审计记录不保留（`bus.trace` 仍保留）；
- `transaction()` 不支持嵌套，因此没有用 `StateStore.transaction()` 包整段生成期，
  只用 snapshot/restore。

### 1.3 S4 / S5 / S6 的实际编排

`engine/game_loop.py` 当前顺序（`process_round`）：

1. 轮初：`gateway.begin_round`、strict `begin/drop_stale`、上下文装配；
2. 生成期工具循环：`gateway.execute` **即时直接写 StateStore**，同时
   `round_scope.set_text(round_text)` 把“当前已生成草稿”暴露给工具 handler；
3. strict 开启时：`_kp_reconcile_draft` 执行白名单对账工具（同样直接写），
   随后 `strict_commit.reconcile(state, raw_text, tool_log, ...)` 对账；
   `commit=False` 时立刻 `_round_txn.rollback()` 回滚本轮生成期写入，S4/S5 延后；
4. `round_guards` 守卫改写正文；`on_round_end`；
5. 允许提交时 `_run_commit_stage`：先 `pre_persist` 钩子（**S4：候选/事实写入**），
   再 `replay_deferred`（**S5：deferred 统一结算**；空正文则 `close_round` 过期），
   最后 drain outbox；
6. `_strict_finalize`（**S6：提交/暂存判定**）：`commit=True` 时 `note_commit` 并
   发整段 `delta commit`；`commit=False` 则 `request_check`，成功弹骰则 `stash`
   （正文不入 history），弹骰失败走 forced commit；非 strict 模式无此步；
7. 定稿归一（引号、重复兜底、裸 `//`、标记、内部字符剥离等，见
   `game_loop.py` 定稿段），然后写 history/display；
8. `close_round`、`_save_session` 成功后 `_round_txn.commit()`，发 `round_end/done`；
   任一失败/异常/生成器提前关闭时 `rollback()`。

说明：`S4/S5` 目前与生成期同处一个 `RoundStateTransaction` 的宽边界内，但**S4/S5
自身也是直接写**；strict 冲突先在步骤 3 回滚，forced commit 路径会在步骤 5 之后
补跑 `_run_commit_stage`（此时原 `_round_txn` 已失活，补跑写入不在这层快照保护内）。
`_strict_resume_round`（骰点后提交 draft）则走 `settle → _run_commit_stage → 保存`，
同样没有逐提案提交/回执语义。

### 1.4 直接写例外与证据现状

- **直接写例外**：生成期工具成功路径、对账轮白名单工具、`pre_persist` 钩子、
  S5 deferred 重放都直接改 `StateStore`。`docs/ARCHITECTURE.md` 已明确这是
  “尚未完成事务化迁移的明确例外”。
- **文本证据**：`engine/round_scope.py` 把“当前草稿”放进请求作用域，供
  `evidence_quote` 等做逐字存在性校验；`strict_commit.reconcile` 的写调用要求
  `reason` 是草稿规范化子串（`kp_reconcile.sanitize_calls`，不在草稿则丢弃并记
  `state_without_narrative`）；`change_hp` 的 `evidence` 也按草稿校验。
- **缺口**：校验对象是“工具执行时的草稿片段”，不是**最终定稿文本**；守卫改写、
  去重、归一、内部字符剥离之后，证据句可能已不存在或位置变化，但状态写入早已
  落库。`strict_commit.note_guard_delta` 只记录“对账看哪份/上屏看哪份”，不把
  证据重新绑定到终稿。
- **幂等现状**：没有提交回执；重复重放同一工具调用会再次走 handler；已执行成功的
  写入与“是否重复”只靠工具自身逻辑（如 HP 的 `injury_key`、物品校验）各自处理。

### 1.5 缺口清单

| # | 缺口 | 后果 |
|---|---|---|
| G1 | 工具调用成功 = 立即写状态 | 失败/冲突/改写后状态与最终文本不一致 |
| G2 | 无逐提案粒度 | 不能只提交/拒绝一笔，不能按依赖排序 |
| G3 | 无临时 ID / 读己写视图 | 生成期新建实体只能先落真实状态 |
| G4 | 证据绑定草稿而非终稿 | 守卫改写后证据失效仍已写入 |
| G5 | 无提交回执/幂等键 | 重放/重试可能重复写，无法证明“写了几次” |
| G6 | 回滚靠整轮快照 | 粗粒度、不保留被回滚写入的审计语义 |

## 二、目标与非目标

### 2.1 目标

1. **提案与提交分离**：生成期工具只产生“提案”，不改变已提交世界状态；只有 S6
   单一提交口、在提交判定允许时，才把通过校验的提案原子写入 StateStore 并留下
   逐提案 `CommitReceipt`。
2. **单一口径边界**：提案态对生成期读取可见（读己写），对已提交状态、其他会话、
   其他轮不可见；提交态才进入 StateStore/审计/存档。
3. **临时/真实 ID**：提案期内新建实体使用临时 ID，提交时映射为 StateStore 真实
   ID；临时 ID 不进入最终状态、存档或提示词；引用只在本轮本会话内有效。
4. **读己写与依赖**：生成期读取看到“已提交基线 + 本作用域内已产生的提案”；
   提案显式携带依赖并在提交时按依赖顺序应用，依赖失败则不半应用。
5. **最终文本证据**：状态变更提案与**最终定稿文本**的不可变修订/锚点绑定；
   无有效证据不写入；守卫改写后锚点失效/重解析可客观判定。
6. **提交 / 回滚 / 重放幂等**：提交全成或全不成；回滚丢弃提案且不改已提交状态；
   同幂等键重复提交返回原回执、不二次写入；同键异内容报冲突。
7. **渐进迁移**：用开关与按工具声明分批迁移，关态/未迁移工具行为逐字不变；
   不要求一次性重写所有工具和全部 `pre_persist` 钩子。
8. **不穿透盲 AI**：AI 面仍是现有工具名、参数与返回形态；不把
   “提案/提交/回执/临时 ID/两阶段”等系统内部词注入提示词或工具结果。

### 2.2 非目标

- 不做完整工具迁移、不移除所有直接写（迁移按里程碑推进，未迁移项是显式例外）。
- 不写运行时代码（本文只设计）；本次不跑 50、不打包、不产生 logs/saves/pyc。
- 不判断证据语义：程序只校验“引文逐字存在、锚点有效、结构合法”，不判断
  叙事上“该不该变”；判断权仍归 AI（分工原则 / AI 判断权保留）。
- 不自动改写叙事来迁就状态；不把程序对账升级成“程序裁剧情”。
- 不新增第二套 StateStore / 不换存储后端 / 不做分布式事务；跨进程幂等以
  “回执随会话状态持久化”为目标，P1 只保证进程内。
- 不改提示词、不改既有工具 schema（迁移阶段需要给工具补证据参数时另立任务，
  并在迁移工具范围内说明）。
- 不把 `examples/narrative_kernel/` 直接接入生产；生产模块独立实现，`engine/`
  不 import `coc/`，也不把示例当运行时依赖。

## 三、协议对象与提案态 → 提交态边界

### 3.1 对象（拟新增）

放在新模块 `engine/tool_proposal.py`（纯数据 + 作用域/账本；不 import `coc/`）。

| 对象 | 关键字段 | 说明 |
|---|---|---|
| `ToolProposal` | `proposal_id`、`intent_id`、`session_id`、`round_no`、`tool`、`writer`、`args`、`ops`（状态变更操作列表）、`evidence`（锚点/引文）、`deps`（依赖的 proposal_id）、`temp_ids`、`idempotency_key`、`status`、`reject_reason` | 一次工具调用产生的状态变更候选；`ops` 只描述客观写操作，不判断叙事 |
| `ProposalScope` | 作用域 token、`proposals[]`、`temp_map`、`temp_seq`、`view`（基线+已提案叠加视图） | 轮级/会话级临时账本；只活在内存/本轮；不直接写 StateStore |
| `EvidenceAnchor` | `anchor_id`、`kind`（narrative_quote/system_record）、`revision_id`、`quote`、`span`、`status`（active/stale/superseded）、`raw_quote`/`raw_span`、`record_id`/`record_tool` | narrative_quote 绑定到不可变文本修订（与 `NARRATIVE-COORDINATES` 的 TextAnchor 同形语义）；system_record 指向程序侧本次调用记录（不参与文本匹配） |
| `CommitReceipt` | `receipt_id`、`proposal_id`、`session_id`、`round_no`、`idempotency_key`、`writes`、`evidence`、`temp_to_real`、`actor`/`writer`、`protocol_version` | 已提交的证明；只对真正落库的提案生成 |
| `RoundCommitReport` | `round_no`、`committed[]`、`rejected[]`、`rolled_back`、`error` | 本轮提交汇总，供 trace/测试/审计读取；不写入提示词 |

提案状态（与 `ToolIntent` 分开，**不复用 `applied`**）：
`proposed → validated → committed`；或 `proposed → rejected`；或
`proposed → deferred`（等骰/等依赖）→ 之后 `committed/rejected/expired`。
`ToolIntent.status` 保持原语义（执行生命周期）；`applied` 只表示 handler 执行并
记录了提案，**不表示世界已提交**。`ToolIntent` 不改必填字段/现有序列化形状；
提案通过 `intent_id` 回指 intent，回执再回指 `proposal_id`。

### 3.2 边界规则（不变量）

1. **提案不写已提交状态**：`ProposalScope` 内的写只进作用域/叠加视图；已提交
   `StateStore`、存档、对外事件在提交前不变。
2. **读己写**：本作用域读取 = 已提交基线 + 本作用域已产生的提案（按调用顺序）；
   看不到其他会话/其他轮未提交提案；提交前的查询工具/事实投影若仍读基线，
   必须在迁移清单里显式标注，不得默默当作已读己写。
3. **无证据不写入**：改变持久状态（实体/字段/标签/事件/typed_data）的提案必须
   至少有一个在**最终文本修订**上有效的证据锚点。读取类/无副作用调用不需要证据。
   程序只做逐字存在性/锚点状态校验，不做语义判断。
4. **无半写**：单轮提交先整体校验，再整批应用；任一致命失败则恢复快照，
   不留下部分写入或部分回执；单个提案的客观校验失败只拒绝该提案（及其依赖者），
   不阻止无依赖提案提交，也不能算作“半写”。
5. **单一提交口**：世界状态只能经提交口（S6）从提案变为已提交；工具 handler
   不得直接改 StateStore（迁移后的工具）。提交口仍走 StateStore 公开方法。
6. **提交判定与状态提交分离**：`strict_commit`/守卫决定“本轮正文允不允许提交”，
   两阶段提交口决定“允许提交时，哪些状态提案落库”。前者为否（stash/冲突）时
   不执行任何提案提交；后者失败不反向改写正文（正文仍由既有 strict/守卫链路
   处置，程序只留 trace/拒绝记录）。
7. **AI 面不变**：工具名、参数、返回给 AI 的结果形状不改；内部“提案/回执/临时 ID”
   不进入提示词或工具结果的用户可见语义。
8. **开关法**：新增 `TOOL_TWO_PHASE_ENABLED`（缺省 0）与按工具声明
   `write_mode`（缺省 `direct`）；关态/未声明工具走逐字旧路径，删除调用点即退场。

### 3.3 一次工具调用的时序（目标）

```text
AI tool_call
  → ToolGateway.execute（schema 校验、权限/owner 检查，与现状一致）
      → 若工具 write_mode=="proposal" 且开关开：
           handler 通过作用域写口提交 ops（不碰已提交 StateStore）
           读取走作用域视图（基线 + 已提案）
           记录 ToolProposal（含证据引文、临时 ID、依赖、幂等键）
           返回给 AI 的 result 形状不变（乐观结果来自作用域视图）
      → 否则：逐字旧路径（直接写）
  → 生成期继续 → S2/S3 回检 → S4/S5（各自按阶段迁移）→ 最终文本定稿
  → S6：
       若提交判定不允许（strict stash/冲突）→ 丢弃作用域提案（无写入）
       若允许 → 校验证据锚点/临时 ID/依赖/幂等键 → 按序应用 → 回执
               → 写入会话存档（失败则恢复到提交前）
  → S7 history/display/snapshot
```

## 四、临时 ID / 真实 ID、读己写、工具依赖

### 4.1 ID 规则

- **真实 ID**：沿用 `StateStore.create_entity` 分配的全局唯一 ID（`ENTITY_ID_PREFIX`），
  只在提交时分配。提案期不调用真实分配；新建实体在作用域内先拿临时 ID。
- **临时 ID**：格式建议 `tmp:{scope_token}:{kind}:{seq}`（`scope_token` 由
  session/round 派生，进程内唯一即可；不写进最终状态/存档/提示词）。作用域关闭
  即作废；跨轮/跨会话引用临时 ID → `temp_id_unresolved` / `temp_id_scope_mismatch`
  拒绝，不自动新建、不猜。
- **提交映射**：提交时按提案顺序为每个新建临时实体调用一次真实创建，得到
  `temp_to_real` 映射，写入对应 `CommitReceipt`；同一临时 ID 在后续提案的 ops /
  args / 依赖中解析为真实 ID 后再应用。映射成功后临时 ID 不进入 StateStore。
- **幂等**：真实 ID 只在首次成功提交时分配一次；重复提交（同幂等键）返回原回执，
  不再次分配；提交失败回滚后不保留已分配真实 ID（快照恢复）。
- **AI 可见性**：AI 面尽量保持现有“名字/既有 ID 引用”方式；临时 ID 是程序内部
  句柄，不作为新概念要求 AI 理解。需要返回引用时只返回既有形态结果。

### 4.2 读己写

- 作用域视图实现 `view.get_entity / query / get_data` 等只读口径：先查作用域内
  已提案叠加，再回落到已提交 `StateStore`；创建实体的临时 ID 在视图内可读。
- **同轮顺序**：同一作用域内按工具调用顺序可见（后一个工具读到前一个工具已记录
  的提案）；同一工具调用内部读到自己的写入按该工具 ops 顺序。
- **隔离**：其他 session、其他轮次、已提交读者看不到未提交提案；文件/存档/
  `round_end.state` 不含未提交内容。
- **失败回滚**：作用域丢弃后，视图中的临时实体/字段随作用域消失；已提交状态无痕。
- **迁移注意**：`query_api`、`fact_sheet`、模块钩子等读取面在迁移前可能仍读基线；
  这些是显式缺口，迁移哪个工具就同时验证其读取路径，不把“已实现读己写”扩大到
  未迁移读取面。

### 4.3 工具依赖

- **依赖来源**：提案 ops/args 引用了本作用域临时 ID（含通过读己写读到的临时实体）；
  以及同一工具调用内按顺序的写入依赖。依赖是客观引用关系，不推断语义因果关系。
- **应用顺序**：提交时按依赖拓扑排序；无依赖冲突时保持原工具调用/提案顺序。
  循环依赖 → 整组拒绝（`dependency_cycle`），不静默取任意顺序。
- **失败传递**：若提案 A 被拒绝/校验失败，所有直接或间接依赖 A 的提案置
  `rejected`（`dependency_unmet`），不部分应用；与 A 无依赖的提案仍可提交。
- **跨轮/跨会话**：不允许依赖其他作用域的临时实体；对已提交真实 ID 的引用只是
  普通读取，不形成跨轮提案依赖。
- **deferred 重放**：S5 重放仍在同一轮的提案作用域内执行；重放时新产生的提案
  依赖前面已入作用域的提案，由依赖/幂等键保证不重复、不越序。

## 五、最终文本证据 / 锚点

### 5.1 修订与锚点

- **文本修订（TextRevision）**：每轮至少两个逻辑修订点——生成期草稿（工具执行时
  看到的那份）与**最终定稿文本**（所有守卫、归一、重复兜底、裸 `//` 清理、标记
  清理、内部字符剥离之后，实际进入 history/display/存档的那份）。修订不可变，
  可用 SHA-256 标识；不需要先落盘也能在内存中建立修订对象。
- **锚点（TextAnchor）**：`(revision_id, quote, span)`，满足
  `revision.text[start:end] == quote`；状态 `active / stale / superseded`。
  守卫改写产生新修订时，旧修订上的锚点置 `stale`（保留记录，不删除）。
- **提案证据**：提案记录 `raw_quote / raw_span / raw_revision_id`（工具执行时
  对草稿的引用）。S6 提交前用**最终修订**重新解析：引文逐字存在且位置可确定 →
  建立/复用 `active` 锚点；不存在 → 证据失效。多次出现时用原始位置/上下文择一，
  只做客观匹配，不做语义挑选；若无法客观确定则拒绝（不猜）。

### 5.2 校验时点

1. **提案时（工具循环内）**：若工具参数带 `evidence_quote` / `reason` / `evidence`，
   按现状用当前草稿做逐字子串校验；不通过立即拒绝该工具调用（AI 可在本轮重试），
   不产生提案。与现有 `evidence_not_in_text` / `state_without_narrative` 同口径。
2. **提交时（S6）**：对最终修订重新解析所有持久状态提案的证据。任一持久状态提案
   无有效 `active` 锚点 → 该提案不提交（`evidence_missing` / `evidence_stale`），
   记录拒绝原因，不发回执。**程序不因此改写正文**；正文是否提交仍由 strict/守卫
   的既有决定处理，已有的 `unreconciled` 观测口径保留。

### 5.3 证据来源分层

- `narrative_quote`：AI 叙事终稿中的逐字引文（生成期工具和后续可迁移的叙事侧
  提案）。
- `system_record`：程序产物（本次工具调用的 intent 记录：`record_id` = 提案
  `intent_id`，`record_tool` = 提案 `tool`）。用于程序侧写入；必须是可定位且与
  提案 tool/intent 匹配的系统记录锚点，不是“无证据”的放行口：缺失
 `evidence_record_missing`、错配 `evidence_record_mismatch`。 已实现
  最小层，当前 `gen__advance_time` / `gen__bond_event` / `gen__note_time_context`
  / `gen__note_location` / `gen__stage_major_event` /
  `gen__reveal_undercurrent` / `gen__update_npc_state` / `gen__register_clue` /
  `gen__log_imprint` / `coc__check` / `coc__san_check` / `trunk__add_possession` /
  `gen__acquire_item` / `trunk__change_hp`
  使用；不用于叙事事实。
- 无证据/锚点 `stale` 的持久写入一律拒绝；“观测标记（unreconciled）”不升级为
  证据，也不触发第二次结算。

## 六、提交 / 回滚 / 重放幂等

### 6.1 提交（S6 单一提交口）

`commit_round(scope, final_revision, decision)`（拟新增）：

1. 若 `decision` 不是允许提交（strict `commit=False` / stash / 本轮被取消）→
   不提交，丢弃/保留作用域（见 6.2），返回 `rolled_back`。
2. **整体校验（只读）**：本轮提案的 schema/权限/owner、证据锚点 active 且
   属于最终修订、临时 ID 可解析、依赖可满足、幂等键不与既有回执冲突、
   session/round 匹配。失败项转 `rejected`（依赖者连带拒绝）。
3. **应用**：按依赖顺序对已校验通过的提案调用 `StateStore` 公开写方法；写入时
   沿用原工具 `writer_scope`（保证 owner 审计记在工具/模块名下，而不是记成引擎）。
   每笔生成 `CommitReceipt`（含 writes/evidence/temp_to_real/幂等键）。
4. **持久化**：提交后的状态与回执随既有 `_save_session` 原子写入同一存档；
   存档失败 → 恢复到提交前快照，不保留任何回执/写入。
5. **审计/观测**：写 trace（提交/拒绝/回滚汇总）、receipt 可按既有审计口径读取；
   不把内部字段塞进玩家可见正文。

**原子性**：整批已接受提案的应用要么全部生效，要么全部不生效；应用阶段抛异常
即 `restore` 快照并清空回执，重试可重新提交。事务只用现有
`StateStore.snapshot()/restore()` 与公开写口，不引入第二套写入口。

### 6.2 回滚

- **生成期回滚**（strict 冲突/stash、明确失败、异常、生成器关闭）：直接丢弃
  `ProposalScope`，已提交状态从未被触碰；无需为提案做快照恢复（旧直写路径的
  `RoundStateTransaction` 仍保留到旧路径迁移完毕）。若已有迁移后的提案且 strict
  冲突进入等骰，draft 侧保留提案记录以便续轮提交（目标态；P1 不含骰点续轮持久化）。
- **提交期回滚**：应用或存档失败 → `StateStore.restore(snapshot)`，清空本轮回执，
  不改提案为已提交；重复调用 `rollback` 幂等（已不 active 则无操作）。
- **回滚边界**：回滚只撤销未提交提案；已成功提交并落盘的回执不因后续阶段改写而
  自动撤销；若后续描述与已提交事实冲突，按既有 strict/回检/冲突链处理，不静默
  覆盖账本。

### 6.3 幂等键与重放

- **幂等键**：与单次工具调用绑定，建议
  `sha256(session_id | round_no | call_seq | tool | canonical_json(args))`，
  其中 `call_seq` 是该轮内调用序号（由引擎记录，持久化到 draft/提案记录），
  重放、续轮、重试复用同一个键；不用进程内 `intent_id` 单独做键（会随进程重启
  变化）。
- **提交重复**：同键 + 同提案内容 → 返回原 `CommitReceipt`（不二次写入）；
  同键 + 不同内容 → 记 `idempotency_conflict`，不写入，整笔拒绝。
- **deferred 重放**：S5 `replay_deferred` 语义保持“每项最多一次”；重放在同一
  作用域进行，若该次调用此前已形成提案/已提交，则复用键不重复写入；重放失败
  只记 rejected，不再入队（不循环）。空正文 → 不提交、作用域过期。
- **跨进程**：目标态把回执/提案键随会话状态持久化（建议新增实验性 typed_data
  类型 `tool_commit`，由 `register_type` 注册，容量封顶、可按版本迁移）；P1
  只在内存/单进程测试幂等，不声称跨进程保证。
- **重试安全**：提交失败后无回执、快照已恢复 → 用同键重试只会成功一次；
  提交成功后存档失败按 6.2 回滚，不留下“有回执无状态”或“有状态无回执”。

## 七、与 `round_contract` / `tool_gateway` / `game_loop` 的关系

| 模块 | 沿用 | 新增 / 调整（后续实现） |
|---|---|---|
| `engine/round_contract.py` | `ToolIntent` 数据对象与五态生命周期、`deferred_record`、replay 复用 intent | 不改现有字段/状态/序列化；不把 `applied` 重新定义为已提交。提案由新模块回指 `intent_id`；如需可选关联字段，只做向后兼容追加 |
| `engine/tool_gateway.py` | 注册、schema 校验、执行、错误观察、intent 记账、deferred 队列与 S5 重放、`writer_of` | `execute` 内按工具声明的 `write_mode` 分派：提案模式在作用域写口执行并记录提案；网关不拥有提交判定，提交由 S6 提交口统一做。`replay_deferred` 复用同一作用域/键，不重复写 |
| `engine/game_loop.py` | 轮编排、`begin_round/close_round`、strict 对账、守卫、S4/S5 调用点、`_round_txn` 旧路径、保存顺序 | 轮初创建 `ProposalScope`；工具循环把作用域交给提案模式工具；定稿后（所有文本变换完成）在 S6 调用 `commit_round`；stash/冲突/异常丢弃作用域；保存成功后回执随状态落盘。S4/S5 迁移前仍走旧直写路径，但不得与已迁移工具对同一状态形成双写（按工具/状态类型边界切分） |
| `engine/round_transaction.py` | snapshot/restore、保留 `dice_check` / `strict_commit.draft`、幂等回滚 | 旧直写路径继续使用；提案提交口的原子性复用 snapshot/restore，不新增第二套事务层。迁移完成后旧路径可随迁移退场 |
| `coc/strict_commit.py` | 正文三态（draft/validate/commit/rollback）、`reconcile`、`note_guard_delta`、弹骰/stash/settle | 不改其协议与 provider 形状；两阶段只消费其提交判定。冲突轮不提交提案，续轮在 `settle` 后对最终修订重新验证并提交（目标态） |
| `docs/PROTOCOL.md §4` | 三态正文提交、`unreconciled` 只标记 | 明确补记“工具状态提交”与“正文提交”是两条边界；本文是其工具侧设计，不修改既有正文协议 |

**与 S4/S5/S6 的目标坐标**：

- S1 生成期：工具调用只产生提案；读己写；不落已提交状态。
- S4 `pre_persist`：目标态同样产出提案（或经统一作用域），在提交前可见；
  迁移期保留旧直写，但按状态类型划界，避免同一字段双写。
- S5 `replay_deferred`：在作用域内重放，提案进入同一轮提交批次；空正文不提交。
- S6：唯一状态提交口；在正文提交判定允许且**最终文本已冻结**后执行；回执与
  状态共同落盘。
- S7：history/display/snapshot 只消费已提交结果，不含未提交提案/临时 ID。

## 八、分期计划与最小第一片

### 8.1 分期

| 期 | 范围 | 退出条件 |
|---|---|---|
| **P1 最小第一片** | 契约与作用域内核、单工具纵向切片（测试探针工具）、提交/回滚/幂等/证据锚点、`TOOL_TWO_PHASE_ENABLED` 缺省 0 | 第 8.2 节验收全部通过；现有 132 项回归不变；目标树无运行时代码改动在本设计任务之外 |
| P2 首个真实工具族 | 以 `gen__declare_change` 为首个迁移对象（已有 `evidence_quote/cause/time`、单写族、不参与 HP/SAN 结算）；补读取面（读己写）与 strict 冲突/骰点续轮提案持久化 | 该工具关态逐字旧行为；开态提交/回滚/重放测试通过；不与 S4 双写 |
| P3 S4/S5 统一 | `pre_persist` 钩子与 S5 重放纳入提案作用域；扩展 `system_record` 证据；`commit_round` 覆盖生成期+S4+S5 全批 | 单轮所有状态写入经同一提交口；无混合双写 |
| P4 其余工具 | 按工具族迁移 HP/物品/实体/时间/位置等；逐工具补证据参数（另立约定）；无状态副作用的工具保留/声明例外 | 直接写例外清单清零或剩余项逐条声明理由；全量回归通过 |

**明确不在本文完成**：P1 之后的任何实现、真实工具的迁移、`pre_persist` 迁移、
提示词/工具 schema 改动、骰点续轮提案持久化、跨进程回执持久化。

> 实际已迁移生产工具为 `gen__bond_event`（首支，最小生产工具，验证真实模块 →
> 提案 → 提交/回滚链路）、`gen__advance_time`（第二支，验证 clock/event 的
> set_data+append_event 写口）、`gen__note_time_context`（时间切片 core 工具，
> 验证核心注册工具的 clock.now 单写口与 system_record 真实时序）与
> `gen__note_location`（位置切片 core 工具，验证 place 实体/别名读与
> clock.now.place 写只走 builder）与 `gen__stage_major_event`（重大变故申报，
> 验证 major_event 的 set_data+append_event 写口、状态机拒绝语义与
> on_player_input/_burst 旧路径不动）与 `gen__reveal_undercurrent`（暗流工具，
> 验证 undercurrent 的压力/线索板 builder 读取、pressure+event 写口、
> 压力不足拒绝语义与 on_round_end 旧路径不动），均见上；上表 P2 的 `gen__declare_change`
> 仍是后续候选，其余工具族按 P3/P4 推进。
> `time_flow.on_round_end` 与 `location_authority` / `pre_persist` 不在本轮范围。

### 8.2 最小第一片（P1）具体范围

**纳入**：

1. `engine/tool_proposal.py`（拟）：`ToolProposal` / `ProposalScope` / `EvidenceAnchor` /
   `CommitReceipt` / `RoundCommitReport` / 幂等键函数 / 作用域读写视图与提交口。
2. `engine/tool_gateway.py` / `engine/game_loop.py`（拟）：`write_mode` 声明与
   proposal 分派、轮初作用域创建/清理、S6 调用提交口、回滚清理；`TOOL_TWO_PHASE_ENABLED`
   缺省 0。
3. **测试探针工具**（仅测试注册，不进生产工具面）：支持“建临时实体 → 读己写 →
   写字段 → 带证据引文”的纵向切片，覆盖 P1 全部不变量。
4. 新测试 `tests/test_tool_two_phase.py`（拟），以及开关关态回归。

**不纳入（留给 P2+）**：

- 任何生产工具迁移（`gen__declare_change` 等仍走旧路径）；
- S4/S5 钩子与 `kp_reconcile` 提案化；
- strict 冲突/骰点续轮时的提案持久化与续轮提交；
- 真实工具补证据参数 / 工具 schema 变更；
- 跨进程回执存储、UI/前端事件改动、外部副作用工具的两阶段化。

**P1 验收线（可独立判定）**：

- 开关关：现有路径逐字不变，132 项回归通过；
- 开关开且仅探针工具声明 proposal 时：提案期 `StateStore` 无变化；读己写可见；
  最终文本证据有效才提交；提交后真实 ID 映射、状态与回执同时落盘（测试用
  snapshot/保存桩模拟）；无有效证据/跨轮临时 ID/依赖失败时对应提案不写；
- strict 判定不允许/异常/取消时提案丢弃，已提交状态不变；重复提交同键返回原
  回执且只写一次；同键异内容冲突且不写；
- 无 logs/saves/pyc 等派生文件进入目标树；
- 所有新行为有测试可复现，不依赖 50 轮评估。

## 九、测试矩阵（实现阶段执行）

| 编号 | 场景 | 输入/构造 | 期望 |
|---|---|---|---|
| T01 | 提案期隔离 | 探针工具在生成期写字段/建实体 | 已提交 `StateStore` 快照不变；仅作用域视图可见 |
| T02 | 读己写 | 同一作用域先建临时实体再查询 | 查询命中临时实体/新值；顺序可见 |
| T03 | 隔离边界 | 另开会话/下一轮读取 | 看不到未提交提案与临时 ID |
| T04 | 事实 ID 分配 | 提交含新建实体的提案 | 提交时只分配一次真实 ID；`temp_to_real` 入回执；临时 ID 不进状态 |
| T05 | 跨轮临时 ID | 下一轮引用上轮临时 ID | 拒绝 `temp_id_scope_mismatch/unresolved`；不自动新建 |
| T06 | 依赖顺序 | A 建实体，B 引用 A 的临时 ID | 提交按 A→B；B 的 ops 解析为真实 ID |
| T07 | 依赖失败 | A 校验失败，B 依赖 A | B 连带 `dependency_unmet`；无部分写入 |
| T08 | 循环依赖 | A↔B | 整组拒绝 `dependency_cycle`；不写 |
| T09 | 证据有效 | 提案引文在最终文本逐字存在 | 生成 active 锚点；提交成功并记入回执 |
| T10 | 证据缺失/陈旧 | 无证据；或守卫改写后引文消失 | 提案被拒绝（`evidence_missing/stale`）；无状态写入；正文不改写 |
| T11 | 证据重解析 | 守卫改写但引文仍在最终文本 | 以最终修订重新定位并建立锚点；旧锚点 stale |
| T12 | 提交原子性 | 应用第二个提案时注入异常/存档失败 | 恢复到提交前；无回执/无部分写入；可重试 |
| T13 | 回滚幂等 | strict `commit=False`/stash；重复调用回滚 | 作用域丢弃；已提交状态不变；重复回滚无操作 |
| T14 | 重放幂等 | S5 重放 deferred 工具；重复 submit 同键 | 只写一次；返回原回执；同键异内容报冲突 |
| T15 | 空正文/无提交 | 最终正文为空或 strict 不允许 | 提案不提交；deferred 过期；状态不变 |
| T16 | 开关法 | `TOOL_TWO_PHASE_ENABLED=0` 全量路径 | 与改前逐字一致；现有 132 项通过 |
| T17 | 盲 AI | 检查提示词、工具 schema、工具结果 | 无提案/提交/回执/临时 ID 等内部词；现有工具形态不变 |
| T18 | strict 冲突/续轮 | 冲突 stash → 骰点结算 → 续轮（P2+） | 提案不早提交；续轮对终稿重验后只提交一次；无重复写入 |
| T19 | owner 审计 | 提案工具以原 writer 提交 | 提交写入记在原工具/模块 owner 下；不误记引擎 |
| T20 | 目标树卫生 | 全量跑后检查 | 无新增 logs/saves/pyc；仅预期文件 |

**通用验收口径**：所有“期望”都能从 `StateStore` 快照、回执、trace 和测试日志
复算；不以叙事质量或主观观感判定；失败用例记录具体原因码，不改变正文语义。

## 十、未实现声明与风险

### 10.1 未实现

- 生产工具（含 `gen__declare_change`、`trunk__change_hp`、`gen__acquire_item` 等）
  仍是生成期直接写；P1 只新增测试探针工具；**例外**：`gen__bond_event`、
  `gen__advance_time`、`gen__note_time_context`、`gen__note_location`、
  `gen__stage_major_event` 与 `gen__reveal_undercurrent` 已声明提案模式
，其余工具未迁移；`major_event.on_player_input`
  / `_burst`、`time_flow.on_round_end`、`undercurrent.on_round_end`、
  `location_authority` 与 `pre_persist`
  仍直接写；
- S4 `pre_persist` 钩子、S5 deferred 重放、`kp_reconcile` 对账工具仍是直接写；
- 跨进程回执持久化（`tool_commit` typed_data）、骰点续轮提案持久化未实现；
  P1 的回执/幂等只在内存/单进程内保证；
- 迁移后的生产工具读取面（query_api/fact_sheet 等）尚未全量切到读己写视图；
- 跨轮提案、外部副作用工具的两阶段化未实现；
- 既有 `RoundStateTransaction` 仍是整轮快照回滚，不是工具级事务（P1 提交口
  复用 snapshot/restore，不新增第二套事务层）；
- `examples/narrative_kernel/` 只是实验性示例，**未接入**本引擎。

**P1 已实现部分**：`engine/tool_proposal.py` 的五个协议对象/幂等键/作用域读己写
视图/提交口/回滚；`ToolGateway` 的提案分派与提交/回滚清理；`game_loop` 的轮初
建作用域、S6 提交与 stash/异常/取消清理；`tests/test_tool_two_phase.py` 探针
纵向切片；`TOOL_TWO_PHASE_ENABLED` 缺省 0。

### 10.2 风险 / 需实现阶段验证的点

- **可见性切换**：S4 钩子、查询工具、事实投影在提案期是否必须看到生成期提案；
  若必须，读取面迁移范围会扩大（P3 重点）。
- **证据参数**：部分现有工具没有证据字段；迁移时补参数会改变 AI 可见 schema，
  需单独约定与回归，不能在本设计里默认放行。
- **双写边界**：P1–P2 新旧路径并存期间，必须按工具/状态类型划界，禁止同一字段
  同时被提案提交与旧直写覆盖。
- **跨进程幂等**：回执持久化格式与旧档兼容需在 P2+ 验证；P1 不声称跨进程保证。
- **外部副作用**：LLM 调用、通知、文件写、事件投递不在快照事务内；这类工具在
  迁移时需单独分类，不能假装可由 StateStore 回滚。
