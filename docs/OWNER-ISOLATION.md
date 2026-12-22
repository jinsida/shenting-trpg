# owner 硬隔离设计

> **状态：P1 已实现（只记录、不阻断，`STATE_OWNER_AUDIT` 缺省 0）；P2 已实现（写前硬校验，`STATE_OWNER_ENFORCE=1`）；P3 已实现（默认开启，`STATE_OWNER_ENFORCE` 缺省 1，保留显式 0 急停）；`STATE_OWNER_AUDIT` 仍缺省 0。**
> 现行审计事实：`StateStore` 的全部公开写面已接 `state_access` 审计（`set_data` 及
> `write_foundation` 值写入走原四键 `record_write`；其余写面走 `record_operation` 扩展记录），
> 只记录、不阻断，缺省 0 时零行为变化。
> 现行硬校验事实：`STATE_OWNER_ENFORCE=1`（P3 起缺省）已接**统一 owner 判定**
> （`engine/state_access.py::evaluate_write` / `enforce_write`）：engine 根（可写任意
> 类型）、模块只能写 `writes` 声明的类型（共声明均合法；核心类型声明即许可）、
> 控制面 `delete_entity` / `set_round` / `reset` / `restore` 仅 engine。越权在写前抛
> `OwnerViolation`，不落盘、不追加该次 owner 审计。显式 `STATE_OWNER_ENFORCE=0` 时行为
> 回退为关态；退役的声明式表仍为空、不复活、不再作为 enforce 判定源。

本文件的“写面 / writer 来源 / owner 映射”按当前源码清点；“迁移次序 / 测试矩阵”中
P1（全写面审计，只记录不阻断）、P2（写前硬校验）与 P3（默认开启）均已实现并有测试。

## 一、两个基本定义

- **writer（谁在写）**：当前进程内的执行归属，唯一来源是
  `engine/state_access.py::current_writer`（ContextVar）。读取时 `None`/空按 `engine` 计
  （与现有 `check_owner`、`record_write`、`check_write` 一致）。**不存在 "unknown" 写者**：
  没被标成模块的一切写入都记 `engine`。
- **owner（这块状态归谁）**：按对象/类型/操作定义的归属契约，由 `BaseModule.writes`
  声明经 `ModuleBus.register` → `state_access.register_module_writes` 形成
  `owner_table()`。写方法的 `source=` 参数只是调用方自报的标签，**不是** writer 证据，
  不能用于 owner 判定。

## 二、StateStore 写面清单（当前源码）

`engine/state_store.py` 的公开方法按“是否改变状态”逐项列出。读写外的只读方法
（`get_*` / `list_*` / `find_*` / `audit_tail` / `snapshot`）不列为写面；其中
`snapshot()` 返回深拷贝，本身不写，但被 `transaction()`、会话保存与
`RoundStateTransaction` 用作快照来源。

