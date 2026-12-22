# 参考 Profile（Reference Profile）· R0 + R1 + R2 + R3 + R4 + R5

> **本文回答**：reference profile 是什么、默认 profile 与它的差异、哪些开关开/不开、本轮的验证口径。
> **本文不含**：实现细节（以 `config.py` 注释与 `coc/*.py` 文件头为准）；不是产品默认说明。
> **当前状态**：R5 = 五个目标开关全开（`FACT_WRITEBACK_ENABLED=1` + `FACT_COMMIT_ENABLED=1` + `ADJUDICATION_ENABLED=1` + `SCENE_SCOPED_ENTITIES=1` + `LOC_INTENT_PIPELINE=1`）；reference 完整态。默认 profile 不变。

## 一、定位

- **默认 profile**：`start.bat` / `python main.py`，不设任何开关环境变量；开关值 = `config.py` 缺省（目标开关全 0）。
- **reference profile**：`start_reference.bat`，**opt-in**、只通过 env 显式打开；用于按 R0 → R1 → R2 → R3 → R4 → R5 的节奏逐层打开回检/写回/裁决/读时投影/意图地点流水线开关、拿真机读数。它不是产品默认，也不改写 `config.py` 默认值。
- **R5 = reference 完整态**：五个目标开关全开，没有待开（pending）目标开关。再往后若加新开关，另起 R6。
- **开关法**（宪法第一编 §5）：每个开关都能靠显式 `0` 禁用并逐字回到旧行为；reference 只是把「打开」做成可复现入口。

## 二、默认 vs reference（R5）

| 开关 | `config.py` 缺省 | reference R5 | 依赖 / 说明 |
|---|---|---|---|
| `FACT_WRITEBACK_ENABLED` | 0 | **1（开）** | 事实写回 v0：每轮定稿后（pre_persist order 2.2，实体扫描 2.0 之后、事件链 2.5 之前）一次后台记录员判定（坏 JSON 最多重发 1 次，超时/异常不重发）；非 OOC 轮、正文非空且非 `//`、有已登记实体才触发；每轮最多 3 条显式断言 |
| `FACT_COMMIT_ENABLED` | 0 | **1（开）** | 事实单写入口。开态下两个写者只产提案：`fact_writeback` 产 `ctx.assert_proposals`、`change_recheck` 产 `ctx.change_proposals`，由 `fact_commit.commit` 在写回钩子末尾统一执行（`entity_model.add_entry` / `supersede_entry` / `fold_entry_into`）。**依赖 `FACT_WRITEBACK_ENABLED=1`**：提交调用点在写回钩子末尾，WB=0 时没有调用点，单开 COMMIT 等于不生效 |
| `ADJUDICATION_ENABLED` | 0 | **1（开）** | 冲突判定回流：收集 `fact_writeback` 的 candidate_conflict / `fact_compare` 的 conflict / `entity_claim` 的 conflict（同实体/旧条目/kind/新值去重）；每轮**最多 1 条** request，后台 LLM 判定，**下一轮** pre_inject 0.5 由 `apply_result` 落库。**无硬依赖**（无冲突 = 零 request、零写、零 LLM）；三源中 `FACT_COMPARE_ENABLED` / `ENTITY_CLAIM_ENABLED` 本 profile 仍为 0，所以 R5 实际在场的只有 `fact_writeback` 的 candidate_conflict 源（详见 §四） |
| `SCENE_SCOPED_ENTITIES` | 0 | **1（开）** | 在场实体按**当前场景家族**读时投影（`present_groups` 读面）。只读、不写状态、不新增字段；present 可能变短/变空属预期。**只影响 present 组**，nearby/unknown 仍按旧 status 分组（详见 §四.8） |
| `LOC_INTENT_PIPELINE` | 0 | **1（开）** | 意图驱动地点流水线（P1 意图 → P2 整段轨迹 → P3 无轨迹不写 → P4 裁断后注入）。**依赖**：一次 LLM（没有 llm → 本轮跳过）、非 OOC、round>0、KP 正文非空、场景图可读。**不依赖** `LOCATION_VERIFIER_SHADOW` / `LOCATION_VERIFIER_WRITE` / `LOCATION_SCENE_GRAPH_ENABLED` / `PLACE_TREE_ENABLED`：LOC=1 时 `enabled()` / `write_enabled()` 直接为真；树开关关时写面仍走旧 `apply_arrival_write`。**不吃** WB/COMMIT/ADJ 的任何写面（详见 §四.9） |

> **依赖只在开态存在**：WB=1 ∧ COMMIT=0（R1）时写者自己写；WB=1 ∧ COMMIT=1（R2）时写者只产提案、由单写入口执行；两个都 0 时逐字回到加开关之前的行为——`commit` 关态是 `skipped=disabled` 的零动作。
> **ADJ 与 COMMIT 的写面不交叠**：`apply_result` 只调 `entity_model.supersede_entry` / `add_entry` / `fold_entry_into`，不经过 `fact_commit.commit`；两者是不同环节（commit 在写回钩子 2.2 末尾，adjudication 在下一轮 pre_inject 0.5），COMMIT=1 不会收编裁决写入，ADJ=0 也不影响提案提交。
> **SCENE 与写面不交叠**：投影只读 `present_groups`，不经过 `fact_commit.commit` / `apply_result`，也不改实体表/事件链。
> **LOC 与其它写面不交叠**：LOC 只写 `clock.now.place` / `graph.placement` / `scene.active` / Place 行 / Transfer / 单向 Portal（经 `apply_write` 原语），不写事实条目、不经过 `fact_commit.commit`、不调 `apply_result`；也不写实体 `location` 条目，SCENE 的 present 读面因此不被 LOC 改写。
> `LOC_INTENT_FULL_NARRATIVE` 不是产品开关：缺省 1 = P2 吃整段叙事；显式置 0 的截断形态只用于 A/B 对照。

## 三、开关状态

| 开关 | 缺省 | reference 说明 |
|---|---|---|
| `COC_STAGE_PIPELINE` | 0 | **占位**：`=1` 只是委托 `_process_round_s1` 并多一条 `stage_pipeline_not_implemented` trace，事件序列/存档逐字相同（S7 前不实现真实 Stage 化）。 |
| `STATE_OWNER_AUDIT` | 0 | 度量态：只按 owner 表记录跨 owner 写、每轮多一条审计 trace；不是产品/reference 行为。 |
| `STATE_OWNER_ENFORCE` | 1 | **P3 起默认开启**：走统一 owner 判定（`evaluate_write`/`enforce_write`）；显式 `0` 可急停回退。 |

> 这三个开关不出现在 `start_reference.bat`；R5 测试断言占位/度量开关 `COC_STAGE_PIPELINE` / `STATE_OWNER_AUDIT` 为 False，并断言 `STATE_OWNER_ENFORCE` 按 P3 缺省为 True。
> 另：`CLAIM_TO_ENTRY_ENABLED` 仍为缺省 0。`config.py` 的 import 期断言只在它 `=1` 时要求 WB ∧ COMMIT；R5 不碰它，断言不触发。

## 四、R5 实际行为