| # | 写面（公开方法） | 写入的内部字段/对象 | 现在过 owner 线？（P2，写前） | 现在记 `_audit`？ | 当前 writer 来源（正常调用） |
|---|---|---|---|---|---|
| 1 | `register_type` | `_types`、`_typed_data.setdefault(name, {})` | 是（类型级：engine 根 / 模块仅声明该类型） | 是（`register_type`） | 模块 `on_register` → 模块名；运行时经模块工具/引擎路径 → 模块名或 `engine` |
| 2 | `create_entity` | `_entities`、`_id_counters` | 是（core `entity`） | 是（`create_entity`） | 模块钩子/模块工具（如 entity 扫描、地点建立）；`new_game` 等引擎路径 → `engine`；测试无 scope → `engine` |
| 3 | `update_entity` | `_entities[eid].data[section]` | 是（core `entity`） | 是（`update_entity`） | 模块钩子/工具（按调用点）；引擎/trunk 工具路径 → `engine` |
| 4 | `set_entity_field` | `_entities[eid].data[顶层字段]` | 是（core `entity`） | 是（`set_entity_field`） | `coc/npc_pool*.py` 调用点：在 scope 内归调用模块，否则 `engine`；`source=` 不参与判定 |
| 5 | `delete_entity` | `_entities[eid]`、级联 `_tags`/`_tag_index` | 是（控制面 engine-only） | 是（`delete_entity`） | 当前无调用方（预留面）；将来按调用上下文 |
| 6 | `add_tag` | `_tags[eid]`、`_tag_index[tag]` | 是（core `tag`） | 是（`add_tag`） | 模块钩子（`on_message` / `on_round_end` 等）或模块工具；`source=` 不参与判定 |
| 7 | `reinforce_tag` | `_tags[eid][i].weight` | 是（core `tag`） | 是（`reinforce_tag`） | 模块钩子（如 `persona_silhouette`、`tag_settling`） |
| 8 | `remove_tag` | `_tags`、`_tag_index` | 是（core `tag`） | 是（`remove_tag`） | 当前无生产调用方（测试/预留面） |
| 9 | `append_event` | `_events`（追加） | 是（core `event_log`） | 是（`append_event`） | 模块钩子/模块工具（多个模块）；coc 工具函数/引擎路径 → 模块名或 `engine` |
| 10 | `set_data` | `_typed_data[type][key]` | **是**：落盘前 `enforce_write`（P2）+ P1 审计 `observe_write` | 是（`set_data`） | 模块钩子/模块工具 → 模块名；核心/coc/trunk 工具、引擎直接调用 → `engine` |
| 11 | `clear_data` | `_typed_data[type]` 整表清空 | 是（类型级 `clear_data`） | 是（`clear_data`） | `coc/npc_pool_store.py` 旧档清理调用点；按 scope 归模块或 `engine` |
| 12 | `write_foundation` | `set_data("world_foundation", ...)` + **直接写 `_foundation_layers[key]`** | 是：`write_foundation` 与 `set_data` 均在写前按 `world_foundation` 判定；layer 同此规则（不按 layer 拆分拒绝） | 值写入记 `set_data`；layer 记 `write_foundation` 扩展记录 | 模块钩子/模块工具（多个模块声明 `world_foundation`）；`new_game`/`mode_switch` → `engine` |
| 13 | `set_round` | `_round_no` | 是（控制面 engine-only） | **否** | 仅引擎轮次流程与测试；`engine` |
| 14 | `reset` | 清空实体/标签/事件/typed_data/审计/轮次等 | 是（控制面 engine-only） | 否 | `new_game`（引擎），`engine` |
| 15 | `restore` | 整体覆盖实体/标签/事件/typed_data/审计/轮次 | 是（控制面 engine-only） | 否 | 会话读档、`RoundStateTransaction.rollback`（引擎，writer_scope=engine），`engine` |
| 16 | `transaction`（`with`） | 进入取快照；正常退出追加 `transaction_commit` 审计；异常 `restore` 快照并追加 `transaction_rollback` | 事务本身不额外硬判；事务内各写面沿用原 writer 独立判定；commit/rollback 边界 writer 固定 engine（回滚内部 `restore` 经 engine scope 合法） | 是（commit/rollback 各一条） | 调用事务的模块工具/引擎工具/引擎路径；事务内各写面沿用原 writer，commit/rollback 边界审计固定 writer=engine |
| — | `_log_audit`（内部） | `_audit` | 否（由各写面写前校验保证） | — | 随各写面 |
| — | `_foundation_layers[key]`（`write_foundation` 内） | 地基 layer 侧表 | 是（随 `write_foundation` 写前判定） | 否（P1 以 `write_foundation` 扩展记录其 layer 字段） | 同 `write_foundation` |

补充事实：

- `StateStore` 不提供“删除事件”或“删除 typed_data 单键”的公开方法；事件日志只追加，
  清空只能走 `reset`/`restore`；typed_data 单键覆盖走 `set_data`，整表清空走 `clear_data`。
- `transaction()` 的 commit/rollback 也是写状态（`_audit` 与 `_in_transaction`），
  不能当成“无写面”漏掉；P2 下事务内越权写前拒绝并触发外层事务既有回滚。
- P1 已给全部公开写面接审计；P2 已给全部公开写面加写前硬校验（`STATE_OWNER_ENFORCE=1`）；
  P3 起 `STATE_OWNER_ENFORCE` 缺省为 1（默认硬校验），显式 0 为急停回退；
  `STATE_OWNER_AUDIT` 独立于 `STATE_OWNER_ENFORCE`。`write_foundation` 的 layer 侧表随
  `write_foundation` 写前按 `world_foundation` 判定；`delete_entity` / `set_round` /
  `reset` / `restore` 为控制面 engine-only。

## 三、当前 writer 来源

writer 只有四条合法来源，最终都落到 `state_access.current_writer`：