1. 入口：`start_reference.bat` 只 `set FACT_WRITEBACK_ENABLED=1`、`set FACT_COMMIT_ENABLED=1`、`set ADJUDICATION_ENABLED=1`、`set SCENE_SCOPED_ENTITIES=1`、`set LOC_INTENT_PIPELINE=1`、`PYTHONUTF8=1`，再 `python main.py`；不设其他目标开关（`ADJUDICATION_MAX_PER_ROUND` 也不设，走缺省 1）。
2. WB / COMMIT 两段行为与 R2 逐字相同：每轮 `coc/fact_writeback.py` 的 `fact_writeback_hook` 仍是**一次** `llm.fork()` 抽取（坏 JSON 最多重发 1 次），只摘**显式断言**；校验通过后不再当场落库：`fact_writeback` 只把行装成 `ctx.assert_proposals`，`change_recheck`（1.6）只把变更装成 `ctx.change_proposals`；2.2 末尾把两者一起交给 `fact_commit.commit`，由它做**唯一一次** `entity_model.add_entry`（`source_type="assertion"`）等写面调用。**「单写入口」= 一个执行点，不是第二次 LLM 调用。**
3. **ADJ 收集（pre_persist 2.65 `adjudication_hook`）**：只读本轮报告，收三源冲突——`fact_writeback` 本轮 candidate_conflict、`fact_compare` relation 判定的 conflict、`entity_claim` 本轮 claim conflict；按（实体、旧条目、kind、新值）去重；每轮**最多 1 条** `AdjudicationRequest`（`ADJUDICATION_MAX_PER_ROUND` 缺省 1，模块内硬上限 1，配 0 = 暂停收集）。起 `asyncio.create_task` 后台 LLM 判定，**前台不 await**——本轮生成/存档不被判定阻塞。
4. **ADJ 判定**：后台只产 `decision=keep_old / keep_new / keep_both / supersede` + `supersedes_id` + `reason` + `confidence`。低置信（<0.6）或**无原文证据** → 降级 `keep_old` + `need_human`；写前用 `fact_writeback.quote_is_grounded` 逐字核 new_claim/新侧 evidence 的 quote（引用**收集轮**原文 `source_text`），核不过 → `keep_old` + `need_human`、零写（trace `quote_not_grounded`）；`keep_both` 写前查同实体/同 kind/同值（空白归一）的 active 条目，命中则不新增（`duplicate_active=True`）。
5. **ADJ 应用（下一轮 pre_inject 0.5 `adjudication_apply_hook`，事实清单构建前）**：从独立队列 `<saves_dir>/adjudication_pending/<session_id>/adjudication_pending.json` 读结果，经 `coc/adjudication.apply_result` 落库；成功后删条目，失败留队重试（`apply_error` → `needs_human`）。同一冲突只写一次（同 `conflict_id` 或 `dedupe_key` 重复条目删队 + 记 `duplicate` 行）。**结果下一轮才可见**；不写正文、不进 KP 上下文。
6. **本 profile 的读数边界**：`FACT_COMPARE_ENABLED=0` 与 `ENTITY_CLAIM_ENABLED=0`（两者缺省 0，R5 不开），对应钩子首行返回——**R5 实际只有 `fact_writeback` 的 candidate_conflict 源在场**，不等于三源齐活。要三源齐需另开这两个开关（不在 R5 范围，属后续轮次）。
7. **失败的处置**：LLM 超时/坏 JSON/写面拒绝只 trace + 落 `state.typed_data.adjudication` 自有报告，不抛、不阻断本轮；`ADJUDICATION_ENABLED=0` 时两个钩子首行直接返回——零读取、零 LLM、零写入、零 trace，即 R2 行为逐字保留。
8. **SCENE 读时投影（`SCENE_SCOPED_ENTITIES=1`，`engine/narrative/fact_sheet.py::present_groups`）**：
   - **只改 present 组**：不再收「全部非 `scene_only` 的 npc」，改为只收**在当前场景家族内**且 status 为 present/缺省的 npc；`nearby` / `unknown` 仍按旧 status 分组（只有 present 受影响）。
   - **场景家族** = `scene_graph.graph.placement`（current）+ 沿 `parent_id` 上溯的非根祖先，最多 **3 个节点**（current + 2 层）；`places` 行取 `scene_graph.graph.places`，缺则 `place_tree.places`；根/无名节点不加入；`current` 空 → 家族空 → **present 空**（宁缺勿错）。
   - **在场判定**（`_entity_in_current_scene`）：实体**最新一条有效** `location` 条目（`kind=="location"` 且 `valid_to==0`，按 round 取最新）优先——`place_id ∈ family_ids`，或任一家族名出现在 `content + quote` 文本里 → 在场；有 location 条目但都不匹配 → 不在场（**不回退 placement**，旧坐标会撒谎）。无 location 条目才回退 `entity.data.placement.scene_id ∈ family_ids`。判不在场 → 归 `unknown`。
   - **读时投影**：不写状态、不新增字段、不解析叙事、不改写路径；也不改地点行——但 LOC=1 时旧「地点：」行本来就被新流水隐藏（见 §四.9 P4）。
   - **已知限制**：
     1. 家族名用**字符串包含**判定（家族名 in `content+quote`）——地名是同名/泛称（如「街上」「门口」）时会**假在场**；这是只读投影的代价，不引 LLM 判定。
     2. 父链最多 3 节点——更深的子场景（如整宅第 4 层）不跨入家族，实体可能落 `unknown`。
     3. present 可能**变短或变空**（实体无 location 条目且无 placement，或坐标不在当前家族）——这是投影的预期结果，**不是丢实体**：实体表、存档、写回、事件链都不变。
     4. `scene_only` 不再特殊排除（场景匹配即可进 present）；旧行为里对它的排除只在开关 0 成立。
     5. 最新 location 条目**优先**：旧档 placement 与最新 location 不一致时以最新 location 为准，不回退 placement。
     6. 只影响 present 读面；nearby/unknown 分组、实体卡、写回、裁决、事件链均不变。
9. **LOC 意图流水线（`LOC_INTENT_PIPELINE=1`，`coc/intent_pipeline.py` + `coc/location_verifier.py::_run_pipeline` + `engine/narrative/place_inject.py`）**：
   - **接线**：`location_verifier_hook` 仍挂在 pre_persist **2.17**（scene_graph 2.16 之后、location_sync/fact_writeback 2.2 之前）。LOC=1 时 `location_verifier.enabled()` 与 `write_enabled()` 直接为真（不需要 SHADOW/WRITE/B 前置）；`run_verifier` 在读完状态后**早退**到 `_run_pipeline`，旧路径（crossed_scene_boundary 自报 / kp_place 一致性 / suspect 停注 / 候选触发 / 候选补写）**一行都不执行**。关态（0）`enabled()` 只在 SHADOW/WRITE 开时为真，旧路径逐字保留。
   - **P1 意图（只触发，不写事实）**：从**玩家输入**用字面正则抽 `kind=move/forced/speak/act/none`。「往…走 / 走进 / 来到 / 穿过 / 上楼 / 出门…」算 move；「把/将/被/让/叫/由/跟…+拖/抬/拽/架/拎/推/拉/抱/扛/塞/押/绑/带走」或「跟着/跟随…」算 forced；含否定/中止词（没有/没再/不再/未/别/停在/站住…）的**分句**不算移动。target 只是给 P2 的先验，不是事实。
   - **P2 轨迹（整段叙事，每轮最多一条）**：触发条件 = 意图为 move/forced，**或** KP 叙事里出现强制位移句（被动、主语省略也算）。触发后 `llm.fork()` **一次**，喂**整段 KP 叙事**（不截断；`LOC_INTENT_FULL_NARRATIVE` 缺省 1），输出 `{from,to,arrived,container,quote}`。`quote` 必须逐字命中该轮叙事（只容忍空白差异），命中不了 → **整条轨迹作废**。JSON 缺失/字段类型错/quote 不过 → `parse_error`，本轮不写。
   - **P3 无轨迹不写**：没有 `to`、或 `arrived=false` → **零写入、零 Transfer**，也不再走旧「用候选/目的地补写」。只有 `to` 非空且 `arrived=true` 才调既有 `apply_write`：写 `clock.now.place`；未登记目的地经 `ensure_place` 建 `type=place`（≤1/轮，带 KP quote）；写 Transfer；有通行构件证据且同场景/父子时建**单向** Portal；成功后推进 `graph.placement` 并派生 `scene.active`。`PLACE_TREE_ENABLED=1` 时走 `place_tree.apply_write`（树路径/挂父/建点仍单源），否则走旧 `apply_arrival_write`——**LOC 不新增第二套写面**。
   - **P4 裁断后注入**：写入成功后，`place_path` 取当前地点的**树路径**（`海边灯塔 / 塔身 / 灯室`；无树 → 名字本身），交给 `engine/narrative/place_inject.note_trajectory`。状态机只在**上下文真裁断**（`ContextAssembler.assemble` 按 `HISTORY_MAX_MESSAGES` 裁最旧）时置 `need_place_inject=True`；事实块（`build_fact_sheet`）在 LOC=1 时**隐藏**旧「地点：<placement_name>」行，改为在 flag 为真时注入「当前地点：<路径>」。新轨迹原文已进上下文且本轮未裁断 → 下一轮 assemble 清 flag（停注）；未裁断的轮**不出现地点行**。`scene.active`/`clock` 的写入不因注入与否而变。
   - **依赖 / 前置**：
     1. **LLM**：P2 需要 `ctx.llm`；没有 → `skipped=no_llm`、零写；
     2. **状态/轮号**：`round_no>0`、非 OOC、KP 正文非空且不以 `//` 开头；不满足 → 钩子首行返回；
     3. **场景图**：`apply_write` 读 `scene_graph.load_graph`（图坏档 → 不写，`reason=no_graph:*`）；LOC 本身不要求 `LOCATION_SCENE_GRAPH_ENABLED=1`；
     4. **树**：`PLACE_TREE_ENABLED=1` 只决定「写面走树路径还是旧原语」，不是 LOC 的开关前置；
     5. **注入面**：`game_loop` 在 LOC=1 时写 `assembler.pending_round` 并调 `place_inject.note_assemble`；`fact_sheet` 在 LOC=1 时改读注入行——两处均在开关关态零调用。
   - **已知限制**：
     1. P1 是**字面正则**，不是语义分类：复杂句、隐喻、未列入动词的自由描述可能漏触发；漏了 → 本轮零轨迹零写（宁缺勿错）。
     2. 触发还依赖「叙事里有强制位移」这条补充；纯身体动作/视角移动（探头、看了一眼）不算位移，不会触发。
     3. **每轮最多一条轨迹**：多次移动只取**最终落点**；中途经过点不建边。
     4. `quote` 逐字校验会拦掉 LLM 的改写/拼接/省略号——被拦 = 本轮不写，属预期代价，不是 bug。
     5. P2 吃**整段叙事**（`LOC_INTENT_FULL_NARRATIVE` 缺省 1），token 成本随叙事长度上升；置 0 的截断形态只用于 A/B，不属 reference 行为。
     6. 注入**只在裁断后**：上下文长期不裁断 → 「当前地点」行不出现（旧「地点：」行同时隐藏）——这是设计，不是丢信息；裁断本身由 `HISTORY_MAX_MESSAGES` 机械触发。
     7. 树路径依赖 `place_tree` / `PLACE_PATH_SCOPED` 的现有解析；无树/无节点 → 只显示名字，不显示层级。
     8. 只跟**玩家本人**位移；NPC 自己的移动不进轨迹、不写地点。
     9. LOC=1 时旧 verifier 的「候选补写 / suspect 停注 / kp_place 一致性」全部不执行：新流水产不出轨迹就**不改地点**，也不会用旧候选兜底。
     10. LLM 超时/异常/坏 JSON → trace + 本轮不写，不抛、不阻断存档；`write` 阶段失败（建不出点/写面拒写）同样只留 trace。
   - **与 R5 其它开关的关系**：LOC 不写事实条目（WB/COMMIT 的写面）、不参与 ADJ 的冲突源与队列；ADJ 的 `apply_result` 也不写 clock/图。SCENE 读 `present_groups`（实体 location 条目/placement），LOC 写 clock/图/Place/Transfer，**两边读写面不交叠**；LOC 改变的是「地点行」与地点图，不改变在场名单的判定依据。