| 来源 | 设置点 | 写入期间 writer 值 | 覆盖范围 |
|---|---|---|---|
| ModuleBus 钩子派发 | `engine/module_bus.py::run_hook` / `run_hook_async` 内 `current_writer.set(module_name)`，`finally: reset` | 模块名 | 经总线派发的 `on_register` / `on_new_session` / `on_player_input` / `on_tool_result` / `on_round_end` / `pre_persist` 等钩子 |
| tool loop（主工具循环） | `engine/game_loop.py` 工具循环 `with state_access.writer_scope(self.gateway.writer_of(tc["name"]))` | 模块工具 → 模块名；其余 → `None`（按 `engine`） | 生成期工具调用 |
| tool loop（KP 对账/重放工具循环） | `engine/game_loop.py` 对账循环同样 `writer_scope(gateway.writer_of(name))` | 同上 | 对账/重放工具调用 |
| engine（直接调用） | 不设置 scope，`current_writer` 为 `None` | `engine` | `new_game`、读档 `restore`、轮次 `set_round`、轮末守卫、`coc/guards.py` 重写循环里直接 `gateway.execute`、`round_transaction`、除上述钩子/工具外的所有引擎路径 |
| （未标记） | 无 | `engine` | 任何没有经过前三条的写入一律按 `engine` 计，不是 unknown |

工具归属怎么来：

- `modules/base_module.py::AIPrimitives.register_tool` 给包装函数挂 `_state_owner = module_name`；
  `engine/tool_gateway.py::register_tool` / `register` 记入 `_tool_owners`；
  `writer_of(name)` 返回该模块名或 `None`。
- 显式归属：`game_loop` 对 `gen__note_time_context`、`gen__note_location` 调
  `set_tool_owner(..., "time_flow")`（由核心注册但语义属 `time_flow`）。
- `coc/`（如 `coc__*`）、`trunk__*` 与无标记的核心工具 → `writer_of` 返回 `None` → `engine`。

writer 归因缺口（硬隔离前必须先补或先定义，否则会记错 owner）：

1. **`ModuleBus.route` 派发 `on_message` 不设 writer**：若由模块 A 的钩子内 `ctx.send`
   触发 B 的 `on_message`，`on_message` 里写 state 会继承 A 的 `current_writer`（归 A），
   而不是 B；若由引擎直接 `route` 则归 `engine`。`coc/persona_silhouette.py::on_message`
   会写 `add_tag/reinforce_tag`，是实际受影响的写点。
2. **`enable_module` / `disable_module` 的 `on_enable` / `on_disable` 回调不设 writer**：
   目前没有观测到写 state 的实现，但协议上属于未覆盖的模块回调口。
3. **`coc/guards.py` 重写循环直接 `await ctx.gateway.execute(...)`**：没有 `writer_scope`，
   模块工具在这里执行时会被记成 `engine`（非模块工具本来就该是 `engine`）。
4. **测试/脚本直接调 `gateway.execute` 或直接调 `StateStore`**：没有 scope → `engine`；
   后续硬校验测试必须显式用 `writer_scope` 或总线钩子构造模块写者。
5. **`source=` 不可作为 writer**：全部写面都有 `source` 参数/默认 `"program"`/`"module"`，
   但它是调用方自报文本；owner 判定只看 writer + owner 表。

## 四、owner 映射

### 4.1 四类写者/归属视图

| 层次 | 归属键 | 当前来源 | 判定语义 |
|---|---|---|---|
| core / 控制面 | `engine` | 固定值 `state_access.CORE_OWNER` | 引擎核心与结构操作；模块不得越权 |
| core 状态类型 | 类型名（`CORE_STATE_TYPES`：`entity` / `tag` / `event_log` / `world_foundation`） | `owner_table()` 恒为 `engine` | 引擎恒合法；模块在 `writes` 显式声明该类型也算合法（“声明即许可”，不改 owner 字段）；未声明模块写即违规 |
| module 扩展类型（typed data） | 类型名（如 `clock`、`clue`、`entity_entry`、`extraction`） | `BaseModule.writes` → 首个声明者作为 owner 视图；`declared_owners()` 保留全部声明者 | engine 根：`engine` 恒合法写任意类型；模块只有声明该类型的算合法（共声明不是跨模块）；未声明/未注册类型保守归 `engine`（模块未声明写仍违规）；`engine` 写模块类型不改变 owner 字段与声明者集合 |
| entity / tag / event / 类型化数据的具体对象 | 对象名 + 操作 | 见 4.2 | 本轮沿用类型级规则，不新增每实体/每字段 owner 表 |

“所有权不是注册出来的”：`register_type` 只建 schema 和空表，**不产生 owner**；owner 只从
`BaseModule.writes` 来（`owner_table()` / `declared_owners()`）。这是现有 `state_access`
的既有语义，后续硬校验保持不变，避免出现“只注册不声明却合法”的旁路。

### 4.2 各对象 owner 映射（P2 已实现规则）