10. 不写叙事、不改生成提示词、不改事件链/槽位/实体卡；`FACT_WRITEBACK_OBJECTIVE` 保持缺省 1，Claim 单源四开关未动（`CLAIM_TO_ENTRY_ENABLED=0`，import 期断言不触发）。`consistency_check` 的 F4（无据条目）对 `source=adjudication` 条目豁免——其引文来自收集轮原文，不是本轮 ai_text；豁免不改其它条目判据。
11. **成本**：R2 基础上每轮**最多 +1 次后台 LLM**（ADJ，仅当本轮真有 ≥1 条冲突、且后台任务被排上时；前台不 await）。**LOC 另加：每个触发轮 +1 次前台 LLM**（P2 轨迹抽取，在 pre_persist 2.17 内 await；不触发 = 零调用）。SCENE 投影零 LLM、零写入，只多一次只读遍历（实体数级别）。
12. **Mock 实测（R5）**：1 轮内钩子按预期跑到——Mock 开场叙事含「把行李箱拖进房间」，P1 判 act、叙事强制位移命中 → 触发 P2 一次 Mock LLM；Mock 返回纯叙事无 JSON → `parse_error=no_json_object`、轨迹作废、**零写入零 Transfer**；注入状态机无轨迹可记 → 事实块不出现地点行；ADJ 收集 0 条冲突（同 R4 读数）；轮次照常 `done`，测试 11/11 通过——不抛、不阻断。

## 五、验证口径（R5）

- **默认 profile 不变**：`python -B tests/test_coc_smoke.py` → 5/5（默认开关全 0）。
- **reference profile**：`python -B tests/test_reference_profile.py`：
  1. 设置 env → `import config`；
  2. 断言 `FACT_WRITEBACK_ENABLED=True`、`FACT_COMMIT_ENABLED=True`、`ADJUDICATION_ENABLED=True`、`SCENE_SCOPED_ENTITIES=True`、`LOC_INTENT_PIPELINE=True`；
  3. 断言 `COC_STAGE_PIPELINE` / `STATE_OWNER_AUDIT` 仍为 False；`STATE_OWNER_ENFORCE` 按 P3 缺省为 True；
  4. 清空开关 env 的子进程里重新 `import config`，断言**默认 profile 八个开关全 False**（证明 R5 没把任何开关做进缺省）；
  5. 沿用 smoke 的 build / new_game / process_round 流程，Mock 起引擎跑 1 轮，确认不崩。
- **30 轮 Mock 只证明稳定性，不证明效果**：`python -B tests/test_reference_30.py` 在 R5 五开关全开、Mock 下固定输入连跑 30 轮（断言 30/30 `done`、无 error 事件/未捕获异常、26 模块）；Mock 不产真实触发、LOC/ADJ 命中不作断言，**真机读数另列**。
- **启动器口径**：`start_reference.bat` 只含 WB + COMMIT + ADJ + SCENE + LOC **五个目标开关**（另只有 `PYTHONUTF8=1`，不是目标开关）。
- 26 模块；源树零改动（只改本文件、`start_reference.bat`、`tests/test_reference_profile.py` 这三个 reference 文件；引擎/默认值/路由/UI 零改动）。

## 六、回滚

- 停用 reference：改用 `start.bat`（或清掉 env 后重启），行为立即回到默认 profile。
- 回滚到 R4：删掉 `start_reference.bat` 里的 `LOC_INTENT_PIPELINE` 一行（或置 `0`），其余不动——地点写面逐字回到旧 verifier 路径，事实块「地点：」行恢复。
- 回滚到 R3：再删掉 `SCENE_SCOPED_ENTITIES` 一行（或置 `0`），present 逐字回到全局名单。
- 回滚到 R2：再删掉 `ADJUDICATION_ENABLED` 一行（或置 `0`）。
- 回滚到 R1：再删掉 `FACT_COMMIT_ENABLED` 一行（或置 `0`）。
- 完全回滚：删除 `start_reference.bat` / 本文件 / `tests/test_reference_profile.py` 即回到 R0；`main.py`、`config.py` 默认值、引擎逻辑零改动。