| 对象/写面 | owner | 合法写者（P2 实现规则） | 审计维度 | 说明 / 现存缺口 |
|---|---|---|---|---|
| 结构/会话控制：`set_round`、`reset`、`restore`、`delete_entity` | `engine` | 仅 `engine`（模块写即违规；不受任何 `writes` 声明放行） | op、target、writer | `delete_entity` 当前无调用方，先按引擎预留；`reset/restore` 是整库级写，必须限引擎；P2 已硬校验（`CONTROL_PLANE_OPS`） |
| 事务边界：`transaction` 的 commit/rollback | `engine` | 任意写者可开启事务；“事务内各写面”分别按各自规则判定；commit/rollback 本身只由引擎内部记账（审计 writer 固定 engine，回滚时引擎内部的 restore 同归 engine） | op、writer、内部写面汇总 | 事务回滚会恢复状态并丢弃期间审计；`_audit` 与 owner 审计缓冲不是同一份日志 |
| schema：`register_type` | `engine`（核心类型冻结） | `engine`（任意类型）或模块（仅当其 `writes` 声明该类型名；未声明/抢占他模块已声明类型名拒绝） | op、type、version、writer | P2 按统一类型级规则硬校验（`name` 作为类型名）；核心类型已存在时仍走原幂等/版本冻结校验，不因模块声明覆盖核心 |
| 实体：`create_entity` / `update_entity` / `set_entity_field` | core 类型 `entity` 的 owner 为 `engine` | `engine` 恒合法；模块仅当 `writes` 含 `"entity"` 时合法 | op、`eid`、section/field、writer | 现有声明者（如 `structured_extraction`、`location_authority`、`scene_graph`、`placement_guard`）合法；**每实体/每 section 字段 owner 不在本轮引入**，仅记审计维度供后续决定 |
| 标签：`add_tag` / `reinforce_tag` / `remove_tag` | core 类型 `tag` 的 owner 为 `engine` | `engine` 恒合法；模块仅当 `writes` 含 `"tag"` 时合法 | op、`eid`、tag、writer | 声明缺口已在 P1 补齐（`persona_silhouette`、`tag_settling`、`structured_extraction`、`contact_log` 等；见 `tests/test_owner_write_audit.py`）；P2 已按声明硬校验 |
| 事件日志：`append_event` | core 类型 `event_log` 的 owner 为 `engine` | `engine` 恒合法；模块仅当 `writes` 含 `"event_log"` 时合法（追加式日志不是模块自留地） | op、`actor`/`target`/`action`、writer | 声明缺口已在 P1 补齐（`check_trigger`、`clue_chain`、`absurdity_check`、`major_event` 等）；P2 已按声明硬校验。事件里的 `actor/target` 是叙事主体，不是 writer/owner |
| 世界地基值：`write_foundation` | core 类型 `world_foundation` 的 owner 为 `engine` | `engine` 恒合法；模块仅当 `writes` 含 `"world_foundation"` 时合法 | op、key、layer、writer | 值写入与 `layer` 侧表都在写前按 `world_foundation` 判定（P2）；`layer` 本身不单独作为拒绝维度（模块写默认 `layer="global"`） |
| 扩展类型化数据：`set_data` / `clear_data` | 模块类型 owner = 首个声明者；核心类型 `world_foundation` 为 `engine`；未声明/未注册归 `engine` | 复用 `check_owner` 的 engine 根规则：引擎合法写任意类型（含模块类型）；模块合法写已声明类型（核心类型须显式声明）；未声明模块写即违规 | op、type、key（`clear_data` 无 key）、writer、owner、role | `set_data` 写前经 `enforce_write` 硬校验（P2）且保持四键审计缓冲（`writer,state_type,owner,violation`，P1）；`clear_data` 写前经 `enforce_write` 且接 `record_operation` 审计；两者判定同源 |

### 4.3 与现有 `state_access` 的关系（逐项）

- **`owner_table()` / `build_owner_table()` / `register_module_writes()`**：本设计直接复用；
  `BaseModule.writes` 仍是唯一 owner 声明来源，`ModuleBus.register` 仍是唯一登记口。
  不新增第二张 owner 表，不恢复退役的 JSON 声明表。
- **`check_owner(state_type, writer)`**：类型级判定为 engine 根（核心类型 engine/声明即许可；
  模块类型 engine 或声明者；未声明归 engine；`engine` 写模块类型合法，且不改 owner 字段/声明者
  集合）。P1 审计与 P2 硬校验都经统一判定 `evaluate_write`（内部调用 `check_owner`；
  控制面 op 由 `CONTROL_PLANE_OPS` 强制 engine-only）；实体/标签/事件/地基按对应
  core 类型名传入（`entity`/`tag`/`event_log`/`world_foundation`）。
- **`evaluate_write` / `enforce_write`**：`evaluate_write` 是纯判定，`enforce_write` 是
  P2 写前硬校验入口：`ENFORCE=0` 直接返回 None（不读 owner 表、零行为变化）；`ENFORCE=1`
  越权抛 `OwnerViolation`（`record` 含 writer/state_type/owner/violation/op/target/role），
  不落盘、不追加该次 owner 审计。`record_operation` 与 `enforce_write` 共用同一判定函数。
  `delete_entity` / `set_round` / `reset` / `restore` 即使模块声明了相关类型也不放行（仅 engine）。
- **`writer_scope(writer)`**：保留为工具循环和测试的唯一临时 writer 设置口；补归因缺口时
  也只扩展“谁在 scope 内”的设置点，不改变写入值/异常语义。`writer_scope(None)` 明确等于
  `engine`。
- **`STATE_OWNER_AUDIT`**：现在是“仅 `set_data` 的四键审计缓冲”开关（`observe_write` →
  `record_write`）；轮末 `game_loop` 汇总 `trace("audit", "state_owner", ...)`。本设计把 P1
  的“全写面审计”挂在同一开关下，**保持 `set_data` 原有四键记录形状与语义不变**；其它写面
  用附加字段扩展记录（新增 `op` / `target` / `layer` 等），不破坏老回归。缺省仍 0。
- **`STATE_OWNER_ENFORCE`**：P2 已接入统一 owner 判定（`enforce_write`），不再走已退役的
  “地点族声明式表”；P3 起缺省为 1（默认全部公开写面写前硬校验），显式 0 为急停回退
  （关态零行为变化）。
  `STATE_OWNER_AUDIT` 可独立开启：`ENFORCE=0,AUDIT=1` 只记录不阻断；`ENFORCE=1,AUDIT=0`
  只拒绝不记审计；两者都 1 时合法写记审计、越权写拒绝且不追加该次审计。
- **声明式表退役**：`owner_declarations()` / `check_write()` / `ROLE_*` / `OwnerViolation` /
  `reset_declarations()` / `take_owner_log()` 原样保留，不改回读表；退役表不复活。
  P2 硬校验在写前执行（`set_data` 先 `enforce_write` 再 `observe_write`/赋值/`_log_audit`；
  其余写面同样先判后写），拒绝时状态、`_audit` 与该次 owner 审计均不产生。
- **审计生命周期**：`take_owner_audit()` 在 `game_loop` 每轮开始清空、轮末取走汇总；
  `_OWNER_LOG` 环形上限 500，仅退役表路径使用。owner 审计缓冲在 `StateStore` 之外，
  `snapshot()/restore()` 与 `transaction()` 回滚**不会**回滚它——后续实现需要显式决定
  审计是否随轮事务丢弃（当前仅按轮清空），这是已知边界，不在本轮修改。

## 五、迁移次序（审计 → opt-in 硬校验 → 默认）

> 总原则：先测量、后拒绝；每阶段可单独回退；P1/P2 缺省 0，P3 起 `ENFORCE` 缺省 1
> （`AUDIT` 仍缺省 0）。
> 极性沿用 `config._env_flag`：显式 `0` 为关，未设置走缺省，非法值按开启处理。

### P0（本轮）：只设计
- 产出本文件并在 `docs/ARCHITECTURE.md` 加入链接。
- 不改 `state_store.py` / `state_access.py` / `game_loop.py` / `coc/`；不跑 50；不打包。
- **不声称已硬隔离。**

### P1：全写面审计（只记录，不阻断；`STATE_OWNER_AUDIT=1`）——已实现
1. 扩展审计接线到第二至十六项写面（落盘前记录 `op` + 类型/对象键 + writer/owner/role/是否
   越权；`set_data` 原四键记录保持兼容）。
2. 修复/补齐 writer 归因缺口：`route/on_message` 的 writer 归属、`on_enable/on_disable`、
   `coc/guards.py` 直接 `gateway.execute`；若不修，审计结果只能按“可能的 writer”解读。
3. 用实际运行数据（多轮游戏 + 现有测试）统计：每个写面实际出现的 writer、owner、越权
   次数、`writes` 缺失项（尤其是 `contact_log` 的 `tag`、各模块的 `event_log`）。
4. 只修“声明缺口/误归因”或明确规则；不改变写入值、异常语义，缺省 0 时零行为变化。
5. **退出条件**：全部写面有审计记录；越权项逐条有解释（补声明 / 修 writer / 确认规则）；
   不把“存在越权记录”直接当成可开硬校验。

**P1 实测数据**
- 50 轮会话：owner 审计记录 1690 条（`set_data` 1166 /
  非 `set_data` 操作 524），越权记录 **222** 条。
- 222 条越权全部是 `set_data entity_entry`，writer=`engine`、owner=`structured_extraction`，
  覆盖 49/50 轮；其余 writer/类型无越权。
- 按 engine 根规则（engine 写模块类型合法）重判同一批记录：这 222 条改为
  `violation=False`，**entity_entry/engine 越权归零**（222 → 0）。
- 这是对同一批已录审计记录按新规则的**重判**，不是重跑 50 轮；按约定口径，P2 本批
  不跑 50 轮，验收以新测试与全量回归为准。

### P2：写前硬校验（`STATE_OWNER_ENFORCE=1`；P2 时默认仍 0）——已实现
1. **统一判定**：`state_access.evaluate_write` 供 P1 `record_operation` 与 P2
   `enforce_write` 共用；`enforce_write` 是统一硬校验入口（engine 根 / 模块 `writes`
   声明，共声明均合法 / 核心类型声明即许可 / 控制面 engine-only）；
   `ENFORCE=0` 直接返回（不读 owner 表、零行为变化）。
2. **全部公开写面写前调用**：`register_type`、`create_entity`、`update_entity`、
   `set_entity_field`、`delete_entity`、`add_tag`、`reinforce_tag`、`remove_tag`、
   `append_event`、`set_data`、`clear_data`、`write_foundation`、`set_round`、`reset`、
   `restore`。其中 `delete_entity` / `set_round` / `reset` / `restore` 是控制面
   （`CONTROL_PLANE_OPS`）：仅 `engine`，不因任何模块 `writes` 声明放行。
3. **拒绝语义**：越权在赋值 / `_log_audit` / `_foundation_layers` 写前抛
   `OwnerViolation`（`record` 含 op / 对象 / owner / writer），状态与 `_audit` 不落盘；
   **不追加该次 owner 审计**（即使 `STATE_OWNER_AUDIT=1`）。合法写在 `AUDIT=1` 时按
   P1 的四键 / 扩展记录形状记审计。
4. **AUDIT 可独立**：`ENFORCE=0,AUDIT=1` 只记录不阻断；`ENFORCE=1,AUDIT=0` 只拒绝不记
   审计；两者均 1 时合法写记审计、越权写拒绝且不追加该次审计。
5. **事务**：事务内各写面按各自的 `current_writer` 独立判定（事务不改变原 writer）；
   越权抛错触发外层事务既有回滚；commit/rollback 边界及回滚内部 `restore` 固定
   `writer=engine`（可合法通过控制面）；owner 审计缓冲仍不随快照回滚（已知边界）。
6. **`source=` 无效**：仅作日志标签，判定只看 `current_writer`；退役声明式表不复活、
   不再作为 enforce 判定源。
7. **测试**：`tests/test_owner_enforce.py` 覆盖 ENFORCE=0 回归、AUDIT 独立、engine 根、
   模块声明（含共声明/声明即许可）、未声明/跨模块全部写面拒绝（不写、不追加该次审计）、
   控制面 engine-only、`source` 伪造、事务内独立判定、与 P1 `record_operation` 判定同源。
 本轮验收：新测试通过，全量 132/132。
8. **兼容门**：
   - `coc/entity_model.py::ensure_types()` 是共享 schema 初始化（`entity_entry` /
     `entity_card` / `slot_binding` / `entity_residue` 四个类型），现经
     `writer_scope(None)` 归 engine 根 writer 执行，不改变注册内容、类型或调用方；
     原先由 `structured_extraction.on_register` 以模块 writer 调用时，未声明的类型会被
     P2 硬校验拦截，导致 6 个工具/查询处理器未注册。
   - `tests/test_owner_engine_root.py` 的 audit-only 用例（P1 审计、事务边界审计）在
     用例内显式 `STATE_OWNER_ENFORCE=False`，结束恢复原值；不改 owner 规则断言。
   - 验证：`STATE_OWNER_ENFORCE=1` 下全量 132/132；默认 `STATE_OWNER_ENFORCE=0` 不变。
   - 不改 owner 规则 / 模块 `writes` 声明，不启用 P3 默认。

### P3：默认开启——已实现
1. **默认切换**：`config.py` 的 `STATE_OWNER_ENFORCE` 缺省从 `"0"` 改为 `"1"`；极性仍走
   `_env_flag` 统一出口（未设置走缺省 1，非法值按开启，显式 0 为急停回退）。
2. **AUDIT 不变**：`STATE_OWNER_AUDIT` 仍缺省 0；与 ENFORCE 独立（`ENFORCE=1,AUDIT=0`
   只拒绝不记审计；`ENFORCE=0,AUDIT=1` 只记录不阻断）。
3. **保留关态回归**：显式 `STATE_OWNER_ENFORCE=0` 仍可运行/回退；owner 判定不改变存档
   结构，任何回退不丢数据（开关法）。
4. **文档同步**：本文件与 `docs/ARCHITECTURE.md` 更新 P3 状态；不改 owner 规则 / 模块
   `writes` 声明；不新增代码口。
5. **验证**：默认（不设 env）`config.STATE_OWNER_ENFORCE=True`、
   `config.STATE_OWNER_AUDIT=False`；默认全量 132/132；显式 0 可运行/回退；
   不跑 50、不打包；目标树仅申报文件，无 logs/saves/pyc。

### 兼容与回滚
- **兼容**：无 scope 的旧调用继续按 `engine`；`source=` 仅作日志标签；已有 `set_data`
  四键审计与 `STATE_OWNER_AUDIT` 缺省关闭行为不变；不新增存档字段/状态类型；
  `reset/restore` 不因 owner 判定产生额外状态；`transaction` 内各写面独立判定，不新增
  嵌套事务。
- **回滚**：P1/P2/P3 均可用环境变量把相应开关设回 `0`；回退到上一阶段不改数据；删除
  `OWNER-ISOLATION.md` 与 `ARCHITECTURE.md` 的链接即可回滚文档层。退役声明式表始终不
  复活；若 P2 接线后需要完全回到 P0 运行时，恢复 `state_access` 原接线即可，本设计不要求
  数据迁移。

## 六、测试矩阵与验收（P1/P2/P3 已实现；不执行 50/不打包）

### P1 审计（只记录）
| 用例 | 场景 | 预期 |
|---|---|---|
| A1 | `STATE_OWNER_AUDIT=0`、`STATE_OWNER_ENFORCE=0`（缺省） | 不读 owner 表、不记录、不增加 trace；与现行行为/回归等价 |
| A2 | `STATE_OWNER_AUDIT=1`，逐写面各写一次（create/update/field/delete/tag×3/event/set_data/clear_data/foundation/register_type/set_round/restore/transaction） | 全部写面有审计记录，写入值、异常、`_audit` 与缺省态一致；只记录不阻断 |
| A3 | `set_data` 在 `AUDIT=1` | 原四键 `(writer, state_type, owner, violation)` 记录形状/语义不变 |
| A4 | writer 归因：`ModuleBus.run_hook` / 模块工具 / 核心工具 / 引擎直接写 / `on_message` / 重写循环 | 各自记录预期 writer；已知归因缺口在 P1 修复后不再误归；`source=` 不同不影响判定 |
| A5 | 轮末汇总 | `take_owner_audit()` 取走并清空；`trace("audit","state_owner",...)` 在开关 1 出现、开关 0 不出现 |
| A6 | 轮事务回滚 | 状态恢复如现行回归；明确记录 owner 审计缓冲在回滚边界的现状/既定行为 |

### P2 opt-in 硬校验
| 用例 | 场景 | 预期 |
|---|---|---|
| E1 | writer=`engine` 写 core 类型（entity/tag/event_log/world_foundation）与核心控制面 | 全部通过 |
| E2 | 模块写自己 `writes` 声明的模块类型（如 `time_flow` 写 `clock`） | 通过 |
| E3 | 两个模块共声明同一模块类型（如 `wildcard` 的声明者） | 声明者们均通过，不记越权 |
| E4 | 模块声明过 core 类型后写它（声明即许可） | 通过 |
| E5 | 未声明该 core 类型的模块写 entity/tag/event/world_foundation 各写面 | 越权拒绝；写未落盘，且不追加该次 `_audit` |
| E6 | 引擎写模块类型（如 `entity_entry`/`structured_extraction`） | 通过（engine 根：引擎合法写任意类型；owner 字段仍是首个声明者视图，不因引擎写入变化） |
| E7 | 模块写 `set_round`/`reset`/`restore`/`delete_entity` | 拒绝；`register_type` 抢注他模块类型/核心类型视为违规 |
| E8 | 模块写 `set_data` / `clear_data` / `write_foundation` 的未声明类型 | 拒绝，先判后写 |
| E9 | `STATE_OWNER_ENFORCE=1`、`STATE_OWNER_AUDIT=1` | 合法通过并记审计；越权被拒且该次不追加 owner 审计（无 blocked 记录） |
| E10 | `source=` 伪造为引擎/其他模块 | 判定仅按 writer，结果不受影响 |
| E11 | `writer_scope(None)` / 无 scope 的旧直调 | 按 `engine` 判定，不误伤合法 core 写 |
| E12 | `write_foundation` 写入 layer=`module`/`global` | 值与 layer 侧表均按 `world_foundation` 写前判定；不按 layer 拆分拒绝，layer 记审计字段 |

### 兼容 / 回滚 / 回归
| 用例 | 场景 | 预期 |
|---|---|---|
| C1 | 开关全 0 回归（现有测试 + 30 轮基线/参考档） | 行为逐项同旧，无新增 trace/异常/状态变化 |
| C2 | `ENFORCE=0`、`AUDIT=1` | 不阻断；仅记录 |
| C3 | 旧调用（无 writer 的 StateStore 直调、测试桩、trunk/coc 工具） | 按 `engine` 兼容；不因新增校验误报 |
| C4 | 事务内越权（若在 enforce 下） | 越权在落盘前抛；外层事务按既有语义回滚；该次拒绝不追加 owner 审计（owner 审计缓冲不随回滚，已知边界） |
| C5 | 急停回退：从 P2/P3 把开关设回 `0` | 立即回到只记录/现行行为，无需迁移数据 |
| C6 | 退役声明式表 | `owner_declarations()` 仍空；不因本设计恢复读表；P2 判定源已切到 `evaluate_write`，退役表不再参与 enforce |

### 本轮（P0）验收线
1. 写面清单覆盖 `StateStore` 全部公开写方法，并单列 `_log_audit` / `_foundation_layers`；
2. writer 来源表覆盖 ModuleBus / tool loop（两处）/ engine / None，并列出归因缺口；
3. owner 映射覆盖 core / module / entity / event / tag / typed data，且与现有
   `state_access` 各符号逐项说明关系；
4. 迁移写明“先审计 → opt-in 硬校验 → 默认”，含兼容与回滚；
5. 测试矩阵覆盖越权拒绝、合法通过、旧调用兼容、开关关回归；
6. 目标树只改文档：仅新增本文件与更新 `docs/ARCHITECTURE.md` 链接；不改
   `StateStore` / `game_loop` / `coc`；不跑 50、不打包；不产生 logs/saves/pyc。

## 七、未决与边界（本轮不做/后续再定）

- **每实体/每字段 owner**：本轮不做；entity 只按 core 类型 + `eid`/section 审计维度记录。
  是否需要按字段/归属对象（如 `placement`、`conditions`）分 owner，等 P1 审计数据。
- **事件/标签声明缺口**：P1 已补声明并通过 `tests/test_owner_write_audit.py` 覆盖；P2 按
  现有 `writes` 声明硬校验，不再改模块数据语义/声明。
- **writer 归因缺口**：`route/on_message`、`on_enable/on_disable`、`coc/guards.py` 重写
  循环的 writer 归因已由 P1 修复（见 `tests/test_owner_write_audit.py`），P2 沿用同一
  `current_writer`。
- **layer 所有权**：`global` / `module` 的语义边界目前没有硬规则；P2 对值与 layer 侧表
  均按 `world_foundation` 类型判定，不按 layer 拆分拒绝，仅记审计维度。
- **审计与事务**：owner 审计缓冲位于 `StateStore` 之外，不随 `snapshot/restore` 回滚；
  是否应随轮事务丢弃，留待后续设计，不在本轮改运行时。P2 拒绝的该次不追加审计，
  但事务内此前合法写已追加的记录不随回滚撤销（已知边界）。
- **`STATE_OWNER_ENFORCE` 语义切换**：P2 已用同一开关名承接新判定源（`evaluate_write`）；
  P3 已把 `config.py` 缺省切为 1 并同步注释；`docs/REFERENCE_PROFILE.md` / `docs/PROTOCOL.md`
  等引述仍描述旧退役表语义/缺省 0，未在本批申报文件内修改（待后续文档批同步）。
- **P3 默认**：截至本轮 `STATE_OWNER_ENFORCE` 缺省为 1（默认硬校验开启）；
  `STATE_OWNER_AUDIT` 仍缺省 0；显式 `STATE_OWNER_ENFORCE=0` 为急停回退；退役声明式表仍空、不复活。
