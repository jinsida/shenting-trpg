# -*- coding: utf-8 -*-
"""回检阶段实体指代扫描 + 程序登记

定位
----
每轮叙事定稿后（S1 之后、strict commit 之前）扫一遍正文里的**实体指代**：
AI 只做「标出称呼 / 归类 / 指认别名」，**登记权在程序**——匹配、建实体、
写条目、落报告全部由本模块按固定规则做，AI 不登记、不判剧情。

宪法依据
--------------------------------------------------
· 分工原则（程序管客观是否，AI 管叙事应该）：AI 只回答「这段文本里出现了
  哪些称呼、各是什么类、是不是某个已知名字的另一种叫法」——这是语言判断；
  「这个称呼要不要变成实体 / 归到哪个 id / 写什么条目」是客观是否，归程序。
  本模块不生成叙事、不改写正文、不评价指代是否合理。
· AI 判断权保留（引擎不预判、不接管、不兜底）：扫描只**事后记账**——报告里
  写明 matched/created/alias，正文一字不动；同一个称呼被 AI 标错类，程序也
  只按它给的类落 unknown/对应实体类型，不替 AI 改判、不回写提示词。
· 盲 AI 原则：本扫描是后台判定调用，不向 KP 注入任何「系统会扫描你」的描述；
  提示词只讲职责（标出称呼/归类/别名）与输出规范，不讲系统内部。
· 有序度（容忍失误、不做全覆盖防御）：LLM 失败 / JSON 不通 / 枚举外 →
  报告记 error 后原样返回，**不阻断本轮**、不重试超过 1 次、不猜内容；
  单条指代登记失败只影响那一条（记 action=error），其余照常。
· 剃刀原理：只建「扫描 → 匹配 → 登记 → 报告」一条链；不做 UI、不做关系抽取、
  不做冲突判定、不改工具面、不改 S1/生成提示词。
· 开关法：`config.ENTITY_SCAN_ENABLED` 缺省 1（显式 0 回退）。
  关态 = 钩子一次判断后直接返回：零 LLM 调用、零状态写入、零 trace。

接缝（engine/ 零 coc import）
---------------------------------
本模块是 COC 侧实现，经 `coc/default_services.build_stage_hooks()` 注册为
`pre_persist` 相位的阶段钩子（order=2.0，排在敏感词扫描 1.0 之后看终稿）。
相位位置 = 「S1 之后、commit 之前」：

    …S1 生成/回检 → round_guards(5.5→5.6) → on_round_end →
    **pre_persist: 敏感词(1.0) → 实体扫描(2.0·本模块)** →
    history/展示落档 → 7.05 strict commit（note_commit）

钩子异常由 `Engine._run_stage_hooks` 统一 trace(hook_error) 后跳过（同款降级
哲学：宁可漏不可误），故「失败不阻断」有两层保证（本模块内部 try/except +
钩子调度器兜底）。

数据落点
--------
`state.typed_data.entity_scan`（扩展类型，本模块首次扫描时 register_type）：

    {"last":   {round, mentions[], created[], aliases[], slots[], slot_conflicts[],
                error, latency_ms, …},
     "rounds": [近 KEEP_ROUNDS 轮的同形报告，追加序]}

`mentions[]` 行：除 matched_id/matched_by/action/
坐标/槽位字段外，每行再落 `entity_id`——本行称呼解析到的已登记实体 id
（程序侧命中复用 matched_id；未命中短语走 `entity_model.resolve_mention`
最长子串，可为空 ""）。只读解析，不新建实体、不改登记/槽位/场景规则。

mention log 落点
----------------
`state.typed_data.mention_log.entries`（扩展类型，按写入顺序；只追加/滚动）：

    [{"round": int, "name": str, "normalized": str, "quote": str,
      "span": [start, end] | [], "scene": str, "kind": str,
      "status": "open"}, …]

· 来源 = 本轮 `report["mentions"]`（扫描到的每条指代），在 `apply_mentions` 的
  登记/坐标/槽位/别名决策**全部结束后**旁路落账；**不参与任何决策**，低权重
  （ambient_skipped / 未建实体）也留记录，供后续 grounding/backfill。
· `name` = 归一名（`normalize_mention` 后）；`normalized` = `name_key(name)`
  （strip + casefold）。同 `(normalized, scene)` 去重（已有/本轮重复都只留首条）。
· `scene` = 本轮结束后的 `scene_active`（无场景时 ""）；`kind` = 扫描类别。
· `quote` = 原文逐字片段（复用 `_evidence_quote`，≤20 字，取不到置 ""）；
  `span` = 原文首次出现的 `[start, end)`（取不到为 []）；绝不编造。
· 上限 `MAX_MENTION_LOG = 200` 条滚动：超出淘汰最旧；`status` 固定写 "open"。
· 宪法依据：分工原则（出现位置/场景是客观事实，程序可记，不替 AI 判断是否
  建实体）/ AI 判断权保留（不改变登记决策、不补造、不覆盖已有实体）/ 剃刀
  （复用 report 行与 `_evidence_quote`，只新增一条 `state.set_data` 写口）/
  有序度（quote/span 取不到置空；写失败只吞掉，不阻断本轮）/ 开关法（写日志
  只在 ENTITY_SCAN 扫描路径内发生，关态钩子直接返回，零 LLM/零写入）。

实体/条目仍只走既有唯一写入路径：`state.create_entity` +
`coc.entity_model.add_entry`（identity / alias 两类条目）；槽位绑定走
`coc.entity_model.bind_slot`（扩展类型 `slot_binding`）。别名条目可被
`known_entities()` 读回，下一轮即成程序可精确匹配的别名（闭环自愈）。

场景坐标
---------------------------------------------------
AI 在标注里多给三个字段：`importance`（major/minor/ambient）、`parent_text`
（依附的父实体称呼；ambient 必填）、`slot`（在父上的位置/用途）。**登记权仍在
程序**：程序只按已知名单解析 parent_text → parent_id、校验引用、拼
`scene/parent/slot` 坐标落 `entity.data.placement`（经 `entity_model.set_placement`
唯一写入路径）。ambient 解析不到父 → **不建顶级实体**（报告 action=ambient_skipped）。
每次匹配到 place 指代（含新建）即维护 `state.typed_data.scene.active`
（最近匹配的 place）——供 entity_whitelist 按当前场景过滤。
**例外（scene.active 派生）**：`LOCATION_AUTHORITY_ENABLED=1` 时
本模块**不再写** scene.active（见下「scene.active 派生」节），只记 scene_hold。

场景显式切换门
----------------------------------------------------
scene.active 不再「每次匹配 place 就覆盖」，改为显式切换门：
· 首次（active 为空）允许写入——开场/首个场景照旧落位；
· 之后只有**玩家输入含移动意图**（MOVE_INTENT_WORDS 词表）才允许切换；
· 纯提及地点（「老周在哪」「这里」）不移动 → 不切，报告记 `scene_hold`，
  不报错、不改坐标、不阻断本轮。
门只决定「是否覆盖当前场景指针」；实体登记、坐标、槽位、条目写入一概不变。

scene.active 派生
-----------------------------------------------------
`LOCATION_AUTHORITY_ENABLED=1` 时，scene.active 不再由「place 指代 + 移动意图」
写，而是由地点唯一真源派生：`coc.location_authority` 写完 `clock.now.place` 后
经本模块 `set_scene_active` 同步场景指针。本模块在这条路上的改动只有一处——
`_scene_after_place` 开态**只记 scene_hold 报告，不判门、不写 scene.active**
（place 提及、含单字「上/进」的输入都不再切场景）。
`LOCATION_AUTHORITY_ENABLED=0`（缺省）时逐字回旧行为：显式切换门照旧生效。
`set_scene_active` 仍是 scene.active 的**唯一写入面**（开关法：AUTHORITY=0 时
本模块行为与加本功能前逐项相同）。

在场来源统一
-------------------------------------------------------------------
是唯一在场来源。叙事提及命中**已登记 NPC** 且该 NPC 的 npc_location.status
为 ``unknown`` / ``nearby`` 时，本模块**不调用 placement 改回 present**，
保持原坐标与 unknown/nearby 记录不动；新 NPC 缺省落位逻辑不变。
宪法依据：分工原则（位置登记是客观事实，程序不覆盖既有位置账本）/
AI 判断权保留（扫描只事后记账，不替 KP 把提及变成在场）/ 有序度（读失败
按不锁定处理，不阻断本轮登记）/ 剃刀（只在唯一落位口加一道只读判断，
不新增写面、不改提示词、不改状态块优先级）/ 开关法（行为只在扫描开态
发生；关态零读取、零写入）。

意图路由门控
-------------------------------------------------------------------
且 ``route_intent(player_input)`` 的 modes **仅有 meta** → 本钩子跳过扫描并 trace
``intent_router_gate ... skipped``；attempt/observe/communicate/narrative/unknown
（以及混合含非 meta 的模式）→ 照常扫描；``INTENT_ROUTER=0``（显式）→ 不 import、
不调用路由、零额外 trace，行为逐字回到接线前；缺省 1（显式 0 关）。
宪法依据：开关法（缺省 1；显式 0 关态零调用，旧路径不变）/ 分工原则（程序只判字面路由
标签这一客观层，不碰叙事与实体判断）/ AI 判断权保留（只做调用前门控，不预判
不接管；路由异常按“照常扫描”降级，不因旁路失败改变业务）/ 有序度（门控异常只
吞掉/留痕，不阻断本轮）/ 剃刀原理（只复用既有路由结果，不新增路由逻辑）。

移动事件
-------------------------------------------------------------------
扫描是生产里唯一会改玩家坐标的路径（玩家名被标为指代 → 按当前场景落位）。
本模块在 ``apply_mentions`` 前后各读一次玩家坐标：scene/parent/coord 变化时经
``coc.movement.record_move`` 记一条 move_event（cause/means 由玩家输入字面推断，
无信号 → unknown；evidence = 玩家输入原文）。事件只追加、独立状态类型
``movement``；本模块不据此改坐标、不切 scene.active、不改叙事。

echo 消解：若这次变化**就是本模块按 scene.active 重落位造成的**（本轮有指代
命中玩家本人、且 ``_apply_placement`` 改了他的坐标），这条事件记
``echo=true / cause=scene_resync / evidence=""``——它是程序侧回迁，不是谁把玩家
搬走的驱动事件，不能冒充；``movement.explains_transition`` 会忽略 echo。

实体证据链
---------------------------------------------------
开关 `ENTITY_EVIDENCE_CHAIN`（缺省 0）。开时给**新建实体**的 identity 条目补两样
客观证据，不改登记/坐标/槽位/别名/关系，不新增 typed_data 类型 / entry kind：

- `quote`：从**触发该实体的叙事句**里截**逐字**片段（≤20 字）——先在原文里
  `str.find(称呼)` 定位，再按句读取句、按窗口截；**取不到就置空**（报告
  `evidence_missing` + trace `entity_scan/evidence_missing`），绝不生成/改写文字；
- `place_id`：建实体那一刻的**当前节点 id**（`scene_graph.graph.placement`，与
  地点真值同源）；节点不可得 → 空串 + 报告 `place_missing` + trace。

既有实体走「只补空值」：只动 `source=entity_scan` 的 identity 条目，只填空 quote /
空 place_id（`entity_model.fill_entry_evidence`），不覆盖任何非空值，seed 等其它
来源条目一律不碰。开关 0（缺省）= 逐项现状：quote=""、不写 place_id、零 trace。
宪法依据：分工原则（称呼在原文的位置是客观事实，程序可判）/ AI 判断权保留（只记
AI 已标出的称呼位置，不补造）/ 开关法（缺省 0，关态零读取零写入）/ 剃刀（复用
add_entry 单写口）/ 有序度（定位不到 → 置空 + trace，不阻断）。

槽位绑定
-----------------------------------
AI 在标注里多给两个字段：`identity_slot`（**身份槽位**，如「银怀表保管人」
「灯塔看守」「茶馆掌柜」）与 `slot_evidence`（支撑该身份的原文片段，可空）。
**绑定权仍在程序**：本模块只把 AI 提议的槽位交给 `entity_model.bind_slot`
裁决——首次绑定落 `slot_binding`（status=bound）；同槽换实体 → 程序另写
status=conflict 的冲突记录，**不改原绑定**；没有给身份槽位就不绑。
注意与坐标区分：扫描 JSON 里的 `slot` 仍是 placement 的**位置**（「桌上」
「门口」），`identity_slot` 才是**身份**；两者互不覆盖。

NPC 池接线（存储落在每会话独立仓库）
-------------------------------------------------------------------
新建实体落定后，若 `type=="npc"` 且该实体还没有内层池卡，程序取 `npc_pool` 池里
下一张 unused 绑上（`npc_pool.bind_next_unused`）：卡侧写
`status=bound` / `bound_entity_id`（每会话池文件），实体侧只写
`pool_card_id`（会话快照里唯一与池相关的字段）；**不改 KP 给的名字、不转写任何
inner/secret 内容**。池空 / 已绑 / 已无 unused → 零动作
（生成器没开、生成失败、旧档无池时，本段等于不存在）。绑定失败只落报告
`pool_binds` / `pool_bind_errors`，实体登记结果照旧（失败不阻断）。

异步补池（与落档解耦）
--------------------------------------------------------------
`apply_mentions` 落账（绑定已成功）后，`scan_and_apply` 只调
`schedule_replenish(state)`：用**同一事件循环** `asyncio.create_task` 起一个后台
补池任务，**绑定路径不 await**。任务体是
`npc_pool_generator.replenish_to_target`（隔离生成器只看世界基调 → 逐张生成 1 张
/ 同一套校验 / 入池），把池中 unused 补回开池张数 5 后自行结束。
池正文在**每会话独立文件**（`coc/npc_pool_store`）：
- 绑定/补池各自立即写文件，**落档（SessionManager.save）不 flush 补池**；
- 引擎每轮开头 `_load_session` 只 restore StateStore，不动池文件 → 后台任务晚于
  存档完成也不会丢卡。
口径：

- 触发判据 = 绑定**成功**（`pool_binds` 里有这一行）；绑不上/池空/失败不调度。
- 同池最多 1 个补池任务：进程内 `state → task` 表去重；任务在跑时再绑卡
  （报告记 `deduped`）不新建任务，由在跑任务下一次循环继续补到 5。
- 池可短暂 4（或更少）：绑定先落、补池后到；下一次绑卡若池空 → 无卡、不阻塞。
- 失败不崩：任务内异常只落 `last_replenish(state)` + trace(`replenish_error`)，
  不回滚绑定、不改本轮叙事；任务结束，下一次绑卡再试（不在后台空转重试）。
  生产失败只 trace，池少 1。
- 进程退出未完成任务**不保证完成**；`pending_replenish(state)` 可读是否还在跑
  （退出时仍 pending 会往 stderr 记一行，不保证补回 5）。
- 开关法：`NPC_POOL_GENERATOR_ENABLED` 关（缺省）→ **连 import 都不做**、零任务、
  零 LLM、零写入、零 trace；旧档池照常绑定、只是不补（池会发完，不报错）。
- 报告只记调度事实（`pool_replenish_schedule` = scheduled/deduped/switch_off）；
  补池结果因异步不在当轮报告里，读 `last_replenish(state)` / trace。

宪法依据
--------
· 分工原则：槽位是 AI 的叙事判断（谁在这个身份上），「同槽只许一个实体」
  是程序的客观法则；本模块只裁决不解释，不替 AI 决定谁该占槽。
· AI 判断权保留：冲突只记账、不自动重绑；谁是真占槽者仍由 AI 在叙事里处理。
· 剃刀：不新增工具/注入/自动重绑；槽位表读写面都在 entity_model。
· 开关法：绑定只在 ENTITY_SCAN_ENABLED 开态发生；关态零 LLM、零绑定写入。
  池卡的绑定/注入另以「池里有没有卡」为关态（`npc_pool.has_cards`）：生成器
  开关关着、生成失败或旧档无池 → 零读取主流（只一次 list_types 探针）、零绑定。
· 用一张补一张：补池是**接线动作**（绑定成功后补），生成与校验
  全在 `npc_pool_generator`（隔离输入面 / 客观闸门 / 唯一写入路径），本模块只
  负责「什么时候补、补几张、失败怎么记」。`npc_pool` 仍是纯存储面，不因补池
  引入 LLM 依赖（分工原则 / 剃刀）；补池失败不回滚绑定、不改本轮叙事（有序度）。

identity 写入转 fact_commit
-------------------------------------------------------------------
``FACT_COMMIT_ENABLED=1`` 时，新建实体的 identity 条目不再由本模块直接
``entity_model.add_entry``，改为向 ``fact_commit.commit`` 交一条 assert 提案：
``entity_id`` / ``kind=identity`` / ``content=name`` / ``quote=mention``
（开 ``ENTITY_EVIDENCE_CHAIN`` 时用逐字叙事片段，取不到即空）/ ``draft=本轮叙事``。
quote 为空或不在叙事原文中 → fact_commit 按 ``fact_writeback.check_fact``
拒绝，本模块不猜测、不改写 quote、不回落直写；已有 identity 不重写（幂等）。
``FACT_COMMIT_ENABLED=0``（显式回退）保留原 direct 路径，行为逐项不变。
alias 写入不在 identity 收口范围 另行收口（见下节）。

宪法依据：分工原则（名称/引文是否逐字有据是客观是否，程序校验）/
AI 判断权保留（只提交扫描已标出的称呼，不补造引文）/ 开关法（关态零
commit 调用，旧路径不变）/ 有序度（单条提交失败不阻断本轮登记）/
剃刀原理（复用现有 fact_commit 单写入口与 check_fact，不新增写面）。

alias 写入转 fact_commit
-------------------------------------------------------------------
``FACT_COMMIT_ENABLED=1`` 时，``_write_alias`` 经
``fact_commit.commit_alias`` 落 alias 条目（只调
``entity_model.add_entry('alias')``，quote/source/round 字段与旧路径同值）；
写前的拒绝校验（empty/known/too_long/limit）仍由 ``_alias_reject_reason``
在调用方先判，拒绝语义不变；``FACT_COMMIT_ENABLED=0``（显式回退）保留原
direct 路径。其他 alias 写口、提示词不在本次范围。

宪法依据：分工原则（程序只记条目，不判别名内容）/
AI 判断权保留（别名由扫描判定，提交器不猜）/ 开关法（关态零
commit_alias 调用，旧路径不变）/ 有序度（单条失败不阻断本轮登记）/
剃刀原理（复用 add_entry 单写口，不新增校验/状态/提示词）。

轮末 pending 对账 + 统一延迟效果重放
-------------------------------------------------------------------

· ``apply_mentions`` 与用户提案 alias 全部落定后，对账
  ``extraction.temp`` 里 ``kind=pending_entity / status=pending`` 的行：
  用 ``known_entities`` 的精确 name/alias 索引命中现有实体 →
  ``status="resolved"`` + ``entity_id`` + ``resolved_round``；
  未命中保持 pending。**不新建实体、不自动转正**。
· 对账之后（存在 gateway 时）可调 ``gateway.replay_deferred()``，把结果写报告
  ``deferred_replay``。这只是扫描内兼容触发；真实轮次的 S5 由 game_loop
  再统一兜底，扫描跳过/失败也结算。队列项绑定 session/round/intent_id，
  统一重放本轮可延迟的工具失败（item_not_registered /
  item_not_in_scene / place_not_registered），每个失败调用重放一次，失败不再
  入队、不循环。旧的 add_possession 专用重试队列/调用已删除。
宪法依据：分工原则（名称/别名精确相等是客观是否，程序只判，不碰叙事）/
AI 判断权保留（待确认是否转正仍由原生命周期裁决，本对账只记命中，不兜底
转正）/ 有序度（未命中保持 pending；重放失败只记报告，不循环，不阻断本轮）/
剃刀（复用 known_entities/_build_index 与 ToolGateway 统一延迟效果队列，
不新增状态类型、不按工具名写专用重试）/ 开关法（只在 ENTITY_SCAN 开态扫描
路径内发生：入队与重放均在该开态内，关态钩子直接返回，零调用）。

用户提案 pair alias
-------------------------------------------------------------------
mention 上可直接给出 ``user_alias`` / ``user_quote``（用户本轮话里提出的短
称呼 + 用户原话证据）。扫描送判时附【用户本轮话】；``judge`` / ``scan`` 透传
``player_input``。``apply_mentions`` 只把这对字段带进报告行（不改登记/坐标/
槽位/既有别名分支）；``scan_and_apply`` 在 ``apply_mentions`` 之后按 pair 写
alias：``user_quote`` 必须是本轮 ``player_input`` 的逐字子串，alias 非空且
不等于实体名，写入走 ``_write_alias`` 单点（重复/长度/上限照旧裁决），
无 pair 不写。structured_extraction 的最长公共子串桥已删除。
宪法依据：分工原则（哪些字面有据/是否同名是客观是否，程序校验；语义配对由
回检 AI 判断）/ AI 判断权保留（程序只校验客观条件，不预判、不补造 pair）/
有序度（单个 pair 校验不过只跳过，不阻断本轮登记）/ 剃刀原理（复用
_write_alias 单写口，删除无用桥）/ 开关法（只在 ENTITY_SCAN 开态扫描路径内
发生，关态钩子直接返回）。

否定/假设指代跳过
-------------------------------------------------------------------
mention 上标 ``negated``（bool）：称呼处于否定/假设/反事实/想象语境时为
true。程序只在解析层读取这个 AI 判断，``apply_mentions`` 对 negated=true
整条跳过——不建实体、不确认既有实体、不写别名、不写坐标/槽位，报告记
``negated_skipped`` 行与计数，并把这行排除在 mention log 之外（该日志供
grounding/backfill，否定指代不得经旁路补成实体）。negated 缺省/非 true
→ 原路径逐项不变；程序不做否定词表、不从文本猜否定（语义归回检 AI）。
宪法依据：分工原则（是否否定是语义判断，归 AI；程序只执行 AI 给出的客观
布尔）/ AI 判断权保留（程序不预判、不重新判定、不兜底）/ 有序度（缺省
false、单条跳过不阻断本轮）/ 剃刀原理（只加一个字段 + 一处跳过，不增
词表/状态/写面）/ 开关法（只在 ENTITY_SCAN 开态扫描路径内发生，关态
钩子直接返回，零读取零写入）。

回检状态接入
-------------------------------------------------------------------
扫描 JSON 顶层返回 ``status_changes``（``{code, kind, value, item_id,
quote}``），只在明确状态变化时输出。字段解析缺省为空；``apply_mentions``
对每条先校验 ``quote`` 必须是本轮叙事原文子串、``kind`` 必须是
``condition`` / ``equipment``，通过后写 ``coc.status.add_status``；不建
实体、不写物品栏、不改 placement。报告记 ``status_changes``（每条
action=applied/rejected + reason）、``status_changes_applied`` /
``status_changes_rejected`` 与计数。
宪法依据：分工原则（状态变化语义由回检 AI 判断，引文是否逐字有据、枚举
是否合法是客观是否，程序只校验）/ AI 判断权保留（程序不猜状态、不补写
引文、只执行 AI 给出的条目）/ 有序度（缺省空、单条拒绝不阻断本轮、失败
只记报告）/ 剃刀原理（复用 status 单写口，不新增实体/物品/坐标写面）/
开关法（只在 ENTITY_SCAN 开态扫描路径内发生，关态钩子直接返回）。

条目/实体边界
------------------------------------------------------------------
``kind=item`` 且 ``importance=ambient`` 且 ``parent_id`` 指向**现存 item 实体**
→ **不 create_entity**，改写 ``entity_model.add_entry(parent_id, "detail",
text, quote=text, source=MODULE_NAME, round=r)``；报告行 action=detail_added、
counts.detail_added 计数、details 列表留痕。不写别名、不改 placement、不绑
槽位（detail 不是可获取的独立 item）。parent 非 item / 无 parent 保持原路径。
宪法依据：分工原则（称呼是 AI 标出的指代，程序只把「父是现存 item」这一
客观类型事实记账，不判叙事）/ AI 判断权保留（程序不替 AI 决定部件内容与
归属，只按 AI 标注落账）/ 有序度（读父失败按非 item 回落原路径，单条失败
只影响该行）/ 剃刀原理（复用 add_entry 单写口，不建新实体/状态类型/枚举
外的写面）/ 开关法（只在 ENTITY_SCAN 开态、未命中新建分支内发生，关态
零读取零写入，旧 kind/有父非 item 路径逐字不变）。

语义边界兜底
------------------------------------------------------------------
· SCAN_SYSTEM 增加「独立世界实体 / 编号刻字 / 部件容器 / 误记 / 真别名」的
  判定顺序与示例；只有独立世界实体才可新建 item。
· 程序侧窄兜底：未登记 item 候选若已有 parent/slot，且称呼是编号/刻字
  （K-731/K-137 形态）或内袋/口袋等部件容器，父为现存 item → 走 detail，
  不建顶层 item；父不是现存 item → ambient_skipped，不建顶层 item。
· preferred_name 遇到编号/刻字形态不执行规范名替换（记
  preferred_name_blocked=code_or_engraving），回落既有 alias 路径。
· 不改 ENTITY_SCAN_ENABLED 缺省；关态零读取零写入；不新增写面。
宪法依据：分工原则（字面形态与父类型是程序可判的客观是否，语义主判仍在
回检 AI）/ AI 判断权保留（只按 AI 已给的 parent/slot 记账，不猜剧情，不
改一般物品名）/ 有序度（父不可用只跳过该条，不阻断本轮）/ 剃刀（复用
add_entry detail 单写口，不新增状态类型/写面；只多报告留痕键）/ 开关法
（只在扫描开态触发）。

编号单字与部件边界
-----------------------------------------------------------------
（``_is_code_or_engraving_name`` / ``_is_item_attribute_name`` /
``item_name_boundary_reason``）补窄模式，不改默认、不改工具/蓝图/callback：
· 单字母 ``[A-Za-z]`` 整名 → 编号/刻字（reason=code_or_engraving_not_entity）；
· 中文数字序列（一/七/三…）整名 → 刻字残片（同 reason）；
· ``缝``/``槽``（含缝口/槽口/接缝/盖缝/沟槽等）→ 部件/属性
  （reason=container_part_not_entity），不用任意子串以免误拦缝纫机/槽钢；
· 以「痕」结尾的属性名（痕/刻痕/三道浅痕…）→ item_attribute_not_entity；
· 独立物 ``板子``/木箱/背包/灰石不命中，仍可建 item。
（痕结尾与缝/槽部件形态由同一共享 helper 覆盖 mention_backfill，不新增分叉。）
mention_backfill 已复用同一 ``item_name_boundary_reason`` 入口，故自然覆盖，
不新增分叉判据；顶层守卫与父 detail 分支亦读同一 helper。
宪法依据：分工原则（称呼字面形态是程序可判的客观是否，语义主判仍在回检
AI）/ AI 判断权保留（只拦已观测到的窄形态，不猜剧情、不扩大词表到一般物品
名）/ 有序度（整名匹配避免误伤缝纫机等，单条跳过不阻断本轮）/ 剃刀（只扩
既有 helper 与常量，不新增状态类型/写面）/ 开关法（仅在 ENTITY_SCAN 开态
扫描路径内生效，关态零读取零写入）。

场景物品来源约束
-----------------------------------------------------------------
未命中新建分支里，``kind=item`` 的候选在 ``create_entity`` 前先做玩家输入
来源检查——把候选名称（及 AI 给的 ``alias_of`` 目标名）按 ``name_key``
（strip+casefold）同口径规范化，若出现在本轮 ``player_input``（同口径规范化）
则**不新建 item**（``action=ambient_skipped`` /
``boundary=item_from_player_input``），不 create_entity、不计 created、不写
identity/坐标/槽位/别名；与既有 ambient_skipped 同构（report 行 + counts +
汇总 trace）。仅 KP 叙事独立引入、未出现在玩家输入的新 item 才照旧创建；
已知 item/alias/detail/非 item 路径全部在其之前，逐项不变；``player_input``
为空时本检查不启用（旧行为）。
宪法依据：分工原则（玩家是否已说出该名是字面客观是否，程序可判；语义主判
仍在回检 AI）/ AI 判断权保留（只按名称字面命中跳过登记，不猜剧情、不改写
AI 标注）/ 有序度（单条跳过不阻断本轮，其余指代照常）/ 剃刀（复用已有
ambient_skipped 报告/计数/汇总 trace，不新增写面、开关或词表）/ 开关法
（只在 ENTITY_SCAN 开态扫描路径内发生，关态钩子直接返回，零读取零写入）。

实体归一与新地点
------------------------------------------------------------------
· A：回检 AI 在 mention JSON 上可给 ``preferred_name``（bool，缺省 false）。
  ``alias_of`` 命中现存 **item** 实体且 ``preferred_name=true`` 时：不新建
  实体；目标 item 的 canonical 名（core.name）替换为 mention text（同
  MAX_NAME_CHARS 截断口径）；旧 canonical 名经 ``_write_alias`` 单点写为
  alias，既有条目（含旧 identity）原样保留；报告记 ``preferred_name_applied``
  （行 + 列表 + counts）。非 preferred / 目标非 item / 读失败 → 逐项走原
  alias 路径（不猜、不改名）。
· B：``reconcile_pending_entities`` 接收本轮 ``narrative_text``：pending 且
  类型为 place 的条目，若 name 逐字出现在叙事原文里（且当前名册未命中）→
  经 ``state.create_entity('place', ..., source=entity_scan)`` 建立实体，
  标记 ``status=resolved`` + ``entity_id`` + ``resolved_round``；非 place
  pending 不自动登记（保持原精确命中/保留 pending 语义）。实体建立后
  ``scan_and_apply`` 可按兼容入口 ``gateway.replay_deferred()`` 重放本轮
  可延迟效果（place_not_registered → note_location 等）；真实轮次另由
  game_loop S5 统一兜底，二者共用 ToolIntent，不重复执行。
宪法依据：分工原则（preferred 是否更清晰是回检 AI 的语义判断，程序只执行
布尔并做客观检查；name 是否出现在叙事原文是字面客观是否）/ AI 判断权保留
（程序不预判新名、不自选 canonical、不自动登记非 place）/ 有序度（缺省
false、非 place 保持 pending、单条失败只记该条不阻断本轮）/ 剃刀（复用
_write_alias 单写口、create_entity 与既有 deferred 队列，不新增状态类型/
队列）/ 开关法（只在 ENTITY_SCAN 扫描路径内发生；关态钩子直接返回，
零读取零写入）。

实体指代解析层
------------------------------------------------------------------
统一候选目录 → 回检 AI 指代 → 程序按证据与候选状态写入：
· ``reference_resolution.candidate_catalog`` 统一 confirmed（已知实体）+
  pending（extraction.temp）；``scan_messages`` 注入【候选名单】（pending
  明确「待确认、不是事实」）；SCAN_SYSTEM/parse 增可选 ``candidate_id``
  （兼容旧 ``alias_of``）。
· 程序只按证据 + 候选状态执行：confirmed → 原 alias/preferred 路径；
  pending place 且有逐字证据 → 建 place、写 alias、标 resolved、记
  candidate_links；pending 非 place → 只记关联，不创建/不转正；无效 id /
  无证据 → 保持 pending、记 rejected。报告带 candidate_links /
  candidate_rejected（rejected 同指）。
· 旧 B 逐字门与 deferred replay 原路径不回归。
宪法依据：分工原则（指代语义归 AI，id/状态/证据是否成立归程序）/
AI 判断权保留（程序不猜指代、不兜底转正）/ 盲 AI 原则（候选名单只给
职责所需 ID/名字/类型/状态）/ 有序度（单条拒绝不阻断本轮）/
剃刀（复用 known_entities/create_entity/_write_alias/reconcile/deferred）/
开关法（只在 ENTITY_SCAN 开态扫描路径内发生，关态零读取零写入）。

地点准入第一切片
-------------------------------------------------------------------
· mention JSON 增可选 ``place_type``（region/site/room/threshold/micro）；
· 新建 place 分支（apply_mentions 的 pending 转正/新实体两支 +
  reconcile_pending_entities 的 pending place 新建）先过 resident 准入：
  仅 region/site/room 允许 create_entity("place")；micro/threshold/
  缺类型/未知类型不建，报告记 ``place_admission_skipped`` + counts +
  mention row，不伪造实体；
· ``PLACE_ADMISSION_ENABLED`` 缺省 1，显式 0 回退旧直接创建路径。
宪法依据：分工原则（类型准入是程序可判的客观规则，语义分类仍归回检 AI）/
AI 判断权保留（程序只按 AI 给出的 place_type 放行或跳过，不改写、不猜、
不补类型）/ 开关法（缺省 1，显式 0 逐项回退）/ 有序度（不可建只跳过该条，
不阻断本轮）/ 剃刀（复用既有 report/counts 与 create_entity 单写口，
不新增状态类型/写面，不改 place_tree）。
"""
from __future__ import annotations

import asyncio
import atexit
import copy
import json
import os
import re
import time
import weakref
from contextvars import ContextVar

import config  # noqa: E402  （开关 ENTITY_SCAN_ENABLED 运行时读——测试可 patch）
from engine import tool_proposal as _tp  # noqa: E402  （RoundChangeSet 唯一提交内核）
import coord_trace as _coord_trace  # noqa: E402  （实体入库留痕单写口；根模块，零 engine/coc import）
from coc import entity_model  # noqa: E402  （条目/卡唯一模型；条目写入走 add_entry）
from coc import reference_resolution as _reference_resolution  # noqa: E402  （候选目录/校验/链接辅助；不写状态）
from coc import place_tree as _place_tree  # noqa: E402  （统一地点准入判定源）
from coc import movement  # noqa: E402  （移动事件单源：词表/推断/记账）
from coc import status as _status  # noqa: E402  （统一状态唯一写口 add_status；只写 PC 状态，不建实体）
from coc import npc_pool as _npc_pool  # noqa: E402  （新登记 npc 取池中下一张 unused——只落卡侧绑定，不改名/不转写）
from engine import llm_scope as _llm_scope  # noqa: E402  （请求作用域优先，多实例同进程不串台）
from engine import extract_route as _extract_route  # noqa: E402  （统一提取-路由内核：world.entity schema）
from engine.json_extract import extract_json_object as _extract_json_object  # noqa: E402  （JSON 提取单源）

MODULE_NAME = "entity_scan"
ENTITY_EVENT_TYPE = _extract_route.WORLD_ENTITY_EVENT_TYPE
STATE_TYPE = "entity_scan"          # 报告落点（扩展类型，register_type 幂等）
REPORT_LAST_KEY = "last"
REPORT_ROUNDS_KEY = "rounds"
KEEP_ROUNDS = 20                    # 报告保留轮数（够回看 + 防无限膨胀）
# ---- mention log（扫描指代旁路记录，供后续 grounding/backfill；不改扫描决策）----
MENTION_LOG_TYPE = "mention_log"
MENTION_LOG_KEY = "entries"
MENTION_LOG_TYPE_DESC = (
    "扫描指代记录（round/name/normalized/quote/span/scene/kind/status；"
    "同 normalized+scene 去重，上限 200 滚动）")
MAX_MENTION_LOG = 200               # 上限（滚动淘汰最旧）
MENTION_LOG_STATUS_OPEN = "open"    # 新记录状态（只写 open；补正/拒收不在本模块）

# ---- 轮末 pending 对账（extraction.temp）----
EXTRACTION_TYPE = "extraction"
EXTRACTION_TEMP_KEY = "temp"
PENDING_KIND_ENTITY = "pending_entity"
PENDING_STATUS_PENDING = "pending"
PENDING_STATUS_RESOLVED = "resolved"

# 指代类别（person/place/item/org）
KIND_PERSON, KIND_PLACE, KIND_ITEM, KIND_ORG = "person", "place", "item", "org"
KINDS = (KIND_PERSON, KIND_PLACE, KIND_ITEM, KIND_ORG)
KIND_UNKNOWN = "unknown"            # 枚举外归这里（不丢指代，只是不细分）

# place_type 五类；只有 region/site/room 是可驻留 place，可新建 place 实体。
PLACE_TYPES = _place_tree.PLACE_TYPES
PLACE_RESIDENT_TYPES = _place_tree.RESIDENT_TYPES

# 只收「已观测到的编号/刻字、属性名、部件/容器」窄模式，不把一般物品名当属性；
# 这是程序侧最小兜底，语义判定仍由 SCAN_SYSTEM 的回检 AI 负责。
ITEM_ATTRIBUTE_CUES = (
    "编号", "刻字", "刻痕", "铭文", "序列号", "字样",
)
# 属性名（痕/刻痕/细痕/印记…）另收窄词；以「痕」结尾的称呼（痕/刻痕/浅痕/
# 三道浅痕…）按痕类属性拦，不按任意子串，避免误拦名称中段含「痕」的独立物品。
ITEM_ATTRIBUTE_NAME_CUES = (
    "刻痕", "细痕", "断痕", "划痕", "擦痕", "凹痕", "裂痕", "痕迹",
    "印记", "印痕", "印子", "浅印", "刻印",
)
ITEM_ATTRIBUTE_NAME_EXACT = ("痕",)
ITEM_PART_CONTAINER_CUES = (
    "内袋", "口袋", "暗袋", "夹层", "衬里", "袖子", "袖口",
    "领口", "下摆", "拉链", "纽扣", "扣子", "帽兜",
)
# （缝口/槽口/接缝/盖缝/沟槽…）按部件拦；不用任意子串，避免误拦「缝纫机」
# 「槽钢」这类独立物品。
ITEM_PART_NAME_RE = re.compile(r"(?:[缝槽]$|^[缝槽][口沿隙])")
ITEM_CONTAINER_PARENT_CUES = (
    "背包", "内袋", "口袋", "袋子", "箱子", "盒子", "柜子", "抽屉",
)
# 只认「1-2 个字母 + 3-4 位数字」的编号（K-731/K-137）与纯数字/时刻；
# 不匹配 AK-47 这类只有 2 位数字的常见物品型号。
CODE_OR_ENGRAVING_RE = re.compile(
    r"^(?:[A-Za-z]{1,2}[-_ ]?\d{3,4}|\d{3,}|\d{1,2}:\d{2})$")
# 单字母编号（K/A/x…）与中文数字序列（七/三/一…）是刻字残片，按整名匹配。
SINGLE_LETTER_RE = re.compile(r"^[A-Za-z]$")
CHINESE_NUMERAL_RE = re.compile(r"^[零〇一二三四五六七八九十百千万亿两]+$")

# 类别 → 实体类型（StateStore.ENTITY_ID_PREFIX 只有 pc/npc/item/place/unknown）。
# org（组织/团体/机构）在实体表没有对应类型 → 落 unknown；原始类别留在报告里，
# 后续若要升格成独立类型，按新类型名扩展即可（不改本映射的语义面）。
KIND_TO_ETYPE = {
    KIND_PERSON: "npc",
    KIND_PLACE: "place",
    KIND_ITEM: "item",
    KIND_ORG: "unknown",
    KIND_UNKNOWN: "unknown",
}

MAX_MENTIONS = 24                   # 单轮指代上限（防实体爆炸；超出记 truncated）
MAX_NAME_CHARS = 20                 # 新建实体名上限（与 register_entity name[:20] 同口径）
MAX_TEXT_CHARS = 6000               # 送判正文上限（超长只判前段，报告标 truncated）
# ---- M3 重复/别名收口（程序只管客观是否：同一个规范化名不重复建；别名有界）----
MAX_ALIASES_PER_ENTITY = 3          # 每实体别名上限（core.aliases + alias 条目，去重后）
MAX_ALIAS_CHARS = 20                # 别名长度上限（规范化后字符数；超限拒绝，不截断）

# ---- 场景坐标 ----
IMPORTANCE_LEVELS = entity_model.IMPORTANCE_LEVELS   # major/minor/ambient（模型单源）
DEFAULT_IMPORTANCE = "minor"        # 非 place 新实体的缺省重要度
PLACE_DEFAULT_IMPORTANCE = "major"  # 场景本身缺省 major
MAX_SLOT_CHARS = entity_model.MAX_SLOT_CHARS

# ---- 实体证据链 ----
EVIDENCE_QUOTE_MAX = 20             # quote 片段上限（字）；超出按窗口截
EVIDENCE_BREAKS = "。！？!?；;\n\r"  # 句子边界（取「触发该实体的叙事句」用）
SCENE_TYPE = "scene"                # 扩展类型：当前场景指针（entity_scan 维护）
SCENE_ACTIVE_KEY = "active"

# ---- 场景显式切换门 ----
# 玩家输入含任一子串即视为移动意图（不推断、不做语义分类）。词表单源在
# coc/movement（内容/顺序一字不改），此处 re-export 保持旧引用面
# （`entity_scan.MOVE_INTENT_WORDS` / `has_move_intent`）可用。
MOVE_INTENT_WORDS = movement.MOVE_INTENT_WORDS

SCAN_TEMPERATURE = 0.0
SCAN_MAX_TOKENS = 600               # 首次输出预算（默认不变；截断后由重试递增）
# 封顶 2400（默认三次预算 600 → 1200 → 2400），控制最坏成本。自定义 max_tokens
# 高于上限时只增不减（cap = max(配置值, cap)）。
SCAN_RETRY_MAX_TOKENS = 2400
SCAN_TIMEOUT = 12.0                 # 单次超时（秒）——超时即记 error 放行
SCAN_ATTEMPTS = 3                   # JSON/schema 不通过最多重发 2 次；超时/异常不重发（保留 nudge）
SCAN_RETRY_NUDGE = "\n只输出 JSON，不要任何其他文字、不要解释。"

# ---- 异步补池 ----
# 目标张数不在本模块复制：由 `npc_pool_generator.TARGET_UNUSED`（= 开池 5 张）单源。
REPLENISH_TRACE_MODULE = "npc_pool_generator"
# 同池最多 1 个补池任务：键 = id(state)。任务存活期间强引用 state，故键不会复用；
# done 回调里清账。只存在本进程内，不落状态、不跨进程。
_REPLENISH_TASKS: dict[int, asyncio.Task] = {}
# 每个池最近一次补池任务汇总（WeakKey：池被回收即丢，不拖住状态）。
_REPLENISH_LAST = weakref.WeakKeyDictionary()

# 引号/括号/句读剥离集（称呼两端常有「」『』“”、句读）
_TRIM_CHARS = (" \t\r\n\u3000「」『』“”\"'‘’《》〈〉()（）[]【】{}"
               ",，.。;；:：!！?？、…—-–")

SCAN_SYSTEM = (
    "你是跑团叙事文本的实体指代标注器。只做标注：不写叙事、不改写文本、不判断剧情、"
    "不决定任何登记。\n"
    "先按下面的顺序判边界，再填字段：\n"
    "  1) 只有可独立指称、可独立持有/移动/使用/拥有自身状态的世界实体，才可标成需要"
    "新建的 item；人/地点/组织同理。\n"
    "  2) 编号、刻字、刻痕、铭文、序列号、颜色、材质、尺寸、状态、描述、代词，以及"
    "依附在某件已有物品上的部件/容器（如外套的内袋、口袋、夹层），都不是独立世界实体，"
    "不新建 item。\n"
    "  3) 这些依附性指代若必须标出，必须同时给 parent_text（父物品的称呼）+ slot"
    "（父物品上的位置/部位）+ importance=ambient；程序把它记为该父物品的 detail，"
    "不是顶层 item，也不得成为持有物。父物品尚未登记或解析不到时，不要凭它新建顶层 "
    "item（可先不标，或只保留 parent_text）。\n"
    "  4) K-731 是「铜牌」上的刻字/编号：若标，text=K-731、kind=item、parent_text=铜牌、"
    "slot=背面、importance=ambient、preferred_name=false、alias_of 留空；它是铜牌的 "
    "detail，不是独立 held item，也不是规范名。\n"
    "  5) K-137 是角色误记/错误认知（例如把铜牌上的编号记错）：属于否定/反事实/想象"
    "语境，negated=true 或直接不标；不得登记为世界 item，不得当成 K-731 的别名或规范名。\n"
    "  6) 内袋、口袋、夹层等作为外套部件/容器时，parent_text=外套、slot=内袋/口袋、"
    "importance=ambient，挂在父物品上；不得标成独立 held item 或放入 possessions。"
    "只有独立可拿取的容器（如单独的一只袋子）才按独立 item 标。\n"
    "  7) 同一实体只是换了叫法（真别名）时，text 照原文，alias_of 填【已知名单】/"
    "【候选名单】里对应的实体；不新建条目。别名不是新实体；只有整件物品更清晰准确的"
    "天然短名才可 preferred_name=true。\n"
    "  8) preferred_name 只用于同一件完整物品更清晰准确的规范短名（如「手电」「骨头」）；"
    "编号、刻字、颜色/质地/形状/状态堆叠描述（如「虫蜕状褐色小段」）、部件/容器名都不是"
    "规范名，一律 false。\n"
    "从【叙事文本】里标出所有实体指代（人、地点、物品、组织），每条给十二项信息：\n"
    "  text —— 文本里出现的那个称呼本身（照原文摘出，不改写、不补全、不合并）；\n"
    "  kind —— person（人）/ place（地点）/ item（独立物品；编号/刻字/部件/容器/"
    "描述不算独立物品）/ org（组织、团体、机构）；\n"
    "  place_type —— kind=place 时可选标注（其他 kind 留空）：region（城区/郊野等"
    "大区域）/ site（独立场所/建筑/院落）/ room（可驻留房间/室内空间）/ "
    "threshold（门口、台阶、门槛、梯口等通道/边界构件）/ micro（墙角、缝隙、桌面、"
    "部件等依附性微地点）；region/site/room 是可驻留地点，threshold/micro 是附属"
    "通道/微地点；拿不准可留空；\n"
    "  alias_of —— 如果这个称呼指的是【已知名单】里某个名字（同一个人/物/地/组织的"
    "另一种叫法），填名单上的那个名字（照抄名单里的名字，不要填称呼本身）；"
    "否则填空字符串。真别名才这样标；编号/刻字/部件/容器不是别名。\n"
    "  candidate_id —— 如果这个称呼指的是【候选名单】里的某个候选（已确认候选的 id "
    "或待确认候选的 temp_id），填那个候选 ID（照抄名单里的 ID，不要编造）；"
    "没有把握或名单里没有就填空字符串。候选名单标「待确认」的只是待确认、"
    "不是既成事实：你只指认这个称呼对应哪个候选，不决定登记或转正。\n"
    "  preferred_name —— 当 alias_of 指向【已知名单】里的某个名字、且本条 text 是"
    "同一个物品（整件）更清晰准确的规范称呼时填 true（程序会把这个物品的规范名"
    "改为 text，旧名保留为别名）；否则填 false；缺省 false。"
    "规范名（canonical）只取玩家会说的自然短名（如「手电」「骨头」）；编号/刻字、"
    "颜色/质地/形状/状态的堆叠描述（如「虫蜕状褐色小段」）不是规范名，"
    "描述性指代不填 true（保持 false），描述归正文/说明，不提升为规范名。\n"
    "  importance —— major（重要、会跨场景延续的人或物）/ minor（本场普通具名）/ "
    "ambient（场景里的陈设、小物件、背景物，如桌上的灯、墙上的画；依附在父物品上的"
    "刻字/部件/容器必须用 ambient，走 detail）；\n"
    "  parent_text —— 这个指代依附的父实体的称呼（照抄已知名单或正文里的叫法）；"
    "依附性 detail 必填；独立物品也可用它表达所在容器/场景位置，不改变其独立 item "
    "身份；ambient 必填，其余可空；\n"
    "  slot —— 这个指代在父实体上的位置/部位（如「背面」「内袋」「口袋」「桌上」"
    "「墙上」「门口」），可空；\n"
    "  identity_slot —— 这个指代承担的**身份槽位/角色**（如「银怀表保管人」"
    "「灯塔看守」「茶馆掌柜」）：是他在故事里占的那个身份，不是他所在的地点；"
    "没有明确身份就填空字符串；\n"
    "  slot_evidence —— 支撑该身份槽位的原文片段（照抄原文里点明这个身份的句子），"
    "没有就空。\n"
    "  user_alias —— 如果【用户本轮话】里用户自己给这个指代提出了一个短称呼/叫法，"
    "而【叙事文本】里 KP 把它具体化/落成了这个实体，填用户提案的那个短称呼"
    "（照抄用户原话里的称呼）；否则填空字符串；\n"
    "  user_quote —— 支撑 user_alias 的用户原话片段（必须逐字摘自【用户本轮话】，"
    "照抄）；没有就空。\n"
    "  negated —— 这个称呼是否处于否定、假设、反事实、想象或角色误记/错误认知语境"
    "（正文里并不存在、没有发生、只是被否认、想象或记错的）：是填 true，否填 false；\n"
    "只标具名或带有独一无二辨识信息的指代（有名有姓、有专属称呼的）；"
    "「他」「那个女人」「他们」这类纯代词不标。"
    "颜色/质地/形状/状态堆叠的描述性短语（如「虫蜕状褐色小段」）本身不是名字："
    "没有名字、只是描述的东西不当作具名实体标出，不硬造复合名；"
    "若它确指【已知名单】里的实体，照常用 text/alias_of 标注，但 preferred_name "
    "保持 false。\n"
    "名单里已有的名字也要标（text 照原文写，alias_of 留空）。\n"
    "另外，如果【叙事文本】里明确发生了状态变化（如有人中毒、某件装备已脱、"
    "某状态已解除），在 status_changes 里列出；只在明确状态变化时输出，"
    "没有就输出空数组 []。每条状态变化给五项：\n"
    "  code —— 状态名/代码（如「中毒」「右鞋已脱」）；\n"
    "  kind —— condition（状态/条件）或 equipment（装备状态）；\n"
    "  value —— 状态值（通常 true）；\n"
    "  item_id —— 相关物品实体 id（没有就空字符串；只填已知 id，不新建物品）；\n"
    "  quote —— 支撑这次状态变化的**叙事原文逐字片段**（照抄原文，"
    "不得改写、不得编造）；\n"
    "另外，如果【叙事文本】里明确说明玩家原本持有的某件物品已经丢失、遗失、"
    "被夺走、被拿走或不再在玩家身上（必须发生在【叙事文本】里；不能从"
    "【用户本轮话】抽取，也不能只从 state 状态词/装备状态文字推断），"
    "在 item_losses 里列出；只在明确发生时输出，没有就输出空数组 []。"
    "每条给两项：\n"
    "  item_name —— 该物品在【已知名单】中的名字（照抄名单里的名字）；"
    "名单里没有就照叙事原文写物品名；\n"
    "  quote —— 支撑这次丢失/移除的**叙事原文逐字片段**（照抄原文，"
    "不得改写、不得编造）；\n"
    '输出 JSON：{"mentions":[{"text":"...","kind":"person|place|item|org",'
    '"place_type":"region|site|room|threshold|micro",'
    '"alias_of":"","candidate_id":"","preferred_name":false,'
    '"importance":"major|minor|ambient","parent_text":"",'
    '"slot":"","identity_slot":"","slot_evidence":"",'
    '"user_alias":"","user_quote":"","negated":false}],'
    '"status_changes":[{"code":"...","kind":"condition|equipment","value":true,'
    '"item_id":"","quote":"..."}],'
    '"item_losses":[{"item_name":"...","quote":"..."}]}；'
    "不写别的、不要解释。"
)


# ============================================================
# 当前 llm 取值（与 coc/attr_gate 同款：请求作用域优先，bind_llm 全局兜底）
# ============================================================
_LLM = None


def bind_llm(llm) -> None:
    """装配时绑定主 llm 实例（coc/assembly 注入同一实例，零旁路）。"""
    global _LLM
    _LLM = llm


def _llm_now():
    """当前该用的 llm：请求作用域（llm_scope）优先，无作用域回退 bind_llm。"""
    _scoped = _llm_scope.get_current()
    return _scoped if _scoped is not None else _LLM


# ============================================================
# 文本归一 / 提示词 / 解析（纯函数，便于直测）
# ============================================================
def normalize_mention(text: str) -> str:
    """称呼归一：去两端空白 + 剥引号/括号/句读。

    只做「同一个称呼的书写差异」归一，不做近义归并（近义归并是 AI 的别名
    指认职责，程序不猜）。
    """
    return str(text or "").strip().strip(_TRIM_CHARS).strip()


def name_key(text: str) -> str:
    """规范化匹配键：normalize_mention（含 strip）+ casefold。

    仅用于程序侧「是不是同一个名字/别名」的相等判断（大小写/两端空白差异
    视为同一称呼）；不做近义归并（那是 AI 的别名指认职责，程序不猜）。
    """
    return normalize_mention(text).casefold()


def _as_bool(value) -> bool:
    """解析 AI 的布尔字段（negated）：bool 原样；'true'/'1'/'yes' 为真；
    缺省/None/其他文本一律 false（缺省兼容）。

    只看 AI 给出的布尔值，不从称呼文本里猜否定（分词/词表是语义判断，
    归回检 AI；程序只执行，见模块头注「否定/假设指代跳过」）。
    """
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        return value.strip().lower() in ("true", "1", "yes")
    if isinstance(value, (int, float)):
        return bool(value)
    return False


def _is_code_or_engraving_name(text: str) -> bool:
    """编号/刻字类称呼的窄判定（仅用于 detail/preferred_name 兜底）。

    语义主判在回检 AI；这里只拦已观测到的编号/刻字形态，避免把整件物品
    的规范名改成刻号。普通自然短名（「手电」「骨头」）返回 False。
    """
    s = normalize_mention(text)
    if not s:
        return False
    if any(cue in s for cue in ITEM_ATTRIBUTE_CUES):
        return True
    if SINGLE_LETTER_RE.match(s) or CHINESE_NUMERAL_RE.match(s):
        return True
    return bool(CODE_OR_ENGRAVING_RE.match(s))


def _is_item_part_or_container_name(text: str) -> bool:
    """外套内袋/口袋/缝/槽等部件、容器称呼的窄判定（不判剧情，只看称呼字面）。"""
    s = normalize_mention(text)
    if not s:
        return False
    if ITEM_PART_NAME_RE.search(s):
        return True
    return any(cue in s for cue in ITEM_PART_CONTAINER_CUES)


def _is_item_attribute_name(text: str) -> bool:
    """属性名（痕类结尾/刻痕/细痕/印记…）的窄判定；不把独立物品/容器当属性。"""
    s = normalize_mention(text)
    if not s:
        return False
    if any(cue in s for cue in ITEM_ATTRIBUTE_NAME_CUES):
        return True
    # 以「痕」结尾的称呼（痕/三道浅痕/三道浅浅的痕/弧痕…）都是痕类属性名；
    # 不按任意子串，避免误拦名称中段含「痕」的独立物品。
    if s.endswith("痕"):
        return True
    return s in ITEM_ATTRIBUTE_NAME_EXACT


def item_name_boundary_reason(text: str) -> str:
    """共享 item 名称边界 → 明确 reason；空串表示不命中（可继续）。

    三类：附属容器/部件（含缝/槽/缝口/槽口）、属性名、编号/刻字（含单字母
    与中文数字序列残片）。只判称呼字面，不判剧情；独立物品/独立容器（灰石/
    木箱/背包/板子等）不命中。
    """
    s = normalize_mention(text)
    if not s:
        return ""
    if _is_item_part_or_container_name(s):
        return "container_part_not_entity"
    if _is_item_attribute_name(s):
        return "item_attribute_not_entity"
    if _is_code_or_engraving_name(s):
        return "code_or_engraving_not_entity"
    return ""


def _is_attribute_detail_mention(text: str, kind: str, parent_text: str,
                                 slot: str) -> bool:
    """未登记的 item 候选是否应走父物品 detail（有 parent/slot 才兜底）。

    编号/刻字要求有 parent_text 且父不是容器（避免把放在背包里的 AK-47
    这类独立物品折叠成 detail）；内袋/口袋等部件容器、属性名允许只看 slot。
    """
    if str(kind or "") != KIND_ITEM:
        return False
    parent = normalize_mention(parent_text)
    pos = normalize_mention(slot)
    if not (parent or pos):
        return False
    if _is_item_part_or_container_name(text):
        return True
    if _is_item_attribute_name(text):
        return True
    if not parent or not _is_code_or_engraving_name(text):
        return False
    return not any(cue in parent for cue in ITEM_CONTAINER_PARENT_CUES)


def _known_lines(known: list[dict]) -> str:
    """已知名单渲染：`- 名字` / `- 名字（别名：a、b）`（不给 id——程序侧对账）。"""
    lines: list[str] = []
    for e in known or []:
        if not isinstance(e, dict):
            continue
        name = normalize_mention(e.get("name"))
        if not name:
            continue
        aliases = [normalize_mention(a) for a in (e.get("aliases") or [])]
        aliases = [a for a in aliases if a]
        line = f"- {name}"
        if aliases:
            line += "（别名：" + "、".join(dict.fromkeys(aliases)) + "）"
        lines.append(line)
    return "\n".join(lines) if lines else "（空）"


def _candidates_from_known(known: list[dict]) -> dict:
    """旧调用未传 candidates 时，用 known 组装 confirmed 候选（不读状态）。"""
    confirmed: list[dict] = []
    for e in known or []:
        if not isinstance(e, dict):
            continue
        name = normalize_mention(e.get("name"))
        eid = str(e.get("id") or "").strip()
        if not name:
            continue
        aliases = [normalize_mention(a) for a in (e.get("aliases") or [])]
        confirmed.append({
            "id": eid,
            "name": name,
            "aliases": [a for a in aliases if a and a != name],
            "type": str(e.get("type") or "").strip().lower(),
            "status": "confirmed",
        })
    return {"confirmed": confirmed, "pending": []}


def scan_messages(text: str, known: list[dict], player_input: str = "",
                  candidates: dict | None = None) -> list[dict]:
    """构造判定消息（system + user）；纯函数，无副作用。

    【候选名单】来自 reference_resolution.candidate_catalog（confirmed +
    pending）；未传 candidates 时用 known 组装 confirmed（不读状态），
    保持旧调用可用。pending 在渲染中明确标「待确认、不是事实」。
    【用户本轮话】仅作 user_alias/user_quote 的逐字原文依据；缺省空串时
    仍输出该段（为空），提示词结构保持稳定。
    """
    cat = candidates if isinstance(candidates, dict) else _candidates_from_known(known)
    cand_block = _reference_resolution.render_candidates(cat)
    user = (f"【已知名单】\n{_known_lines(known)}\n\n"
            f"{cand_block}\n\n"
            f"【用户本轮话】\n{str(player_input or '')}\n\n"
            f"【叙事文本】\n{str(text or '')}")
    return [{"role": "system", "content": SCAN_SYSTEM},
            {"role": "user", "content": user}]


# ---- 地点准入第一切片：place_type 解析 / 准入判定（委托 place_tree 单源）----
def place_admission_enabled() -> bool:
    """``PLACE_ADMISSION_ENABLED``（运行时读，缺省 1；测试可 patch）。"""
    return _place_tree.place_admission_enabled()


def _normalize_place_type(value) -> str:
    """place_type 归一：只收字符串，去两端空白 + 小写；缺省/非字符串 → ""。

    不把枚举外值猜成某类（保留原值由准入侧判 unknown），不补造类型。
    """
    return _place_tree.normalize_place_type(value)


def place_admission_decision(place_type: str) -> tuple[bool, str]:
    """resident 准入：仅 region/site/room 放行；其余返回 (False, reason)。"""
    decision = _place_tree.place_admission(place_type)
    return bool(decision.get("allowed")), str(decision.get("reason") or "")


def _place_admission_decision(place_type: str) -> tuple[bool, str]:
    """兼容旧名：委托 ``place_admission_decision``。"""
    return place_admission_decision(place_type)


def _create_place_via_scene_graph(state, name, *, place_type: str,
                                  round_no: int, kp_text: str,
                                  current_id: str = "") -> str:
    """entity_scan 新建 place 的统一出口。

    · 默认（``PLACE_ADMISSION_ENABLED=1``）：调 ``scene_graph.ensure_place``
      （带 place_type/current/round/kp 文本）；``PLACE_TREE_ENABLED=1`` 时由其
      内部走 ``place_tree.create_node`` 唯一内核，显式 0 时回落旧建点内核；
    · 显式 ``PLACE_ADMISSION_ENABLED=0``：旧路径回退，直接 ``state.create_entity``；
    · 本函数只封装调用，不复制建点/准入逻辑；建不出 → ""（调用方按未创建处理）。
    """
    s = str(name or "").strip()[:MAX_NAME_CHARS]
    if not s:
        return ""
    if not place_admission_enabled():
        return str(state.create_entity(
            KIND_TO_ETYPE[KIND_PLACE],
            {"core": {"name": s}},
            source=MODULE_NAME, round_no=round_no) or "")
    try:
        from coc import scene_graph as _sg
        graph = _sg.load_graph(state)
        res = _sg.ensure_place(
            state, graph, s, int(round_no or 0), str(kp_text or ""),
            request_text="", current_id=str(current_id or ""),
            source=MODULE_NAME, place_type=_normalize_place_type(place_type))
    except Exception:      # noqa: BLE001 - 单条失败不阻断本轮
        return ""
    if not isinstance(res, dict):
        return ""
    return str(res.get("id") or "")


def _raw_place_type_rows(raw: str) -> list[dict]:
    """从 LLM 原始 JSON 的 mentions[] 抽 place_type（与解析层同序）。

    只保留 ``parse_world_entity_scan`` 会保留的条目（dict 且 text 归一非空）；
    返回 ``[{text, place_type, explicit_quote}]``。统一内核不保留未知字段，
    本模块自己按原 JSON 补回 place_type——只读，不改任何状态。
    """
    obj = _extract_json_object(str(raw or ""))
    if not obj:
        return []
    try:
        data = json.loads(obj)
    except (TypeError, ValueError):
        return []
    if not isinstance(data, dict):
        return []
    items = data.get("mentions")
    if not isinstance(items, list):
        return []
    rows: list[dict] = []
    for it in items:
        if not isinstance(it, dict):
            continue
        text = normalize_mention(it.get("text"))
        if not text:
            continue
        rows.append({
            "text": text,
            "place_type": _normalize_place_type(it.get("place_type")),
            "explicit_quote": str(it.get("quote") or "").strip(),
        })
    return rows


def _attach_place_types(mentions: list[dict], raw: str, kp_text: str) -> None:
    """把原 JSON 的 place_type 按序补回 world.entity proposal payload。

    与 ``_world_entity_parse`` 同口径跳过「显式 quote 非原文」的条目；
    长度对不上就不猜（留缺失 → 准入侧按缺类型不建），不静默错配。
    """
    if not isinstance(mentions, list):
        return
    rows = _raw_place_type_rows(raw)
    if not rows:
        return
    valid = [
        row for row in rows
        if not (row.get("explicit_quote")
                and not _extract_route.quote_verbatim(
                    row["explicit_quote"], kp_text))
    ]
    if len(valid) != len(mentions):
        return
    for mention, row in zip(mentions, valid):
        if isinstance(mention, dict):
            mention["place_type"] = row.get("place_type", "")


def _parse_status_change_rows(raw_changes) -> list[dict]:
    """解析 status_changes 数组（委托统一内核 world.entity 解析，单源）。

    缺省/非 list → []；单条非 dict 丢弃；非法 kind 不在这里丢——保留到
    apply 侧校验并记 reject 原因，保证报告能看到「拒绝」。
    """
    return _extract_route.parse_world_entity_status_changes(raw_changes)


def parse_status_changes(raw: str) -> list[dict]:
    """解析 LLM 原文顶层的 ``status_changes``；无 JSON / 缺省 / 非法 → []。"""
    obj = _extract_json_object(raw)
    if not obj:
        return []
    try:
        data = json.loads(obj)
    except (json.JSONDecodeError, TypeError):
        return []
    if not isinstance(data, dict):
        return []
    return _parse_status_change_rows(data.get("status_changes"))


def parse_scan(raw: str) -> tuple[list[dict], list[dict], str]:
    """解析 LLM 原文 → (mentions, status_changes, error)。

    mentions 元素 ``{text, kind, place_type, alias_of, candidate_id,
    preferred_name, importance, parent_text, slot, identity_slot, slot_evidence,
    user_alias, user_quote, negated}``
    （text 未归一，保留原文；place_type 可选，统一内核不保留未知字段，
    本模块按原 JSON 同序补回，缺省空串；candidate_id 与 alias_of 同口径归一、
    缺省空串，alias_of 兼容保留；importance 非法/缺省 → ""，由落账侧按实体
    类型取缺省，不替 AI 补判断；slot=位置，identity_slot=身份槽位，两者独立
    解析；user_alias 按称呼归一，user_quote 只去两端空白、保留原字供程序做
    「是否玩家输入逐字子串」校验；preferred_name 缺省/非布尔真值 → false；
    negated 缺省/非布尔真值 → false）；
    status_changes 元素 ``{code, kind, value, item_id, quote}``（缺省/非 list
    → []，单条非 dict 丢弃；kind 保留原值由 apply 校验合法性）；
    任何不合法（无 JSON / 非对象 / mentions 非列表）→ ([], [], error)，
    单条非 dict 或 text 为空 → 丢弃该条（不猜测、不补造）。
    """
    # 解析委托统一内核 world.entity schema（单源）：字段/枚举/缺省口径与旧
    # parse_scan 一致；程序侧 apply 语义不变。
    mentions, changes, err = _extract_route.parse_world_entity_scan(raw)
    if not err and mentions:
        rows = _raw_place_type_rows(raw)
        if len(rows) == len(mentions):
            for mention, row in zip(mentions, rows):
                if isinstance(mention, dict):
                    mention["place_type"] = row.get("place_type", "")
    return mentions, changes, err


def parse_mentions(raw: str) -> tuple[list[dict], str]:
    """旧接口：只取 mentions（2 元组）；status_changes 走 ``parse_scan`` /
    ``parse_status_changes``，保持既有调用方解包不变。"""
    mentions, _changes, err = parse_scan(raw)
    return mentions, err


def _build_index(known: list[dict]) -> tuple[dict[str, str], dict[str, str]]:
    """已知名单 → (名字索引, 别名索引)，键为 name_key（strip+casefold）；
    值均为 entity_id；先到先得（首个登记为准）。

    名字索引优先于别名索引：一个词同时是 A 的名字、B 的别名时按名字走（精确名
    比别名硬），别名索引里不再收录已是某实体的名字（防歧义命中）。
    """
    by_name: dict[str, str] = {}
    by_alias: dict[str, str] = {}
    for e in known or []:
        if not isinstance(e, dict):
            continue
        eid = str(e.get("id") or "").strip()
        key = name_key(e.get("name"))
        if not eid or not key:
            continue
        by_name.setdefault(key, eid)
    for e in known or []:
        if not isinstance(e, dict):
            continue
        eid = str(e.get("id") or "").strip()
        if not eid:
            continue
        for a in (e.get("aliases") or []):
            alias = name_key(a)
            if alias and alias not in by_name:
                by_alias.setdefault(alias, eid)
    return by_name, by_alias


def known_entities(state, failures: dict | None = None) -> list[dict]:
    """从状态库组装 known：`[{id, name, aliases}]`。

    · name 取实体登记身份 core.name（白名单/事实清单同源）；
    · aliases = core.aliases（若有，防御读）+ entity_entry 里 kind=alias 的条目
      content（本模块写的别名条目，append-only，是别名的主来源）。
    读不到/坏档一律当没有（有序度：不为读失败制造新故障）。

    条目读改逐行 try——单行坏只丢该行，不再让一个实体整批别名消失；
    失败计数写 ``failures["alias_read_failed"]`` 并留模块位
    （``entity_model.last_read_failures``），名册结构不变。
    """
    out: list[dict] = []
    try:
        entities = state.list_entities(only_world=False)
    except Exception:      # noqa: BLE001 - 只读防呆：读不到就当没有
        entity_model._note_read_failure(failures, "alias_read_failed")
        return out
    failed = 0
    for ent in entities or []:
        if not isinstance(ent, dict):
            continue
        eid = str(ent.get("id") or "").strip()
        if not eid:
            continue
        core = ((ent.get("data") or {}).get("core") or {})
        name = normalize_mention(core.get("name"))
        aliases: list[str] = []
        raw_core_aliases = core.get("aliases")
        if isinstance(raw_core_aliases, (list, tuple)):
            aliases.extend(normalize_mention(a) for a in raw_core_aliases)
        sub: dict = {}
        try:
            for row in entity_model.list_entries(state, eid, failures=sub):
                if row.get("kind") == "alias":
                    aliases.append(normalize_mention(row.get("content")))
        except Exception:      # noqa: BLE001 - 条目读失败不影响名字匹配
            failed += 1
        failed += int(sub.get("entry_row_failed") or 0)
        failed += int(sub.get("entry_rows_bad") or 0)
        aliases = [a for a in dict.fromkeys(aliases) if a and a != name]
        out.append({"id": eid, "name": name, "aliases": aliases})
    if failed:
        entity_model._note_read_failure(failures, "alias_read_failed", failed)
    return out


# ============================================================
# 程序侧：匹配 → 登记（唯一写入面）
# ============================================================
def _ensure_type(state) -> None:
    """注册报告类型 + 场景指针类型（幂等；均扩展类型，不进冻结表）。"""
    state.register_type(
        STATE_TYPE, version=1,
        description="回检实体指代扫描报告（last/rounds；只读报告，不参与叙事）")
    state.register_type(
        SCENE_TYPE, version=1,
        description="当前场景指针（entity_scan 维护：最近匹配的 place 实体）")
    state.register_type(
        MENTION_LOG_TYPE, version=1, description=MENTION_LOG_TYPE_DESC)


def get_active_scene(state) -> dict:
    """读当前场景指针 ``{entity_id, name, round}``；无记录/坏档 → 空值（不抛）。"""
    try:
        raw = state.get_data(SCENE_TYPE, SCENE_ACTIVE_KEY, None)
    except Exception:      # noqa: BLE001 - 只读防呆
        raw = None
    if isinstance(raw, dict):
        try:
            r = int(raw.get("round") or 0)
        except (TypeError, ValueError):
            r = 0
        return {"entity_id": str(raw.get("entity_id") or "").strip(),
                "name": str(raw.get("name") or "").strip(),
                "round": r}
    return {"entity_id": "", "name": "", "round": 0}


def set_scene_active(state, entity_id: str, round_no: int = 0) -> dict:
    """把当前场景指针设为某 place 实体（最近匹配；程序侧唯一写入面）。

    校验：实体必须已注册且 type=place（场景只能是地点）；否则 ValueError 不落库。
    返回 ``{entity_id, name, round}``。
    """
    _ensure_type(state)
    eid = str(entity_id or "").strip()
    if not eid:
        raise ValueError("scene.active: entity_id 不能为空")
    ent = state.get_entity(eid)
    if ent is None:
        raise ValueError(f"引用冲突：场景实体 '{eid}' 未注册")
    if str(ent.get("type") or "") != "place":
        raise ValueError(f"引用冲突：场景 '{eid}' 不是 place 实体")
    core = ((ent.get("data") or {}).get("core") or {})
    rec = {"entity_id": eid,
           "name": str(core.get("name") or ""),
           "round": int(round_no or 0)}
    state.set_data(SCENE_TYPE, SCENE_ACTIVE_KEY, rec, source=MODULE_NAME)
    return dict(rec)


def has_move_intent(text: str) -> bool:
    """玩家输入是否含移动意图（原文子串命中 MOVE_INTENT_WORDS 任一）。

    实现与词表同源在 ``coc.movement``；本包装保留
    ``entity_scan.has_move_intent`` 旧引用面。只做字符串包含，
    不做语义分类、不推断目的地；场景显式切换门与测试都读这一份。
    """
    return movement.has_move_intent(text)


def location_authority_enabled() -> bool:
    """``LOCATION_AUTHORITY_ENABLED``（运行时读，缺省 0；测试可 patch）。

    开态 = scene.active 由地点真源派生（``coc.location_authority`` 写地点行后经
    ``set_scene_active`` 同步）；本模块的 place 提及不再写 scene.active。
    本函数只读开关，不读/写任何状态（关态判定零代价）。
    """
    return bool(getattr(config, "LOCATION_AUTHORITY_ENABLED", False))


# ============================================================
# 实体证据链
# ============================================================
def evidence_chain_enabled() -> bool:
    """``ENTITY_EVIDENCE_CHAIN``（运行时读，缺省 0；测试可 patch）。

    只读开关，不读/写任何状态；关态判定零代价（开关法：关 = 逐项回现状）。
    """
    return bool(getattr(config, "ENTITY_EVIDENCE_CHAIN", False))


def _current_place_id(state) -> str:
    """建实体那一刻的**当前节点 id**：``scene_graph.graph.placement``（只读）。

    与地点真值同源（PLACE_PATH_SCOPED / PLACE_PARENT_BY_CURRENT 都取这一处）；
    graph 无 placement 时退回 ``scene_graph.current_place`` 的解析值。
    节点不可得 → ""（调用方置空 + trace，不猜、不换来源）。
    """
    try:
        from coc import scene_graph as _sg
        graph = _sg.load_graph(state)
        pid = str(graph.get("placement") or "")
        if pid:
            return pid
        pid2, _name = _sg.current_place(state, graph)
        return str(pid2 or "")
    except Exception:      # noqa: BLE001 - 只读防呆：节点不可得按空串
        return ""


def _evidence_quote(narrative: str, mention: str,
                    limit: int = EVIDENCE_QUOTE_MAX) -> str:
    """从叙事原文取「触发该实体的句子」里的**逐字**片段（≤limit 字）；失败 → ""。

    只做定位与切片：``str.find(称呼)`` 定位 → 句读边界取句 → ≤limit 字窗口；
    **不改写、不补全、不换字**。片段来自原文，故 ``result in narrative`` 恒成立
    （调用方仍复核一次；命中不了就置空，绝不编）。
    """
    text = str(narrative or "")
    m = str(mention or "")
    if not text or not m:
        return ""
    idx = text.find(m)
    if idx < 0:
        return ""
    start = idx
    while start > 0 and text[start - 1] not in EVIDENCE_BREAKS:
        start -= 1
    end = idx + len(m)
    while end < len(text) and text[end] not in EVIDENCE_BREAKS:
        end += 1
    sentence = text[start:end]
    if len(sentence) <= max(1, int(limit)):
        frag = sentence
    else:
        win = max(1, int(limit))
        lo = max(0, min(idx - start, len(sentence) - win))
        frag = sentence[lo:lo + win]
    frag = frag.strip()
    if not frag or frag not in text:
        return ""
    return frag[:max(1, int(limit))]


def _evidence_row(entity_id: str, name: str, mention: str,
                  narrative: str, place_id: str, round_no: int) -> dict:
    """算一条实体证据（quote + place_id + 失败原因，纯数据不写盘）。"""
    quote = _evidence_quote(narrative, mention or name)
    reason = ""
    if not quote:
        reason = "evidence_missing"
    if quote and quote not in str(narrative or ""):
        quote, reason = "", "evidence_not_verbatim"
    return {"entity_id": str(entity_id or ""), "name": str(name or ""),
            "mention": str(mention or ""), "round": int(round_no or 0),
            "quote": quote, "place_id": str(place_id or ""),
            "reason": reason}


def _record_evidence(report: dict | None, row: dict) -> None:
    """把一条证据结果记进报告（仅开关开时；不改任何状态）。"""
    if not isinstance(report, dict):
        return
    counts = report.setdefault("counts", {})
    if row.get("quote"):
        counts["evidence_quote"] = int(counts.get("evidence_quote", 0)) + 1
    else:
        counts["evidence_missing"] = int(counts.get("evidence_missing", 0)) + 1
        report.setdefault("evidence_missing", []).append(dict(row))
    if row.get("place_id"):
        counts["place_ok"] = int(counts.get("place_ok", 0)) + 1
    else:
        counts["place_missing"] = int(counts.get("place_missing", 0)) + 1
        report.setdefault("place_missing", []).append(dict(row))
    report.setdefault("evidence", []).append(dict(row))


def _backfill_evidence(state, entity_id: str, mention: str, narrative: str,
                       place_id: str, round_no: int,
                       report: dict | None = None) -> bool:
    """已有实体补证据：只补空值（只动 source=entity_scan 的 identity 条目）。

    找不到可补的空条目 / 实体无 identity → 零写入返回 False（不新建条目）；
    任何异常只返回 False（补证据不阻断本轮登记）。开关由调用方判。
    """
    eid = str(entity_id or "")
    if not eid:
        return False
    try:
        rows = list(entity_model.list_entries(state, eid))
    except Exception:      # noqa: BLE001 - 只读防呆
        return False
    mine = [r for r in rows if str(r.get("kind") or "") == "identity"
            and str(r.get("source") or "") == MODULE_NAME]
    if not mine:
        return False
    empties = [r for r in mine if not str(r.get("quote") or "")]
    if not empties and not any(not str(r.get("place_id") or "") for r in mine):
        return False
    row = _evidence_row(eid, str((mine[0] or {}).get("content") or ""),
                        mention, narrative, place_id, round_no)
    try:
        changed = entity_model.fill_entry_evidence(
            state, eid, quote=row["quote"],
            place_id=(row["place_id"] or None), source=MODULE_NAME,
            kind="identity")
    except Exception:      # noqa: BLE001 - 补证据失败不影响登记
        return False
    if not changed:
        return False
    if isinstance(report, dict):
        counts = report.setdefault("counts", {})
        counts["evidence_backfilled"] = int(
            counts.get("evidence_backfilled", 0)) + 1
        report.setdefault("evidence_backfilled", []).append({
            "entity_id": eid, "round": int(round_no or 0),
            "entry_ids": [str(r.get("entry_id") or "") for r in changed],
            "quote": row["quote"], "place_id": row["place_id"]})
    return True


def scene_switch_decision(state, entity_id: str,
                          player_input: str = "") -> tuple[bool, str]:
    """scene.active 切换门 → `(allowed, reason)`。

    reason：
      `first` —— active 为空（首次允许，开场照旧落位）；
      `same`  —— 目标就是当前场景（不构成切换，允许幂等刷新）；
      `move`  —— 玩家输入含移动意图，允许切换；
      `hold`  —— 纯提及/无移动意图，**不切**（调用方记 scene_hold，不报错）。

    只读 state/输入，不写任何东西；登记与坐标写入不受本门影响。
    """
    eid = str(entity_id or "").strip()
    active = get_active_scene(state).get("entity_id", "")
    if not active:
        return True, "first"
    if eid and eid == active:
        return True, "same"
    if has_move_intent(player_input):
        return True, "move"
    return False, "hold"


def _resolve_parent(state, by_name: dict[str, str], by_alias: dict[str, str],
                    parent_text: str) -> str:
    """把 AI 的 parent_text 解析成 parent_id：已知名单 → 全局精确名；解析不到 → ""。"""
    pt = normalize_mention(parent_text)
    if not pt:
        return ""
    pt_key = name_key(pt)
    eid = by_name.get(pt_key) or by_alias.get(pt_key)
    if eid:
        return eid
    try:
        ent = state.find_entity_by_name(pt)
    except Exception:      # noqa: BLE001 - 查找失败按没有处理（不猜父子关系）
        ent = None
    return str((ent or {}).get("id") or "")


def _containment_parent(state, child_name, kind, parent_id) -> str:
    """步骤 1 开关：place→place 的父只认程序可证包含，判不出 → 顶级（``""``）。

    AI 的 ``parent_text`` 也要过「进入它是否必须先进入外层」这一问；答不出
    （如「窄巷子 parent=门房」）→ 不
    挂父。只作用于**可驻留地点**（room/site/region）：
    · 通道/边界构件名（门口/台阶/楼梯…）按用户判据本身就是「附属」，父
      （owner）沿用 AI 的 parent_text，不做自证包含；
    · 物品/人物/组织挂场景 = 「场景内成员」，不是地点父子树，一律不动。
    开关 ``PLACE_PARENT_CONTAINMENT_ONLY`` 缺省 0 = 原样返回（现状）。
    """
    pid = str(parent_id or "")
    if not pid or str(kind or "") != KIND_PLACE:
        return pid
    try:
        from coc import scene_graph as _sg_c
        if not _sg_c.placetree_containment_only():
            return pid
        ent = state.get_entity(pid)
    except Exception:      # noqa: BLE001 - 开关/读档异常按原父（有序度）
        return pid
    if not isinstance(ent, dict) or str(ent.get("type") or "") != "place":
        return pid
    try:
        if _sg_c._containment_non_resident(child_name):
            return pid
        if _sg_c.containment_parent_ok(state, child_name, pid):
            return pid
    except Exception:      # noqa: BLE001 - 判定失败按原父（有序度）
        return pid
    return ""


def _resolve_mention_parent(state, text, kind, by_name, by_alias,
                            parent_text, row=None) -> str:
    """``parent_text`` → parent_id，再按步骤 1 开关过包含闸（降级留痕进 row）。"""
    raw = _resolve_parent(state, by_name, by_alias, parent_text)
    kept = _containment_parent(state, text, kind, raw)
    if row is not None and raw and not kept:
        row["parent_dropped"] = normalize_mention(parent_text)
    # PLACE_PARENT_TYPE_GUARD：place 的父只能是 place。子实体已登记时按
    # **实体类型**判（AI 本轮 kind 可能给 item/unknown），
    # 未登记时按 kind 判——与 ``_apply_placement`` 的 ``_is_place_entity`` 同口径。
    t_key = name_key(text)
    eid = by_name.get(t_key) or by_alias.get(t_key) or ""
    kept = _place_parent_guard(state, text, kind, kept, row, entity_id=eid)
    return kept


def _place_parent_guard(state, text, kind, parent_id, row=None,
                        entity_id="") -> str:
    """place 提及的父边类型校验（开关 0 → 原样返回、零读取）。

    非 place 父（item/npc/未知 id）→ 重挂最近的 place 祖先；找不到 → 顶级
    （""）。判定在 ``place_tree.guard_parent``（单一判定源）；报告行记
    ``parent_not_place``（只读观测面，不改实体）。
    """
    pid = str(parent_id or "")
    if not pid:
        return pid
    try:
        if entity_id:
            child_place = _is_place_entity(state, str(entity_id), kind)
        else:
            child_place = str(kind or "") == KIND_PLACE
    except Exception:      # noqa: BLE001 - 只读防呆
        child_place = str(kind or "") == KIND_PLACE
    if not child_place:
        return pid
    try:
        from coc import place_tree as _pt
        if not _pt.parent_type_guard_enabled():
            return pid
        g = _pt.guard_parent(state, pid)
    except Exception:      # noqa: BLE001 - 开关/读档异常按原父（有序度）
        return pid
    new_pid = str(g.get("parent_id") or "")
    if new_pid == pid:
        return pid
    if row is not None:
        row["parent_not_place"] = {"from": pid, "to": new_pid,
                                   "reason": str(g.get("reason") or "")}
    return new_pid


def _alias_merge_lookup(state, text, kind, parent_id) -> dict:
    """place 提及 → 同址同名族归一方案（只读；开关 0 零读取）。"""
    if str(kind or "") != KIND_PLACE:
        return {}
    try:
        from coc import place_tree as _pt
        plan = _pt.alias_merge_plan(state, text, parent_id=str(parent_id or ""))
    except Exception:      # noqa: BLE001 - 判定失败按不合并（有序度）
        return {}
    return plan if plan.get("merged") else {}


def _derive_scene(state, parent_id: str, active_id: str) -> str:
    """场景推导：父是 place → 父 id；父有场景 → 父的场景；否则当前场景。"""
    if not parent_id:
        return active_id
    ppl = entity_model.get_placement(state, parent_id)
    if ppl.get("scene_id"):
        return ppl["scene_id"]
    try:
        pent = state.get_entity(parent_id)
    except Exception:      # noqa: BLE001
        pent = None
    if pent is not None and str(pent.get("type") or "") == "place":
        return parent_id
    return active_id


def _is_place_entity(state, entity_id: str, kind: str) -> bool:
    if kind == KIND_PLACE:
        return True
    try:
        ent = state.get_entity(entity_id)
    except Exception:      # noqa: BLE001
        ent = None
    return str((ent or {}).get("type") or "") == "place"


def _existing_item_parent(state, parent_id: str) -> str:
    """父 id → 现存 item 实体 id；父为空/不存在/非 item/读失败 → ""。

    只读判定「这个父是不是一件现存物品」——是客观类型事实（分工原则），
    不猜剧情、不看 mention 内容；读失败按非 item 回落原路径（有序度）。
    """
    pid = str(parent_id or "").strip()
    if not pid:
        return ""
    try:
        ent = state.get_entity(pid)
    except Exception:      # noqa: BLE001 - 只读防呆
        return ""
    if not isinstance(ent, dict) or str(ent.get("type") or "") != "item":
        return ""
    return pid


# 位置账本里「不在场」的状态：叙事提及不得把已登记 NPC 的坐标改回 present。
_LOCATION_LOCKED_STATUSES = ("unknown", "nearby")


def _location_status_locked(state, entity_id: str) -> bool:
    """已登记 NPC 的 npc_location.status 是否锁定为 unknown/nearby。

    只读：实体必须是 npc；位置账本读不到 / 坏档 / 无记录 → False（沿用旧行为，
    不阻断登记）。锁定只阻止 placement 覆盖，不改 npc_location 本身。
    """
    eid = str(entity_id or "")
    if not eid:
        return False
    try:
        ent = state.get_entity(eid)
    except Exception:      # noqa: BLE001 - 只读防呆：读不到按不锁定
        return False
    if not isinstance(ent, dict) or str(ent.get("type") or "") != "npc":
        return False
    try:
        locs = state.get_data("npc_location", "locations", {}) or {}
    except Exception:      # noqa: BLE001 - 只读防呆
        return False
    if not isinstance(locs, dict):
        return False
    rec = locs.get(eid)
    if not isinstance(rec, dict):
        return False
    status = str(rec.get("status") or "").strip().lower()
    return status in _LOCATION_LOCKED_STATUSES


def _apply_placement(state, entity_id: str, *, kind: str, importance: str,
                     parent_id: str, slot: str, active_id: str,
                     is_new: bool) -> tuple[dict, str]:
    """把一条指代落成坐标（经 entity_model.set_placement）；失败返回 ({}，错误)。

    只做客观落库：new 实体取缺省（place=major / 其余=minor）；已存在实体 AI 没给
    的字段一律保持原值（None），不替 AI 改判。ambient 无父 → 不写（返回错误文本）。
    """
    try:
        cur = entity_model.get_placement(state, entity_id)
        if _is_place_entity(state, entity_id, kind):
            imp = importance or (PLACE_DEFAULT_IMPORTANCE if is_new
                                 else cur["importance"])
            if imp == "ambient" and parent_id:
                # ambient 地点 = 父实体上的子位置（如门前的台阶），不是独立场景：
                # 场景/坐标从父推导，且不抢 scene.active。
                scene = _derive_scene(state, parent_id, active_id)
                p = entity_model.set_placement(
                    state, entity_id, importance=imp,
                    scene_id=scene if scene else ("" if is_new else None),
                    parent_id=parent_id, slot=slot or None)
                return p, ""
            if imp == "ambient":
                imp = DEFAULT_IMPORTANCE      # 无父的地点不能当 ambient：按普通地点落
            p = entity_model.set_placement(
                state, entity_id, importance=imp, scene_id=entity_id,
                parent_id=parent_id or ("" if is_new else None),
                slot=slot or None)
            return p, ""
        if importance == "ambient" and not parent_id:
            return {}, "ambient 无父实体（不建顶级）"
        scene = _derive_scene(state, parent_id, active_id) if (
            parent_id or active_id) else ""
        imp = importance or (DEFAULT_IMPORTANCE if is_new else None)
        p = entity_model.set_placement(
            state, entity_id, importance=imp,
            scene_id=scene if scene else ("" if is_new else None),
            parent_id=parent_id or ("" if is_new else None),
            slot=slot or None)
        return p, ""
    except Exception as e:      # noqa: BLE001 - 单条坐标失败只记该条，不阻断
        return {}, f"{type(e).__name__}: {e}"


def _fill_placement_row(row: dict, placement: dict, err: str = "") -> None:
    """把落库后的坐标回填进报告行（报告是只读观测面，不改实体）。"""
    if placement:
        row["importance"] = placement.get("importance", "")
        row["scene_id"] = placement.get("scene_id", "")
        row["parent_id"] = placement.get("parent_id", "")
        row["coord"] = placement.get("coord", "")
    if err:
        row["placement_error"] = err


# ============================================================
# mention log（只写旁路；不改扫描/登记决策）
# ============================================================
def get_mention_log(state) -> list[dict]:
    """只读 mention log：按写入顺序返回条目副本；无记录/坏档 → []（不抛）。"""
    try:
        raw = state.get_data(MENTION_LOG_TYPE, MENTION_LOG_KEY, [])
    except Exception:      # noqa: BLE001 - 只读防呆
        return []
    if not isinstance(raw, list):
        return []
    return [row for row in raw if isinstance(row, dict)]


def _mention_span(narrative: str, name: str) -> list[int]:
    """称呼在原文首次出现的 ``[start, end)``；取不到 → []（不猜、不改写）。"""
    text = str(narrative or "")
    m = str(name or "")
    if not text or not m:
        return []
    idx = text.find(m)
    if idx < 0:
        return []
    return [idx, idx + len(m)]


def _record_mention_log(state, report: dict, narrative_text: str,
                        round_no: int) -> None:
    """把本轮扫描到的指代旁路写进 ``state.typed_data.mention_log.entries``。

    只在 ``apply_mentions`` 全部登记/坐标/槽位决策结束后调用：读的是报告里的
    mentions 行，不读/不改任何判定；低权重未建实体也留记录。
    例外：action=negated_skipped 的行不写 log（该日志供 grounding/backfill，
    否定/假设指代不得经旁路再补成实体）。
    去重键 = (normalized, scene)；scene 取本轮结束后的 scene_active。
    quote 复用 ``_evidence_quote``（逐字、取不到置空），span 取首次出现位置。
    任何异常只吞掉（有序度：记账失败不阻断本轮扫描）。
    """
    rows = [row for row in (report.get("mentions") or [])
            if isinstance(row, dict)
            and str(row.get("action") or "") != "negated_skipped"]
    if not rows:
        return
    scene = str(report.get("scene_active") or "")
    try:
        state.register_type(MENTION_LOG_TYPE, version=1,
                            description=MENTION_LOG_TYPE_DESC)
        log = get_mention_log(state)
        seen_pairs = {(str(e.get("normalized") or ""),
                       str(e.get("scene") or "")) for e in log}
        changed = False
        for row in rows:
            name = str(row.get("text") or "")
            normalized = name_key(name)
            if not normalized:
                continue
            pair = (normalized, scene)
            if pair in seen_pairs:
                continue
            seen_pairs.add(pair)
            log.append({
                "round": int(round_no or 0),
                "name": name,
                "normalized": normalized,
                "quote": _evidence_quote(narrative_text, name),
                "span": _mention_span(narrative_text, name),
                "scene": scene,
                "kind": str(row.get("kind") or KIND_UNKNOWN),
                "status": MENTION_LOG_STATUS_OPEN,
            })
            changed = True
        if not changed:
            return
        state.set_data(MENTION_LOG_TYPE, MENTION_LOG_KEY,
                       log[-MAX_MENTION_LOG:], source=MODULE_NAME)
    except Exception:      # noqa: BLE001 - 记账旁路绝不阻断扫描/登记
        pass


def _has_alias(state, entity_id: str, alias: str) -> bool:
    """该实体名下是否已有这条别名条目（幂等：同别名不重复追加）。"""
    try:
        return any(row.get("kind") == "alias"
                   and normalize_mention(row.get("content")) == alias
                   for row in entity_model.list_entries(state, entity_id))
    except Exception:      # noqa: BLE001 - 读失败按「没有」处理（宁可多写一条可查记录）
        return False


def _alias_info(state, entity_id: str) -> tuple[str, set[str] | None]:
    """该实体现有别名口径 → (名字键, 别名词键集合)；条目读失败 → None。

    别名来源与 ``known_entities`` 同口径：core.aliases + kind=alias 条目；
    按 name_key（strip+casefold）去重并排除实体自己的名字。只读，不写状态。
    读失败返回 None 让调用方沿用「宁可多写一条可查记录」的 fail-open 口径
    （有序度：不因读失败阻断登记）。
    """
    eid = str(entity_id or "")
    name_k = ""
    keys: set[str] = set()
    try:
        ent = state.get_entity(eid)
    except Exception:      # noqa: BLE001 - 只读防呆
        ent = None
    if isinstance(ent, dict):
        core = ((ent.get("data") or {}).get("core") or {})
        name_k = name_key(core.get("name"))
        raw = core.get("aliases")
        if isinstance(raw, (list, tuple)):
            for a in raw:
                k = name_key(a)
                if k:
                    keys.add(k)
    try:
        rows = list(entity_model.list_entries(state, eid))
    except Exception:      # noqa: BLE001 - 只读防呆
        return name_k, None
    for row in rows:
        if str((row or {}).get("kind") or "") == "alias":
            k = name_key((row or {}).get("content"))
            if k:
                keys.add(k)
    keys.discard(name_k)
    keys.discard("")
    return name_k, keys


def _alias_reject_reason(state, entity_id: str, alias: str) -> str:
    """别名写入前校验 → '' 表示可写；否则返回拒绝原因（只读）。

    原因：``empty`` 空别名 / ``known`` 已是该实体的名字或别名 /
    ``too_long`` 超过 MAX_ALIAS_CHARS（拒绝，不截断）/
    ``limit`` 别名数已达 MAX_ALIASES_PER_ENTITY（按实体计，非本轮）。
    读失败（keys is None）→ fail-open 返回 ''（沿用 _has_alias 的旧口径）。
    """
    alias_n = normalize_mention(alias)
    key = name_key(alias_n)
    if not key or not alias_n:
        return "empty"
    name_k, keys = _alias_info(state, entity_id)
    if keys is None:
        return ""
    if key == name_k or key in keys:
        return "known"
    if len(alias_n) > MAX_ALIAS_CHARS:
        return "too_long"
    if len(keys) >= MAX_ALIASES_PER_ENTITY:
        return "limit"
    return ""


def _write_identity(state, entity_id: str, name: str, round_no: int,
                    *, mention: str = "", narrative: str = "",
                    place_id: str = "",
                    report: dict | None = None) -> None:
    """给新建实体写一条 identity 条目（事实归条目；幂等：已有 identity 不重写）。

    只落「该名称在本轮叙事中出现并登记」这条客观事实，不生成描述——
    brief/背景仍由 AI 经既有工具决定（分工原则）。

    ENTITY_EVIDENCE_CHAIN：开关开时把本轮叙事里**逐字**片段写进条目 quote、
    把建实体那一刻的当前节点 id 写进 place_id；取不到
    逐字命中 → quote="" + 报告 evidence_missing（trace 由 scan_and_apply 发），
    绝不编。开关关（缺省）逐字回原路径：quote=""、不写 place_id、零 trace。

    FACT_COMMIT_ENABLED（开态）：identity 提案交 `fact_commit.commit`
    单写入口（entity_id / kind=identity / content=name / quote=mention
    或逐字 evidence / draft=本轮叙事）；quote 不成立由提交器拒绝，不猜、
    不回落直写。关态（显式 0）保留原 direct `add_entry` 路径，行为不变
    （开关法；依据见模块头注「identity 写入转 fact_commit」节）。
    """
    on = evidence_chain_enabled()
    try:
        rows = list(entity_model.list_entries(state, entity_id))
        if any(row.get("kind") == "identity" for row in rows):
            if on:
                _backfill_evidence(state, entity_id, mention or name,
                                   narrative, place_id, round_no, report)
            return
        if bool(getattr(config, "FACT_COMMIT_ENABLED", False)):
            row = None
            if on:
                row = _evidence_row(entity_id, name, mention or name,
                                    narrative, place_id, round_no)
                quote = row["quote"]
            else:
                quote = str(mention or name or "").strip()
            from coc import fact_commit as _fact_commit
            _fact_commit.commit(
                state,
                assert_proposals=[{
                    "type": "assert",
                    "entity": name,
                    "entity_id": entity_id,
                    "kind": "identity",
                    "content": name,
                    "quote": quote,
                }],
                round_no=round_no,
                draft=narrative,
            )
            if row is not None:
                _record_evidence(report, row)
            return
        if not on:
            entity_model.add_entry(state, entity_id, "identity", name,
                                   quote="", source=MODULE_NAME,
                                   round=round_no)
            return
        row = _evidence_row(entity_id, name, mention or name,
                            narrative, place_id, round_no)
        entity_model.add_entry(state, entity_id, "identity", name,
                               quote=row["quote"], source=MODULE_NAME,
                               round=round_no, place_id=row["place_id"])
        _record_evidence(report, row)
    except Exception:      # noqa: BLE001 - 条目写失败不改登记结果（报告 action 已记 created）
        pass


def _bind_pool_card(state, entity_id: str, round_no: int, report: dict) -> None:
    """给**新登记的 npc** 取一张内层卡。

    规则（程序只做客观是否，不碰叙事——分工原则）：
      · 该实体还没有卡（判据 = 实体 `pool_card_id` / 池里没有 bound_entity_id
        指向它，见 `npc_pool.bind_next_unused`）→ 取池里下一张 unused 绑上；
      · **不改名字、不转写**：卡侧写 `status=bound` / `bound_entity_id`（池文件），
        实体侧只写 `pool_card_id` 一个字段（npc_pool 内部保证；名字仍是 KP 给的）；
      · 池空 / 实体已有卡 / 已无 unused → 什么都不做（正常关态，不记错误）。
    失败不阻断：任何异常只落 `report["pool_bind_errors"]`，实体登记结果照旧
    （action=created 已落；有序度：接线不因一张卡失败而回滚叙事）。
    统计落点：`report["pool_binds"]` 一卡一行（entity_id/name/card_id/depth/round），
    `report["counts"]["pool_bound"]` / `["pool_bind_error"]`。

    补池**不在本函数里做**：本函数是同步的
    （`apply_mentions` 全同步），补池要起 async 任务。绑定成功后由
    `scan_and_apply` 调 `schedule_replenish(state)`——语义仍是「绑定成功后触发
    补池」，只是调度点放在 async 层，**不 await、不阻塞绑定**。
    """
    # 绑卡延迟用 perf_counter：Windows 的 time.monotonic() 分辨率是 15.625ms
    # （GetTickCount64），会把亚毫秒的绑定记成 0/15/16ms 的假尖峰；接口判据是
    # 「绑卡不增加等待（0ms 量级）」，用高分辨率时钟才量得准。
    t0 = time.perf_counter()
    try:
        bound = _npc_pool.bind_next_unused(state, entity_id)
    except Exception as e:      # noqa: BLE001 - 绑卡失败不影响实体登记
        report["pool_bind_errors"].append(
            {"entity_id": entity_id, "round": int(round_no or 0),
             "error": f"{type(e).__name__}: {e}"[:200]})
        report["counts"]["pool_bind_error"] = \
            int(report["counts"].get("pool_bind_error", 0)) + 1
        report["pool_bind_ms"] = int(report.get("pool_bind_ms", 0)) + \
            int((time.perf_counter() - t0) * 1000)
        return
    report["pool_bind_ms"] = int(report.get("pool_bind_ms", 0)) + \
        int((time.perf_counter() - t0) * 1000)
    if not bound:
        return
    report["pool_binds"].append({
        "entity_id": entity_id,
        "name": str(bound.get("name") or ""),
        "card_id": str(bound.get("card_id") or ""),
        "depth": str(bound.get("depth") or ""),
        "round": int(round_no or 0)})
    report["counts"]["pool_bound"] = int(report["counts"].get("pool_bound", 0)) + 1


def _replenish_unused(state) -> int:
    """池中 unused 张数；读不到 → -1（不据此补，任务记错退出）。"""
    try:
        cards = _npc_pool.list_cards(state)
    except Exception:      # noqa: BLE001 - 只读防呆
        return -1
    return sum(1 for c in cards if str(c.get("status")) != "bound")


def _replenish_trace(bus, event: str, detail: str) -> None:
    """补池 trace（module=npc_pool_generator）；trace 面失败不影响补池。"""
    if bus is None:
        return
    try:
        bus.trace(REPLENISH_TRACE_MODULE, event, detail)
    except Exception:      # noqa: BLE001 - trace 不可用也不抛
        pass


def pending_replenish(state) -> bool:
    """同池是否还有补池任务在跑（进程内；退出时未完成不保证补回 5）。"""
    task = _REPLENISH_TASKS.get(id(state))
    return task is not None and not task.done()


def last_replenish(state) -> dict | None:
    """最近一次补池任务汇总；没有任务跑过 → None。

    形状：``{round, rows[], ok, error, skip, latency_ms, unused_before,
    unused_after, target, task_error, error_message, finished}``。
    """
    return _REPLENISH_LAST.get(state)


async def wait_replenish(state, timeout: float | None = None) -> dict | None:
    """测试/真机读数辅助：等同池当前任务收尾；没有任务 → 最近一次汇总。

    生产**不调用**本函数（补池是后台任务，不等）；只给验收/测试在同一循环里
    收尾，避免留下 pending task。辅助面永不抛。
    """
    task = _REPLENISH_TASKS.get(id(state))
    if task is None:
        return _REPLENISH_LAST.get(state)
    try:
        if timeout is not None:
            return await asyncio.wait_for(asyncio.shield(task), float(timeout))
        return await task
    except Exception:      # noqa: BLE001 - 任务本身永不抛；取消/收尾异常按汇总返回
        return _REPLENISH_LAST.get(state)


def _trace_replenish_summary(bus, summary: dict) -> None:
    """任务结束 → 一条 trace：成功记 ok/张数/池变化；失败记 error（更醒目）。"""
    rows = list(summary.get("rows") or [])
    before = summary.get("unused_before")
    after = summary.get("unused_after")
    head = f"round={summary.get('round', 0)} "
    if not rows and not summary.get("task_error"):
        return                              # 无 deficit：零动作，不刷 trace
    count = f"{summary.get('ok', 0)}/{len(rows)} 张"
    tail = (f"（跳过 {summary.get('skip', 0)}/失败 {summary.get('error', 0)}）"
            f"共 {summary.get('latency_ms', 0)}ms，池 {before}→{after}")
    task_error = str(summary.get("task_error") or "")
    if task_error:
        _replenish_trace(bus, "replenish_error",
                         f"{head}补池任务异常：{task_error[:120]}；"
                         f"池 {before}→{after}（不阻断本轮；下次绑卡再补）")
        return
    errs = [str(r.get("error") or "") for r in rows
            if not r.get("ok") and not r.get("skipped")]
    if errs:
        _replenish_trace(bus, "replenish_error",
                         f"{head}补池 {count} 失败：{errs[0][:120]}；"
                         f"池 {before}→{after}（不阻断本轮；下次绑卡再补）")
        return
    _replenish_trace(bus, "replenish", f"{head}补池 {count}{tail}")


async def _replenish_worker(state, round_no: int = 0, bus=None) -> dict:
    """后台补池任务体（同池 1 个）：补到 unused 回 5 为止；失败只 trace、不抛。

    任务体把「补几张/怎么补」交给 `npc_pool_generator.replenish_to_target`
    （生成器单源目标 5 张）；本函数只做三层兜底 + 汇总 + trace。
    结果落 `_REPLENISH_LAST[state]`，供当轮之后的审计/真机读数读取。
    """
    t0 = time.monotonic()
    before = _replenish_unused(state)
    summary = {"round": int(round_no or 0), "rows": [], "ok": 0, "error": 0,
               "skip": 0, "latency_ms": 0, "unused_before": before,
               "unused_after": before, "target": 0, "task_error": "",
               "error_message": "", "finished": False}
    try:
        from coc.npc_pool_generator import replenish_to_target as _to_target
        res = await _to_target(state)
        if isinstance(res, dict):
            summary["rows"] = list(res.get("rows") or [])
            summary["ok"] = int(res.get("ok") or 0)
            summary["error"] = int(res.get("error_count") or 0)
            summary["skip"] = int(res.get("skip") or 0)
            summary["latency_ms"] = int(res.get("latency_ms") or 0)
            summary["unused_before"] = int(res.get("unused_before", before))
            summary["unused_after"] = int(res.get("unused_after", before))
            summary["target"] = int(res.get("target") or 0)
            summary["error_message"] = str(res.get("error") or "")[:200]
    except Exception as exc:      # noqa: BLE001 - 最后兜底：后台任务绝不向上抛
        summary["task_error"] = f"{type(exc).__name__}: {str(exc)[:200]}"
    finally:
        summary["latency_ms"] = summary["latency_ms"] or \
            int((time.monotonic() - t0) * 1000)
        summary["unused_after"] = _replenish_unused(state)
        summary["finished"] = True
        try:
            _REPLENISH_LAST[state] = summary
        except Exception:      # noqa: BLE001 - 汇总落内存失败不影响本轮
            pass
        _trace_replenish_summary(bus, summary)
    return summary


def _replenish_done(key: int, state, task) -> None:
    """任务收尾：清同池表 + 消费异常（worker 不抛，这里只防「未取异常」告警）。"""
    if _REPLENISH_TASKS.get(key) is task:
        _REPLENISH_TASKS.pop(key, None)
    if task.cancelled():
        return
    try:
        task.exception()
    except Exception:      # noqa: BLE001 - 异常已在 worker 内记录，这里只消费
        pass


def schedule_replenish(state, round_no: int = 0, bus=None) -> str:
    """绑定成功后**只调度**后台补池任务（不 await）。

    返回调度状态（落报告，供审计/测试）：
      · ``scheduled``   —— 新建了任务（同池当前无任务）；
      · ``deduped``     —— 同池已有任务在跑，本次不再新建（同池最多 1 个）；
      · ``switch_off``  —— 生成器开关关（缺省）：零任务、零 import、零 LLM、零 trace；
      · ``no_loop`` / ``error`` —— 调度不了（只 trace，不抛、不影响绑定）。

    用**当前事件循环** `asyncio.create_task`（不跨循环、不起线程：真机探针证实
    httpx keep-alive 连接绑在创建它的循环上，换循环会 `Event loop is closed`）。
    """
    if not bool(getattr(config, "NPC_POOL_GENERATOR_ENABLED", False)):
        return "switch_off"
    key = id(state)
    current = _REPLENISH_TASKS.get(key)
    if current is not None and not current.done():
        return "deduped"
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        _replenish_trace(bus, "replenish_error",
                         f"round={int(round_no or 0)} 无法调度补池："
                         "没有运行中的事件循环（不阻断绑定）")
        return "no_loop"
    try:
        task = asyncio.create_task(_replenish_worker(state, round_no, bus))
    except Exception as exc:      # noqa: BLE001 - 调度失败只 trace，不阻断绑定
        _replenish_trace(bus, "replenish_error",
                         f"round={int(round_no or 0)} 补池任务创建失败："
                         f"{type(exc).__name__}: {str(exc)[:120]}")
        return "error"
    _REPLENISH_TASKS[key] = task
    task.add_done_callback(
        lambda t, k=key, s=state: _replenish_done(k, s, t))
    return "scheduled"


def _record_pending_at_exit() -> None:
    """进程退出时记录未完成补池任务（不保证完成，只记 pending）。"""
    try:
        n = sum(1 for t in _REPLENISH_TASKS.values() if not t.done())
    except Exception:      # noqa: BLE001 - 退出路径不抛
        n = 0
    if not n:
        return
    try:
        import sys as _sys
        _sys.stderr.write(
            f"[npc_pool] 退出时仍有 {n} 个补池任务未完成（不保证补回 5）\n")
        _sys.stderr.flush()
    except Exception:      # noqa: BLE001 - 退出路径不抛
        pass


atexit.register(_record_pending_at_exit)


def _write_alias(state, entity_id: str, alias: str, quote: str, round_no: int) -> bool:
    """写一条 alias 条目；成功返回 True。

    写前校验（单点）：重复（名字/别名）不写；长度 > MAX_ALIAS_CHARS 拒绝；
    该实体别名数 >= MAX_ALIASES_PER_ENTITY 拒绝。失败不抛不阻断本轮。

    FACT_COMMIT_ENABLED=1（开态）：经 ``fact_commit.commit_alias`` 单写入口
    落 alias（只调 entity_model.add_entry；quote/source/round 字段不变，
    拒绝语义仍由本函数前置校验决定）。FACT_COMMIT_ENABLED=0（显式回退）：
    保留 direct ``entity_model.add_entry`` 旧路径，行为逐项不变（开关法）。
    """
    if _alias_reject_reason(state, entity_id, alias):
        return False
    if bool(getattr(config, "FACT_COMMIT_ENABLED", False)):
        from coc import fact_commit as _fact_commit
        _fact_commit.commit_alias(
            state, entity_id, alias, quote=str(quote or ""),
            round_no=round_no, source=MODULE_NAME)
        return True
    entity_model.add_entry(state, entity_id, "alias", alias,
                           quote=str(quote or ""), source=MODULE_NAME, round=round_no)
    return True


def _player_placement(state, entity_id: str) -> dict:
    """玩家坐标 → 移动事件用的 ``{scene, parent, coord}``；读不到 → 空串三元组。"""
    try:
        return movement.normalize_place(entity_model.get_placement(state, entity_id))
    except Exception:      # noqa: BLE001 - 只读防呆：读不到按无坐标
        return movement.normalize_place(None)


def _record_player_move(state, player_id: str, before: dict, round_no: int,
                        player_input: str, report: dict,
                        echo: bool = False) -> None:
    """本轮扫描中玩家坐标变化 → 记一条 move_event（只追加，失败不阻断本轮）。

    口径：只记 scene/parent/coord 变化；两侧 scene 都非空才算
    「移动」（开场首次落位/清空坐标不记）。cause/means 由
    ``coc.movement.infer_move`` 按**玩家输入**字面推断（无信号 → unknown），
    不从叙事硬猜；carrier/path 留空。事件副本落报告 ``move_event``。

    ``echo=True``：这次变化是本模块按 ``scene.active`` 重落位造成的回迁 →
    交 ``coc.movement.record_move`` 记
    ``echo=true / cause=scene_resync / evidence=""``（不推断 cause、不写玩家
    原文作证据）；报告另记 ``counts.move_echo`` 供审计。
    """
    if not player_id:
        return
    after = _player_placement(state, player_id)
    if not before.get("scene") or not after.get("scene") or before == after:
        return
    cause, means = movement.infer_move(player_input)
    if echo:
        cause, means = movement.CAUSE_SCENE_RESYNC, movement.MEANS_NONE
    try:
        ev = movement.record_move(
            state, who=player_id, round_no=round_no,
            from_place=before, to_place=after,
            cause=cause, means=means,
            evidence=("" if echo else str(player_input or "")),
            echo=echo)
    except Exception as e:      # noqa: BLE001 - 记账失败不影响本轮登记
        report["move_error"] = f"{type(e).__name__}: {e}"[:MAX_NAME_CHARS * 8]
        return
    if ev:
        report["move_event"] = ev
        key = "move_echo" if echo else "move_event"
        report["counts"][key] = int(report["counts"].get(key, 0)) + 1


# ============================================================
# 实体入库留痕（只写不读；开关缺省关）
# ============================================================
MAX_INTAKE_SCAN = 200        # 单条新建实体最多扫多少已登记实体（长档防拖慢）
MAX_CAND_SHOWN = 6           # 候选名单前 6（报告字段口径）
SUB_ENTRY_SKIP = ("identity", "location")   # 子条目 = 除 identity/location 外的条目
                                            # （alias/event/relation/possession/status；与离线口径同一句）


def _place_name_of(state, place_id) -> str:
    """place 实体 id → core.name（读不到 → 空串，不抛）。"""
    pid = str(place_id or "")
    if not pid:
        return ""
    try:
        ent = state.get_entity(pid)
    except Exception:      # noqa: BLE001 - 只读防呆
        return ""
    core = (((ent or {}).get("data") or {}).get("core") or {})
    return str(core.get("name") or "")


def _sub_entry_count(state, entity_id) -> int:
    """子条目数（= 除 identity/location 外的条目；读失败 → -1 表示未读到）。"""
    try:
        rows = entity_model.list_entries(state, str(entity_id or ""))
    except Exception:      # noqa: BLE001 - 只读防呆
        return -1
    return sum(1 for row in rows
               if str((row or {}).get("kind") or "") not in SUB_ENTRY_SKIP)


def trace_intake(state, round_no, *, entity_id, name, etype, kind,
                 placement) -> bool:
    """实体入库留痕：新建实体落一条「同址候选」记录（只写不读；开关缺省关）。

    字段：{round, name, place, 同址候选数、候选名单前 6、每个候选的
    子条目数, 候选有无子条目（个数）, 新实体有无子条目（个数）}。

    口径（只搬事实不搬判定）：
    · 地点 = 本轮 ``clock.now.place``（该实体诞生时的地点；离线用 ``place_after``
      是同一事实源），另并记 ``placement.scene_id / parent_id / coord`` 供复算；
    · 同址候选 = 已登记实体里与它同处者：非 place 实体按 ``scene_id`` 相同（无
      scene_id 时按场景名相同）比对；place 实体按「同一父地点下」（``parent_id``
      相同，或 ``scene_id`` = 父 id）比对；
    · 子条目 = 除 identity/location 外的条目（alias/event/relation/possession/status）；
    · 只对前 ``MAX_CAND_SHOWN`` 个候选算子条目，超出记 ``truncated``；扫满
      ``MAX_INTAKE_SCAN`` 记 ``scan_capped``。

    只写不读：不做归并判定、不建实体、不改任何状态；返回值只给单测断言，
    主链路不读；任何异常都只让 ``coord_trace.write`` 降级为 warn。
    """
    try:
        eid = str(entity_id or "")
        plc = placement if isinstance(placement, dict) else {}
        place_id = str(plc.get("scene_id") or "")
        parent_id = str(plc.get("parent_id") or "")
        try:
            now = state.get_data("clock", "now", None) or {}
        except Exception:      # noqa: BLE001 - 只读防呆
            now = {}
        place = str((now or {}).get("place") or "") if isinstance(now, dict) else ""
        try:
            ents = list(state.list_entities())
        except Exception:      # noqa: BLE001 - 只读防呆
            ents = []
        scanned = 0
        cands: list[dict] = []
        for ent in ents:
            if scanned >= MAX_INTAKE_SCAN:
                break
            ceid = str((ent or {}).get("id") or "")
            if not ceid or ceid == eid or ceid == place_id or ceid == parent_id:
                continue                  # 自己 / 所在容器本身不算「同址的另一个实体」
            scanned += 1
            cpl = entity_model.get_placement(state, ceid)
            same = False
            if str(etype) == "place":
                if parent_id:
                    same = (str(cpl.get("parent_id") or "") == parent_id
                            or str(cpl.get("scene_id") or "") == parent_id)
            elif place_id:
                same = str(cpl.get("scene_id") or "") == place_id
            elif place:
                same = _place_name_of(state, cpl.get("scene_id")) == place
            if not same:
                continue
            core = (((ent or {}).get("data") or {}).get("core") or {})
            cands.append({"entity_id": ceid,
                          "name": str(core.get("name") or ""),
                          "type": str(ent.get("type") or ""),
                          "scene_id": str(cpl.get("scene_id") or "")})
        shown = cands[:MAX_CAND_SHOWN]
        with_children = 0
        for row in shown:
            row["sub_entries"] = _sub_entry_count(state, row["entity_id"])
            if row["sub_entries"] > 0:
                with_children += 1
        payload = {"round": int(round_no or 0),
                   "entity_id": eid, "name": str(name or ""),
                   "type": str(etype or ""), "entity_kind": str(kind or ""),
                   "place": place, "place_id": place_id,
                   "parent_id": parent_id, "coord": str(plc.get("coord") or ""),
                   "candidates_n": len(cands),
                   "candidates": shown,
                   "candidates_shown": len(shown),
                   "sub_entries_checked": len(shown),
                   "candidates_with_children": with_children,
                   "new_sub_entries": max(0, _sub_entry_count(state, eid)),
                   "scanned": scanned,
                   "truncated": len(cands) > MAX_CAND_SHOWN,
                   "scan_capped": scanned >= MAX_INTAKE_SCAN}
        return _coord_trace.write(_coord_trace.KIND_ENTITY_INTAKE, payload,
                                  switch=_coord_trace.ENV_ENTITY_INTAKE)
    except Exception:      # noqa: BLE001 - 留痕面绝不阻断登记
        return False


def _apply_status_changes(state, status_changes, narrative_text: str,
                          round_no: int, report: dict) -> None:
    """回检 AI 的 status_changes → 校验后写 ``coc.status.add_status``。

    每条只做客观校验（分工原则：语义由回检 AI 判断）：
      · ``quote`` 必须非空且是本轮 ``narrative_text`` 的逐字子串；
      · ``kind`` 必须是 ``condition`` / ``equipment``；
      · ``code`` 必须非空；
    通过才调用 ``coc.status.add_status``（唯一状态写口，只写 PC
    core.conditions；不建实体、不查改 item_id 指向的物品、不改 placement）。
    报告 ``status_changes`` 每行记 action=applied/rejected + reason，并同步
    ``status_changes_applied`` / ``status_changes_rejected`` 与计数。
    单条失败只记该条，不抛、不阻断本轮。
    """
    text = str(narrative_text or "")
    r = int(round_no or 0)
    for it in status_changes or []:
        if not isinstance(it, dict):
            continue
        code = str(it.get("code") or "").strip()
        kind = str(it.get("kind") or "").strip().lower()
        value = it.get("value", True)
        if value is None:
            value = True
        item_id = str(it.get("item_id") or "").strip()
        quote = str(it.get("quote") or "").strip()
        row = {"code": code, "kind": kind, "value": value,
               "item_id": item_id, "quote": quote,
               "action": "", "reason": ""}
        if not quote or quote not in text:
            row["action"], row["reason"] = "rejected", "quote_not_verbatim"
        elif kind not in _status.KINDS:
            row["action"], row["reason"] = "rejected", "invalid_kind"
        elif not code:
            row["action"], row["reason"] = "rejected", "empty_code"
        else:
            try:
                wrote = _status.add_status(
                    state, code, kind=kind, value=value,
                    item_id=item_id, source=MODULE_NAME, round_no=r)
            except Exception as e:      # noqa: BLE001 - 单条状态失败不阻断本轮
                wrote = False
                row["reason"] = f"{type(e).__name__}: {e}"
            if wrote:
                row["action"] = "applied"
            else:
                row["action"] = "rejected"
                if not row["reason"]:
                    row["reason"] = "add_status_false"
        report["status_changes"].append(row)
        if row["action"] == "applied":
            report["status_changes_applied"].append(dict(row))
            report["counts"]["status_change_applied"] += 1
        else:
            report["status_changes_rejected"].append(dict(row))
            report["counts"]["status_change_rejected"] += 1


def _apply_item_losses(state, item_losses, narrative_text: str,
                       round_no: int, report: dict,
                       schema_rejected: list[dict] | None = None) -> None:
    """回检 KP 输出 item_losses → 校验后经 ``event_apply`` drop_item 移除 possession。

    每条只做客观校验（分工原则：语义由回检 AI 判断，程序只执行）：
      · ``item_name`` 非空；
      · ``quote`` 非空且是本轮 ``narrative_text`` 的逐字子串（用户输入不算）；
      · 通过后生成一条 ``{"type": "drop_item", "item_name": ...}`` 原语事件，
        交给 ``coc.event_apply.apply_event``（drop_item 只收已登记且 PC 已持有；
        未登记/未持有拒绝零写；成功走 ``inventory.remove`` + placement void）；
      · schema 层因 quote 非逐字/缺字段拒绝的行原样记 rejected，不再写状态；
      · 单条失败只记该条，不抛、不阻断本轮。
    报告 ``item_losses`` 每行记 action=applied/rejected + reason，并同步
    ``item_losses_applied`` / ``item_losses_rejected`` 与计数。
    """
    text = str(narrative_text or "")
    r = int(round_no or 0)
    for it in (schema_rejected or []):
        if not isinstance(it, dict):
            continue
        row = {
            "item_name": str(it.get("item_name") or "").strip(),
            "quote": str(it.get("quote") or "").strip(),
            "action": "rejected",
            "reason": str(it.get("reason") or "schema_rejected"),
        }
        report["item_losses"].append(row)
        report["item_losses_rejected"].append(dict(row))
        report["counts"]["item_loss_rejected"] += 1
    for it in (item_losses or []):
        if not isinstance(it, dict):
            continue
        item_name = str(it.get("item_name") or "").strip()
        quote = str(it.get("quote") or "").strip()
        row = {"item_name": item_name, "quote": quote,
               "action": "", "reason": ""}
        if not item_name:
            row["action"], row["reason"] = "rejected", "item_name_missing"
        elif not quote or not _extract_route.quote_verbatim(quote, text):
            row["action"], row["reason"] = "rejected", "quote_not_verbatim"
        else:
            try:
                from coc import event_apply as _event_apply
                applied = _event_apply.apply_event(
                    state,
                    {"type": "drop_item", "item_name": item_name,
                     "quote": quote},
                    round_no=r)
            except Exception as e:      # noqa: BLE001 - 单条丢失失败不阻断本轮
                applied = {"ok": False, "applied": False,
                           "reason": f"{type(e).__name__}: {e}"}
            if (isinstance(applied, dict) and applied.get("ok")
                    and applied.get("applied")):
                row["action"] = "applied"
                row["event_id"] = str(applied.get("event_id") or "")
            else:
                row["action"] = "rejected"
                row["reason"] = str(
                    (applied or {}).get("reason") or "drop_failed")
        report["item_losses"].append(row)
        if row["action"] == "applied":
            report["item_losses_applied"].append(dict(row))
            report["counts"]["item_loss_applied"] += 1
        else:
            report["item_losses_rejected"].append(dict(row))
            report["counts"]["item_loss_rejected"] += 1


def apply_mentions(state, mentions: list[dict], known: list[dict],
                   round_no: int = 0, player_input: str = "",
                   narrative_text: str = "",
                   status_changes: list[dict] | None = None,
                   candidates: dict | None = None,
                   item_losses: list[dict] | None = None,
                   item_losses_rejected: list[dict] | None = None) -> dict:
    """程序侧落账：对每条指代做匹配/登记/坐标/槽位，返回报告 dict。

    规则（程序侧 + 场景坐标 + 槽位绑定）：
      ⓿ AI 标 negated=true（否定/假设/反事实/想象）→ 整条跳过：不建实体、
         不确认既有实体、不写别名、不写坐标/槽位；报告 action=negated_skipped
         并计入 counts.negated_skipped / negated_skipped 行（非否定路径不变）；
      ① 精确名命中（名字键 = strip+casefold，含大小写/两端空白差异）→ matched_id
         记上；按本轮 AI 标注/当前场景更新坐标（action=none）；
      ② 已知别名命中（同一名字键）→ matched_id 记上（action=none），坐标同样按当前场景更新；
      ③ 未命中但 AI 指认 alias_of（且该名字能对上已知实体）→ 写 alias 条目，
         目标实体不动（action=alias_added），顺带把目标坐标对齐当前场景；
         别名上限 MAX_ALIASES_PER_ENTITY / 长度上限 MAX_ALIAS_CHARS：超限拒绝
         （action=alias_rejected + alias_reject_reason，报告 aliases_rejected/counts.alias_rejected）；
      ④ 仍未命中 → 创建前再按规范化名/别名（strip+casefold）查一遍既有实体（含状态库，
         不只本轮 known）；命中 → 复用，action=confirm_existing；仍未命中才
         create_entity + 写 identity 条目（action=created）并落坐标；
         importance=ambient 且 parent_text 解析不到父 → **不建顶级**（ambient_skipped）。
         item ambient 且父实体是现存 item → **不建实体**，写父 item 的 detail
         条目（action=detail_added，不改 placement/不写别名）；其余父/无父保持
 原路径。 窄兜底：已有 parent/slot 的编号/刻字或内袋/口袋等
         部件/容器，父为现存 item → 同样只写 detail；父不是现存 item → 不建顶层
         item（ambient_skipped）；preferred_name 遇到编号/刻字形态不替换规范名。
 来源约束：仍未命中、本要新建 item 时，若该称呼（或 AI 给的
          alias_of 目标名）已出现在本轮 player_input（name_key 同口径）→ 不建
          实体，action=ambient_skipped / boundary=item_from_player_input；
          其余 kind 与 player_input 为空时旧行为不变。
          依据：分工原则（是否同一个名字/父类型是客观是否，归程序；语义主判仍在
         AI）/ 有序度（命中复用不重复造实体，超限只拒绝别名不阻断本轮）/
         剃刀（复用既有 index 与 add_entry 单写口）。
      ⑤ 任何 place 指代（新建或匹配）→ 走场景切换门：首次允许；之后只有玩家
         输入含移动意图才让 scene.active 指向它，否则记 scene_hold（不报错）。
         `LOCATION_AUTHORITY_ENABLED=1` 时本步**不写 scene.active**：只记
         scene_hold（reason=location_authority），场景指针由地点真源派生。
      ⑥ 指代落到现存实体且 AI 给了 identity_slot → 交 entity_model.bind_slot 裁决：
         首次绑定 / 同实体幂等 / 换实体记 slot_conflict（原绑定不改）；无 slot 不绑。
      ⑦ 扫描前后玩家 scene/parent/coord 变化 → 经 coc.movement.record_move 记一条
         move_event（cause/means 按玩家输入推断，无信号 unknown；只追加）。
         若变化来自「指代命中玩家本人 → 按 scene.active 重落位」，记 echo=true /
         cause=scene_resync / evidence=""（程序侧回迁，不冒充驱动事件）。
      ⑧ 实体证据链（`ENTITY_EVIDENCE_CHAIN=1`，缺省 0）：新建实体的 identity
         条目带 quote（叙事原文逐字片段 ≤20 字）+ place_id（当时的当前节点 id）；
         匹配到已有实体时只给它 source=entity_scan 的空 identity 条目补空值。
         取不到逐字句 → quote="" + 报告 evidence_missing（scan_and_apply 发 trace），
         节点不可得 → place_id="" + 报告 place_missing；开关 0 → 以上全不发生。
      ⑨ 回检状态接入：`status_changes` 逐条校验 quote 是叙事原文子串、kind 合法
         才调 `coc.status.add_status`；不建实体、不写物品栏、不改 placement；
         应用/拒绝分别记报告。
      ⑩ 物品丢失/移除：`item_losses` 逐条校验 quote 是叙事原文逐字片段后，
         生成 drop_item 原语事件交 `coc.event_apply.apply_event`（只收已登记且
         PC 已持有；经 inventory.remove 删 possessions + placement 转 void）；
         schema 已拒的行原样记 rejected；不造物、不碰 HP/线索/时间。
    单条失败只影响该条（action=error），不抛出——扫描是回检旁路，不阻断本轮。
    """
    by_name, by_alias = _build_index(known)
    r = int(round_no or 0)
    _admission_on = place_admission_enabled()
    active = get_active_scene(state).get("entity_id", "")
    # 扫描前记玩家坐标，扫描后比对（记 move_event）。
    _player = movement.player_entity(state)
    _player_id = str((_player or {}).get("id") or "")
    _player_before = _player_placement(state, _player_id) if _player_id else {}
    report: dict = {"round": r, "mentions": [], "created": [], "aliases": [],
                    "details": [], "preferred_name_applied": [],
                    "aliases_rejected": [], "negated_skipped": [],
                    "candidate_links": [], "candidate_rejected": [],
                    "slots": [], "slot_conflicts": [],
                    "status_changes": [], "status_changes_applied": [],
                    "status_changes_rejected": [],
                    "item_losses": [], "item_losses_applied": [],
                    "item_losses_rejected": [],
                    "pool_binds": [], "pool_bind_errors": [], "pool_bind_ms": 0,
                    "pool_replenish_schedule": "", "pool_replenish_pending": False,
                    "error": "", "scene_before": active, "scene_active": active,
                    "scene_hold": [],
                    "counts": {"name": 0, "alias": 0, "llm_alias": 0,
                               "alias_rejected": 0,
                               "created": 0, "error": 0, "ambient_skipped": 0,
                               "detail_added": 0,
                               "preferred_name_applied": 0,
                               "negated_skipped": 0,
                               "candidate_links": 0,
                               "candidate_rejected": 0,
                               "candidate_place_promoted": 0,
                               "status_change_applied": 0,
                               "status_change_rejected": 0,
                               "item_loss_applied": 0,
                               "item_loss_rejected": 0,
                               "slot_bound": 0, "slot_conflict": 0,
                               "pool_bound": 0, "pool_bind_error": 0,
                               "pool_replenish_scheduled": 0,
                               "pool_replenish_deduped": 0,
                               "move_event": 0, "move_echo": 0,
                               "scene_hold": 0}}
    # 约定口径：报告记 candidate_links / rejected；rejected 与
    # candidate_rejected 是同一列表（兼容两种读法）。
    report["rejected"] = report["candidate_rejected"]
    # 地点准入（第一切片）：只在开关开态新增报告位；显式 0 保持旧报告形状。
    if _admission_on:
        report["place_admission_skipped"] = []
        report["counts"]["place_admission_skipped"] = 0
    # 证据链开关（缺省 0）。关态零新字段/零新读取/零 trace；
    # 开态才在报告里加证据观测位，并在匹配/新建分支补 quote/place_id。
    _evidence_on = evidence_chain_enabled()
    _node_id = _current_place_id(state) if _evidence_on else ""
    if _evidence_on:
        report["evidence"] = []
        report["evidence_missing"] = []
        report["place_missing"] = []
        report["evidence_backfilled"] = []
        report["counts"].update({"evidence_quote": 0, "evidence_missing": 0,
                                 "place_ok": 0, "place_missing": 0,
                                 "evidence_backfilled": 0})
    seen: set[str] = set()
    aliases_written: set[tuple[str, str]] = set()
    # item 名匹配同口径 name_key：strip+casefold）；空输入 → 空串，来源检查
    # 不启用，旧行为逐项不变。
    _player_input_key = name_key(player_input) if player_input else ""
    # 状态库规范化索引（按需构建一次）：known 可能落后于状态库（如测试传 []），
    # 创建前用它补查 strip+casefold 的名字/别名命中，防重复建实体。只读，不改状态。
    _state_idx: dict = {"built": False, "by_name": {}, "by_alias": {}}

    def _ensure_state_index() -> None:
        """构建状态库（strip+casefold）名字/别名索引；读失败当空（有序度）。"""
        if _state_idx["built"]:
            return
        _state_idx["built"] = True
        try:
            _sk = known_entities(state)
        except Exception:      # noqa: BLE001 - 只读防呆
            _sk = []
        _sn, _sa = _build_index(_sk)
        _state_idx["by_name"] = _sn
        _state_idx["by_alias"] = _sa

    # 本轮是否有「指代命中玩家本人 → 按 scene.active 重落位」的坐标写入
    # （是 → 扫描后那条事件记 echo，不冒充驱动事件）。
    pc_resync = False

    def _place(eid: str, *, kind: str, importance: str, parent_id: str,
               slot: str, is_new: bool) -> tuple[dict, str]:
        """落坐标 + 记录「这次写入是不是玩家本人的重落位」（echo 判据）。

        只读比较：写之前读玩家坐标，写成功且坐标真的变了 → pc_resync=True。
        重复提及（坐标没变）不置位——幂等写不产生事件，也就没有 echo 可言。
        """
        nonlocal pc_resync
        if not is_new and _location_status_locked(state, eid):
            # 位置账本 unknown/nearby：叙事提及不把已登记 NPC 改回 present；
            # 新 NPC（is_new）缺省落位逻辑不变。
            return {}, ""
        pre = _player_placement(state, _player_id) if (
            _player_id and eid == _player_id) else {}
        p, err = _apply_placement(
            state, eid, kind=kind, importance=importance,
            parent_id=parent_id, slot=slot, active_id=active, is_new=is_new)
        if pre and p and eid == _player_id and not (
                pre.get("scene") == str(p.get("scene_id") or "")
                and pre.get("parent") == str(p.get("parent_id") or "")
                and pre.get("coord") == str(p.get("coord") or "")):
            pc_resync = True
        return p, err

    def _scene_after_place(eid: str) -> None:
        """place 指代命中/新建后按场景门维护 scene.active；不切只记 scene_hold。

        AUTHORITY=1：本函数**不写** scene.active——场景指针由地点真源派生
        （location_authority 写完 clock.now.place 后 set_scene_active）。这里只把
        这次 place 提及记进 scene_hold 报告（reason=location_authority），不判门、
        不写状态；单字「上/进」之类移动意图子串因此不再切场景。
        """
        nonlocal active
        if location_authority_enabled():
            report["scene_hold"].append(
                {"entity_id": eid, "round": r, "reason": "location_authority"})
            report["counts"]["scene_hold"] += 1
            return
        allowed, _reason = scene_switch_decision(state, eid, player_input)
        if not allowed:
            report["scene_hold"].append(
                {"entity_id": eid, "round": r, "reason": "no_move_intent"})
            report["counts"]["scene_hold"] += 1
            return
        try:
            set_scene_active(state, eid, r)
            active = eid
            report["scene_active"] = eid
        except Exception as e:      # noqa: BLE001 - 场景指针失败只标报告
            report["scene_error"] = f"{type(e).__name__}: {e}"

    def _bind_slot_row(row: dict, eid: str) -> None:
        """把本行 AI 提议的身份槽位交给程序裁决；失败只标该行，不阻断本行登记。

        无身份槽位 / 实体未落定 → 不调用（无 slot 不绑）；同实体重复 → bind_slot
        返回 same，不写状态也不进报告（幂等）；换实体 → conflict 记录进报告，
        原绑定由 entity_model 保证一字不动。
        """
        slot_text = str(row.get("slot") or "")
        if not slot_text or not eid:
            return
        try:
            res = entity_model.bind_slot(
                state, eid, slot_text, r, row.get("slot_evidence") or "",
                source=MODULE_NAME)
        except Exception as e:      # noqa: BLE001 - 槽位失败不影响实体登记
            row["slot_error"] = f"{type(e).__name__}: {e}"
            return
        action = str(res.get("action") or "")
        row["slot_action"] = action
        row["slot_id"] = str(res.get("slot_id") or "")
        if action == "bound":
            report["counts"]["slot_bound"] += 1
            report["slots"].append({"slot_id": row["slot_id"], "slot": slot_text,
                                    "entity_id": eid, "round": r})
        elif action == "conflict":
            info = {"slot_id": row["slot_id"], "slot": slot_text,
                    "entity_id": eid,
                    "bound_entity_id": str(res.get("bound_entity_id") or ""),
                    "round": r}
            row["slot_conflict"] = info
            report["counts"]["slot_conflict"] += 1
            report["slot_conflicts"].append(info)

    def _add_item_detail(parent_item_id: str, text: str, row: dict,
                         boundary: str = "") -> None:
        """把依附在现存 item 上的指代落成 detail（唯一 detail 写口）。"""
        entry = entity_model.add_entry(
            state, parent_item_id, "detail", text,
            quote=text, source=MODULE_NAME, round=r)
        row.update({"matched_id": parent_item_id,
                    "entity_id": parent_item_id,
                    "parent_id": parent_item_id,
                    "action": "detail_added",
                    "detail_entry_id": str(entry.get("entry_id") or "")})
        if boundary:
            row["boundary"] = boundary
        report["counts"]["detail_added"] += 1
        report["details"].append({
            "entity_id": parent_item_id, "text": text,
            "entry_id": str(entry.get("entry_id") or ""),
            "quote": text})

    # 候选目录：调用方（scan_and_apply）传入本轮快照；直调 apply 且给了
    # candidate_id 时才按需只读构建一次（旧路径零额外读取）。
    _cand_catalog = candidates if isinstance(candidates, dict) else None
    for m in mentions or []:
        if not isinstance(m, dict):
            continue
        text = normalize_mention(m.get("text"))
        if not text or text in seen:
            continue                      # 同轮同名只处理一次（去重）
        seen.add(text)
        text_key = name_key(text)
        kind = str(m.get("kind") or KIND_UNKNOWN)
        if kind not in KINDS:
            kind = KIND_UNKNOWN
        alias_of = normalize_mention(m.get("alias_of"))
        importance = str(m.get("importance") or "")
        if importance not in IMPORTANCE_LEVELS:
            importance = ""
        place_type = _normalize_place_type(m.get("place_type"))
        parent_text = normalize_mention(m.get("parent_text"))
        # 位置 slot（placement 的 coord 末段）与身份槽位（slot_binding）分开取：
        # 前者进坐标，后者进槽位表；命名沿用设计口径（报告 row["slot"]=身份槽位）。
        position_slot = normalize_mention(m.get("slot"))[:MAX_SLOT_CHARS]
        # 语义边界兜底：仅在已有 parent/slot 的窄形态上启用，不替 AI 判一般语义。
        _attribute_detail = _is_attribute_detail_mention(
            text, kind, parent_text, position_slot)
        identity_slot = normalize_mention(m.get("identity_slot"))[:MAX_SLOT_CHARS]
        slot_evidence = normalize_mention(m.get("slot_evidence"))
        # 用户提案 pair：只带进报告行；是否写入 alias 由 scan_and_apply 在
        # apply_mentions 之后按客观条件（quote 是玩家输入子串等）裁决。
        user_alias = normalize_mention(m.get("user_alias"))
        user_quote = str(m.get("user_quote") or "").strip()
        # 候选指认：AI 只给 candidate_id（可选）；是否可写由程序按目录状态+
        # 逐字证据校验（reference_resolution.check_link）。空串走旧路径。
        candidate_id = normalize_mention(m.get("candidate_id"))
        # 否定/假设/反事实/想象：AI 已判 negated=true → 整条跳过（不读/不建/
        # 不确认/不写别名/不落坐标/不绑槽位）。程序只执行 AI 的布尔，不猜文本。
        if _as_bool(m.get("negated")):
            row = {"text": text, "kind": kind, "importance": importance,
                   "place_type": place_type,
                   "parent_text": parent_text,
                   "slot": identity_slot, "slot_evidence": slot_evidence,
                   "user_alias": user_alias, "user_quote": user_quote,
                   "candidate_id": candidate_id,
                   "position_slot": position_slot, "slot_action": "", "slot_id": "",
                   "matched_id": "", "matched_by": "",
                   "action": "negated_skipped", "entity_id": "",
                   "scene_id": "", "parent_id": "", "coord": "",
                   "negated": True}
            report["negated_skipped"].append(dict(row))
            report["counts"]["negated_skipped"] += 1
            report["mentions"].append(row)
            continue
        parent_id = ""                    # 按需解析：已知名单/全局精确名
        row = {"text": text, "kind": kind, "importance": importance,
               "place_type": place_type,
               "parent_text": parent_text,
               "slot": identity_slot, "slot_evidence": slot_evidence,
               "user_alias": user_alias, "user_quote": user_quote,
               "candidate_id": candidate_id,
               "position_slot": position_slot, "slot_action": "", "slot_id": "",
               "matched_id": "", "matched_by": "", "action": "none",
               "entity_id": "",
               "scene_id": "", "parent_id": "", "coord": ""}
        # 逐字证据写入。无效 id / 无证据 → 保持 pending、记 rejected，不建实体；
        # pending 非 place → 只记关联，不创建、不转正；pending place → 证据成立
        # 后建 place、写 alias、标 resolved；confirmed → 走原 alias/preferred 路径。
        if candidate_id:
            if _cand_catalog is None:
                try:
                    _cand_catalog = _reference_resolution.candidate_catalog(state)
                except Exception:      # noqa: BLE001 - 只读防呆
                    _cand_catalog = {"confirmed": [], "pending": []}
            _link_res = _reference_resolution.check_link(
                _cand_catalog, candidate_id, text, narrative_text)
            _links = _link_res.get("candidate_links") or []
            if _links:
                report["candidate_links"].extend(_links)
                report["counts"]["candidate_links"] += 1
            if not _link_res.get("ok"):
                _rejections = _link_res.get("rejected") or []
                report["candidate_rejected"].extend(_rejections)
                for _rej in _rejections:
                    _reference_resolution.remember_rejection(
                        state, candidate_id, _rej, round_no=r)
                report["counts"]["candidate_rejected"] += 1
                row.update({
                    "action": "candidate_rejected",
                    "candidate_reject_reason": str(
                        _link_res.get("reason") or "invalid_candidate"),
                })
                report["mentions"].append(row)
                continue
            cand = _link_res.get("candidate") or {}
            cand_role = str(_link_res.get("role") or "")
            cand_name = normalize_mention(cand.get("name"))
            cand_type = str(cand.get("type") or cand.get("etype")
                            or "").strip().lower()
            row["candidate_status"] = cand_role
            row["candidate_type"] = cand_type
            row["candidate_name"] = cand_name
            if cand_role == "pending":
                if cand_type == KIND_PLACE:
                    # pending place 转正：证据成立（check_link 已验）+ 候选状态
                    # 为 pending → 建 place、写 alias、标 resolved。不新建重复实体：
                    # 先按规范化名/别名查既有实体，命中则复用。
                    _tid = str(cand.get("temp_id") or candidate_id)
                    _pname = cand_name[:MAX_NAME_CHARS]
                    _pkey = name_key(_pname)
                    _mkey = name_key(text)
                    _peid = (by_name.get(_pkey) or by_alias.get(_pkey)
                             or by_name.get(_mkey) or by_alias.get(_mkey)
                             or "")
                    if not _peid:
                        _ensure_state_index()
                        _peid = (
                            _state_idx["by_name"].get(_pkey)
                            or _state_idx["by_alias"].get(_pkey)
                            or _state_idx["by_name"].get(_mkey)
                            or _state_idx["by_alias"].get(_mkey) or "")
                    if not _peid:
                        try:
                            _ex = (state.find_entity_by_name(_pname)
                                   or state.find_entity_by_name(text))
                            _peid = str((_ex or {}).get("id") or "")
                        except Exception:      # noqa: BLE001 - 查找失败按没有
                            _peid = ""
                    _created_place = False
                    if not _peid and _pname:
                        # 地点准入（第一切片）：pending place 转正同样先过
                        # resident 准入；不允许创建时保持 pending、不伪造实体。
                        _pt_ok, _pt_reason = (True, "")
                        if _admission_on:
                            _pt_ok, _pt_reason = _place_admission_decision(
                                place_type)
                        if not _pt_ok:
                            row.update({
                                "action": "place_admission_skipped",
                                "place_admission_reason": _pt_reason,
                                "place_type": place_type,
                            })
                            report["counts"]["place_admission_skipped"] += 1
                            report["place_admission_skipped"].append(dict(row))
                            if _links:
                                _links[-1]["action"] = "place_admission_skipped"
                            report["mentions"].append(row)
                            continue
                        _peid = _create_place_via_scene_graph(
                            state, _pname, place_type=place_type,
                            round_no=r, kp_text=narrative_text,
                            current_id=_current_place_id(state))
                        if not _peid:
                            row.update({
                                "action": "place_ensure_rejected",
                                "place_type": place_type,
                            })
                            report["mentions"].append(row)
                            continue
                        _created_place = True
                        by_name[_pkey] = _peid
                        if _mkey and _mkey not in by_name:
                            by_alias.setdefault(_mkey, _peid)
                        if _state_idx["built"]:
                            _state_idx["by_name"][_pkey] = _peid
                            _state_idx["by_alias"].pop(_pkey, None)
                            if _mkey and _mkey not in _state_idx["by_name"]:
                                _state_idx["by_alias"].setdefault(_mkey, _peid)
                    if _peid:
                        _resolved_ok = _reference_resolution.mark_pending_resolved(
                            state, _tid, _peid, r,
                            matched_by=("candidate_pending_place"
                                        if _created_place else "candidate_existing"),
                            catalog=_cand_catalog)
                        _alias_written = False
                        if _mkey and _mkey != name_key(_pname):
                            _areason = _alias_reject_reason(state, _peid, text)
                            if not _areason:
                                try:
                                    _alias_written = bool(_write_alias(
                                        state, _peid, text, quote=text,
                                        round_no=r))
                                except Exception as _ae:      # noqa: BLE001
                                    row["alias_error"] = (
                                        f"{type(_ae).__name__}: {_ae}")
                            if _alias_written:
                                report["aliases"].append({
                                    "entity_id": _peid, "alias": text,
                                    "rule": "candidate_pending_place"})
                                report["counts"]["llm_alias"] += 1
                            elif _areason in ("too_long", "limit"):
                                row["alias_reject_reason"] = _areason
                                report["counts"]["alias_rejected"] += 1
                                report["aliases_rejected"].append({
                                    "entity_id": _peid, "alias": text,
                                    "reason": _areason,
                                    "rule": "candidate_pending_place"})
                        if _created_place:
                            report["created"].append({
                                "entity_id": _peid, "name": _pname,
                                "type": KIND_TO_ETYPE[KIND_PLACE],
                                "kind": KIND_PLACE,
                                "via": "candidate_pending_place"})
                            report["counts"]["created"] += 1
                        report["counts"]["candidate_place_promoted"] += 1
                        if _links:
                            _links[-1].update({
                                "action": "promoted_place",
                                "entity_id": _peid,
                                "created": _created_place,
                                "alias_written": _alias_written,
                                "resolved": bool(_resolved_ok),
                            })
                        row.update({
                            "matched_id": _peid, "matched_by": (
                                "candidate_pending_place"
                                if _created_place else "candidate_existing"),
                            "entity_id": _peid,
                            "action": "candidate_place_promoted",
                            "promoted_temp_id": _tid,
                            "alias_written": _alias_written,
                            "pending_resolved": bool(_resolved_ok),
                        })
                    else:
                        _empty_rejection = {
                            "candidate_id": candidate_id, "mention": text,
                            "quote": text,
                            "reason": "empty_candidate_name",
                            "action": "rejected"}
                        report["candidate_rejected"].append(_empty_rejection)
                        _reference_resolution.remember_rejection(
                            state, candidate_id, _empty_rejection, round_no=r)
                        report["counts"]["candidate_rejected"] += 1
                        row.update({"action": "candidate_rejected",
                                    "candidate_reject_reason":
                                        "empty_candidate_name"})
                    report["mentions"].append(row)
                    continue
                # pending 非 place：只记关联；不建实体、不写 alias、不转正。
                # 关联写回原 pending 行，下一轮候选目录可读回；仍不是事实。
                if _links:
                    _links[-1]["action"] = "linked_only"
                    _reference_resolution.remember_pending_link(
                        state, _links[-1], round_no=r)
                row.update({"action": "candidate_link_only",
                            "matched_by": "candidate_pending",
                            "entity_id": "", "matched_id": ""})
                report["mentions"].append(row)
                continue
            # confirmed：原 alias/preferred 路径（把 alias_of 指向候选规范名，
            # 后续既有匹配/别名/preferred 分支照旧执行，不改语义）。
            if _links:
                _links[-1]["action"] = "confirmed_path"
            if cand_name:
                alias_of = cand_name
            row["matched_id"] = str(cand.get("id") or "")
            row["entity_id"] = str(cand.get("id") or "")
        # mention 落 entity_id。规范化名（strip+casefold）/别名复用本轮索引；
        # 未命中短语走 resolve_mention 最长子串（≥2 字）——只读，不新建实体。
        if text_key in by_name or text_key in by_alias:
            row["entity_id"] = by_name.get(text_key) or by_alias.get(text_key)
        else:
            _mention_hit = entity_model.resolve_mention(state, text)
            row["entity_id"] = str((_mention_hit or {}).get("entity_id") or "")
        try:
            eid = by_name.get(text_key) or by_alias.get(text_key)
            if eid:
                _by = "name" if text_key in by_name else "alias"
                row.update({"matched_id": eid, "entity_id": eid,
                            "matched_by": _by})
                report["counts"][_by] += 1
                parent_id = _resolve_mention_parent(
                    state, text, kind, by_name, by_alias, parent_text, row)
                if parent_id == eid:
                    parent_id = ""        # 防自指父
                p = {}
                if not (importance == "ambient" and not parent_id):
                    p, err = _place(
                        eid, kind=kind, importance=importance,
                        parent_id=parent_id, slot=position_slot, is_new=False)
                    _fill_placement_row(row, p, err)
                    if not p and importance == "ambient":
                        row["action"] = "ambient_no_parent"
                if p and p.get("importance") != "ambient" \
                        and _is_place_entity(state, eid, kind):
                    _scene_after_place(eid)
                if _evidence_on:
                    _backfill_evidence(state, eid, text, narrative_text,
                                       _node_id, r, report)
                _bind_slot_row(row, eid)
                report["mentions"].append(row)
                continue
            # ③ AI 指认别名：target 必须能对上已知实体（规范化名/别名；known
            # 没覆盖时补查状态库），否则当作未匹配（不猜）。
            target = None
            if alias_of:
                ak = name_key(alias_of)
                target = by_name.get(ak) or by_alias.get(ak)
                if not target:
                    _ensure_state_index()
                    target = (_state_idx["by_name"].get(ak)
                              or _state_idx["by_alias"].get(ak))
            if target:
                if _attribute_detail:
                    # 编号/刻字/部件/容器即使被 AI 填了 alias_of，也先落父物品
                    # 的 detail；父不是现存 item（且无可用 item target）则不建顶层。
                    _apid = _resolve_mention_parent(
                        state, text, kind, by_name, by_alias, parent_text, row)
                    if not _apid:
                        _apid = target
                    _aparent_item = _existing_item_parent(state, _apid)
                    if _aparent_item:
                        _add_item_detail(_aparent_item, text, row,
                                         boundary="item_attribute")
                    else:
                        row["action"] = "ambient_skipped"
                        row["boundary"] = "item_attribute_no_item_parent"
                        report["counts"]["ambient_skipped"] += 1
                    report["mentions"].append(row)
                    continue
                _pref_done = False
                _pref_req = _as_bool(m.get("preferred_name"))
                if _pref_req and _is_code_or_engraving_name(text):
                    row["preferred_name_blocked"] = "code_or_engraving"
                if _pref_req and not row.get("preferred_name_blocked"):
                    # AI 标 preferred=true → 不新建，canonical 改为 mention text，
                    # 旧 canonical 名写 alias（旧条目原样保留）。条件不成立/写失败
                    # → 回落原 alias 路径（不猜、不改名）。
                    try:
                        _tent = state.get_entity(target)
                    except Exception:      # noqa: BLE001 - 读失败按非 preferred
                        _tent = None
                    _tcore = (((_tent or {}).get("data") or {}).get("core") or {})
                    _old_name = normalize_mention(_tcore.get("name"))
                    _new_name = text[:MAX_NAME_CHARS]
                    _new_key = name_key(_new_name)
                    if (isinstance(_tent, dict)
                            and str(_tent.get("type") or "") == "item"
                            and _old_name and _new_key
                            and _new_key != name_key(_old_name)):
                        try:
                            state.update_entity(
                                target, {"core": {"name": _new_name}},
                                source=MODULE_NAME)
                        except Exception as e:      # noqa: BLE001 - 单条失败不阻断
                            row["preferred_name_error"] = (
                                f"{type(e).__name__}: {e}")
                        else:
                            _pref_done = True
                            _old_key = name_key(_old_name)
                            _alias_written = False
                            _alias_err = ""
                            try:
                                _alias_written = bool(_write_alias(
                                    state, target, _old_name,
                                    quote=_old_name, round_no=r))
                            except Exception as e:      # noqa: BLE001
                                _alias_err = f"{type(e).__name__}: {e}"
                            if _alias_written:
                                report["aliases"].append({
                                    "entity_id": target, "alias": _old_name})
                            # 索引同步：旧名转 alias，新名成为规范名
                            if _old_key:
                                if by_name.get(_old_key) == target:
                                    by_name.pop(_old_key, None)
                                by_alias[_old_key] = target
                                if _state_idx["built"]:
                                    if _state_idx["by_name"].get(
                                            _old_key) == target:
                                        _state_idx["by_name"].pop(
                                            _old_key, None)
                                    _state_idx["by_alias"][_old_key] = target
                            by_name[_new_key] = target
                            by_alias.pop(_new_key, None)
                            if _state_idx["built"]:
                                _state_idx["by_name"][_new_key] = target
                                _state_idx["by_alias"].pop(_new_key, None)
                            row.update({
                                "matched_id": target,
                                "matched_by": "preferred_name",
                                "entity_id": target,
                                "action": "preferred_name_applied",
                                "preferred_name_old": _old_name,
                                "preferred_name_new": _new_name,
                            })
                            _prow = {
                                "entity_id": target,
                                "old_name": _old_name,
                                "new_name": _new_name,
                                "alias_written": _alias_written,
                                "round": r,
                            }
                            if _alias_err:
                                _prow["alias_error"] = _alias_err
                            report["preferred_name_applied"].append(_prow)
                            report["counts"]["preferred_name_applied"] += 1
                if not _pref_done:
                    row.update({"matched_id": target, "matched_by": "llm_alias",
                                "entity_id": target})
                    alias_key = (target, text_key)
                    if alias_key in aliases_written:
                        row["action"] = "alias_dup"
                    else:
                        reason = _alias_reject_reason(state, target, text)
                        if not reason and _write_alias(
                                state, target, text, quote=text, round_no=r):
                            row["action"] = "alias_added"
                            aliases_written.add(alias_key)
                            report["aliases"].append({
                                "entity_id": target, "alias": text})
                            report["counts"]["llm_alias"] += 1
                            if text_key not in by_name:
                                by_alias.setdefault(text_key, target)
                        elif reason in ("too_long", "limit"):
                            row["action"] = "alias_rejected"
                            row["alias_reject_reason"] = reason
                            report["counts"]["alias_rejected"] += 1
                            report["aliases_rejected"].append({
                                "entity_id": target, "alias": text,
                                "reason": reason})
                        else:
                            row["action"] = "alias_known"
                parent_id = _resolve_mention_parent(
                    state, text, kind, by_name, by_alias, parent_text, row)
                if parent_id == target:
                    parent_id = ""
                if not (importance == "ambient" and not parent_id):
                    p, err = _place(
                        target, kind=kind, importance=importance,
                        parent_id=parent_id, slot=position_slot, is_new=False)
                    _fill_placement_row(row, p, err)
                if _evidence_on:
                    _backfill_evidence(state, target, text, narrative_text,
                                       _node_id, r, report)
                _bind_slot_row(row, target)
                report["mentions"].append(row)
                continue
            # ④ 未匹配 → ambient 先判父；无父则不建顶级
            parent_id = _resolve_mention_parent(
                state, text, kind, by_name, by_alias, parent_text, row)
            if importance == "ambient" and (not parent_id or parent_id == text):
                row["action"] = "ambient_skipped"
                report["counts"]["ambient_skipped"] += 1
                report["mentions"].append(row)
                continue
            existed = None
            try:
                existed = state.find_entity_by_name(text)
            except Exception:      # noqa: BLE001 - 查找失败按没有处理，下面 create 兜底
                existed = None
            eid2 = str((existed or {}).get("id") or "")
            existed_by = "name" if eid2 else ""
            if not eid2:
                # 旧精确名没中 → 创建前按规范化名/别名（strip+casefold）查既有实体：
                # 命中复用，不新建（M3 重复收口；不改变 ambient/漏抽策略）。
                _ensure_state_index()
                eid2 = (_state_idx["by_name"].get(text_key)
                        or _state_idx["by_alias"].get(text_key) or "")
                if eid2:
                    existed_by = ("name" if text_key in _state_idx["by_name"]
                                  else "alias")
            if eid2:
                row.update({"matched_id": eid2, "matched_by": existed_by,
                            "entity_id": eid2, "action": "confirm_existing"})
                report["counts"][existed_by] += 1
                if not (importance == "ambient" and not parent_id):
                    p, err = _place(
                        eid2, kind=kind, importance=importance,
                        parent_id=parent_id, slot=position_slot, is_new=False)
                    _fill_placement_row(row, p, err)
                if _evidence_on:
                    _backfill_evidence(state, eid2, text, narrative_text,
                                       _node_id, r, report)
                _bind_slot_row(row, eid2)
                report["mentions"].append(row)
                continue
            # 部件/描述不建独立实体，落到父 item 的 detail 条目；不写别名、
            # 不改 placement、不绑槽位（detail 不是可获取的独立 item）。
            # 依据：分工原则（称呼是 AI 标出的客观指代，归父记账不判剧情）/
            # AI 判断权保留（不替 AI 决定部件归属之外的事）/ 有序度（父实体
            # 读失败按非 item 回落原路径）/ 剃刀（复用 add_entry 单写口）/
            # 开关法（只在扫描开态、未命中新建分支内发生，其余路径不变）。
            parent_item_id = _existing_item_parent(state, parent_id)
            if _attribute_detail and not parent_item_id:
                # 语义边界兜底：附属在物品上的编号/刻字/部件/容器若父不是
                # 现存 item（含解析不到、父是地点），不得退化成顶层 item。
                row["action"] = "ambient_skipped"
                row["boundary"] = "item_attribute_no_item_parent"
                report["counts"]["ambient_skipped"] += 1
                report["mentions"].append(row)
                continue
            if kind == KIND_ITEM and parent_item_id and (
                    importance == "ambient" or _attribute_detail):
                _add_item_detail(
                    parent_item_id, text, row,
                    boundary=("item_attribute" if _attribute_detail else ""))
                report["mentions"].append(row)
                continue
            # PLACE_ALIAS_MERGE：同址同名族已登记 → 归一到既有节点（不建第二个
            # 实体），新名记为别名；开关 0 → 零读取。
            _am = _alias_merge_lookup(state, text, kind, parent_id)
            if _am.get("merged"):
                _tid = str(_am.get("target_id") or "")
                if _tid:
                    row.update({
                        "matched_id": _tid, "entity_id": _tid,
                        "matched_by": "alias_merge", "action": "alias_merge",
                        "alias_merge_rule": str(_am.get("rule") or ""),
                        "alias_merge_target": str(_am.get("target_name") or ""),
                    })
                    if _write_alias(state, _tid, text, text, r):
                        report["aliases"].append({
                            "entity_id": _tid, "alias": text,
                            "rule": "alias_merge"})
                        report["counts"]["llm_alias"] += 1
                        if text_key not in by_name:
                            by_alias.setdefault(text_key, _tid)
                    else:
                        reason = _alias_reject_reason(state, _tid, text)
                        if reason in ("too_long", "limit"):
                            row["alias_reject_reason"] = reason
                            report["counts"]["alias_rejected"] += 1
                            report["aliases_rejected"].append({
                                "entity_id": _tid, "alias": text,
                                "reason": reason, "rule": "alias_merge"})
                    if not (importance == "ambient" and not parent_id):
                        p, err = _place(
                            _tid, kind=kind, importance=importance,
                            parent_id="", slot=position_slot, is_new=False)
                        _fill_placement_row(row, p, err)
                    if _evidence_on:
                        _backfill_evidence(state, _tid, text, narrative_text,
                                           _node_id, r, report)
                    _bind_slot_row(row, _tid)
                    report["mentions"].append(row)
                    continue
            # 的属性名/编号刻字/附属部件容器，不再退化成顶层 item。detail 分支与
            # alias/preferred/negated 路径都在本守卫之前，语义不变。
            _name_boundary = (
                item_name_boundary_reason(text) if kind == KIND_ITEM else "")
            if _name_boundary:
                row["action"] = "ambient_skipped"
                row["boundary"] = _name_boundary
                report["counts"]["ambient_skipped"] += 1
                report["mentions"].append(row)
                continue
            # 本轮 player_input（name_key 同口径：strip+casefold 子串），说明是
            # 玩家先说出、KP 回显的指代 → 不建新实体（只跳过这条新建，不阻断
            # 本轮；与既有 ambient_skipped 同构：report 行 + counts + 汇总
            # trace）。已知 item/alias/detail/非 item 路径都在本分支之前，不变。
            if kind == KIND_ITEM and _player_input_key:
                _candidate_keys = [name_key(text)]
                if alias_of:
                    _candidate_keys.append(name_key(alias_of))
                if any(k and k in _player_input_key
                       for k in _candidate_keys):
                    row["action"] = "ambient_skipped"
                    row["boundary"] = "item_from_player_input"
                    report["counts"]["ambient_skipped"] += 1
                    report["mentions"].append(row)
                    continue
            # 地点准入（第一切片）：新建 place 前先过 resident 类型准入；
            # 仅 region/site/room 放行，micro/threshold/缺类型/未知类型不建
            # （micro/threshold 即使有 parent 也不建独立 place）。其他 kind
            # 不走本闸；显式 0 时 _admission_on=False 走旧直接创建路径。
            if kind == KIND_PLACE and _admission_on:
                _pt_ok, _pt_reason = _place_admission_decision(place_type)
                if not _pt_ok:
                    row.update({
                        "action": "place_admission_skipped",
                        "place_admission_reason": _pt_reason,
                        "place_type": place_type,
                    })
                    report["counts"]["place_admission_skipped"] += 1
                    report["place_admission_skipped"].append(dict(row))
                    report["mentions"].append(row)
                    continue
            etype = KIND_TO_ETYPE.get(kind, "unknown")
            if kind == KIND_PLACE:
                new_id = _create_place_via_scene_graph(
                    state, text, place_type=place_type, round_no=r,
                    kp_text=narrative_text,
                    current_id=_current_place_id(state))
                if not new_id:
                    row.update({
                        "action": "place_ensure_rejected",
                        "place_type": place_type,
                    })
                    report["mentions"].append(row)
                    continue
            else:
                new_id = state.create_entity(
                    etype, {"core": {"name": text[:MAX_NAME_CHARS]}},
                    source=MODULE_NAME, round_no=r)
            _write_identity(state, new_id, text[:MAX_NAME_CHARS], r,
                            mention=text, narrative=narrative_text,
                            place_id=_node_id, report=report)
            # 新建 npc 且尚无池卡 → 取下一张 unused 绑上（只写卡侧；不改名字/
            # 不转写；池空或无 unused = 零动作）。
            if etype == "npc":
                _bind_pool_card(state, new_id, r, report)
            by_name[text_key] = new_id      # 同轮后续同指代（含大小写差异）直接命中
            if _state_idx["built"]:
                _state_idx["by_name"][text_key] = new_id
                _state_idx["by_alias"].pop(text_key, None)
            p, err = _place(
                new_id, kind=kind, importance=importance,
                parent_id=parent_id, slot=position_slot, is_new=True)
            _fill_placement_row(row, p, err)
            if p and p.get("importance") != "ambient" \
                    and _is_place_entity(state, new_id, kind):
                _scene_after_place(new_id)
            _bind_slot_row(row, new_id)
            row.update({"matched_id": new_id, "matched_by": "new",
                        "entity_id": new_id, "action": "created"})
            report["created"].append({"entity_id": new_id, "name": text,
                                      "type": etype, "kind": kind,
                                      "placement": dict(p)})
            report["counts"]["created"] += 1
            # 实体入库留痕（只写留痕，不改任何判定）：新建实体落一条「同址候选」
            # 记录；开关 ENTITY_INTAKE_TRACE 缺省关 → coord_trace 首行返回 False
            # （零写入）；写失败只 warn，不影响登记。
            try:
                trace_intake(state, r, entity_id=new_id, name=text,
                             etype=etype, kind=kind, placement=p)
            except Exception as _ct_e:      # noqa: BLE001 - 留痕面零行为
                print(f"[coord_trace] warn T2 入库留痕异常（主流程不受影响）: "
                      f"{type(_ct_e).__name__}: {_ct_e}", flush=True)
        except Exception as e:      # noqa: BLE001 - 单条失败只记该条，不阻断
            row["action"] = "error"
            row["error"] = f"{type(e).__name__}: {e}"
            report["counts"]["error"] += 1
        report["mentions"].append(row)
    # 扫描后比对玩家坐标，变了就记事件（只追加）。
    # echo 消解：若这次变化来自本轮「玩家本人指代 → scene.active 重落位」，
    # 记 echo=true（cause=scene_resync、evidence 空），不冒充驱动事件。
    _record_player_move(state, _player_id, _player_before, r, player_input,
                        report, echo=pc_resync)
    report["scene_active"] = active
    # 回检状态接入：只校验 quote/kind 后写 PC status；不建实体/不碰物品/不改坐标。
    _apply_status_changes(state, status_changes, narrative_text, r, report)
    _apply_item_losses(state, item_losses, narrative_text, r, report,
                       schema_rejected=item_losses_rejected)
    # 旁路 mention log：决策已全部落定后才读报告写入，不改任何扫描/登记结果。
    _record_mention_log(state, report, narrative_text, r)
    return report


def _write_user_proposal_aliases(state, report: dict, player_input: str,
                                 round_no: int) -> None:
    """回检 AI 的「用户提案 pair」→ 写实体 alias（程序只验客观条件）。

    在 ``apply_mentions`` 之后读报告行：同一行的 ``user_alias``（用户提案短
    称呼）与 ``user_quote``（用户原话证据）都非空才是 pair；无 pair 不写。
    程序校验（分工原则：客观是否归程序，语义配对是 AI 的判断）：
      · ``user_quote`` 必须是本轮 ``player_input`` 的逐字子串；
      · alias 非空且不等于该实体名（name_key 同口径）；
      · 该行必须已落到实体（排除 error/ambient_skipped/negated_skipped 与无 entity_id）；
      · 写入走 ``_write_alias`` 单点（重复/长度/上限照旧裁决）。
    只追加 alias 条目与报告 aliases 行，不改既有 mention/created/alias
    action 语义；单个 pair 失败只记报告位，不抛不阻断本轮。
    """
    pi = str(player_input or "")
    if not pi:
        return                        # 无玩家输入 → 任何非空 quote 都不是子串
    mentions = report.get("mentions") if isinstance(report, dict) else None
    if not isinstance(mentions, list):
        return
    r = int(round_no or 0)
    for row in mentions:
        if not isinstance(row, dict):
            continue
        alias = normalize_mention(row.get("user_alias"))
        quote = str(row.get("user_quote") or "").strip()
        if not alias or not quote:
            continue                  # 无 pair 不写
        if quote not in pi:
            row["user_alias_reject_reason"] = "quote_not_in_player_input"
            continue
        if str(row.get("action") or "") in ("error", "ambient_skipped",
                                            "negated_skipped"):
            continue
        eid = str(row.get("entity_id") or row.get("matched_id") or "")
        if not eid:
            continue
        try:
            ent = state.get_entity(eid)
        except Exception:      # noqa: BLE001 - 只读防呆：读不到不写
            ent = None
        core = ((ent or {}).get("data") or {}).get("core") or {}
        entity_name = normalize_mention(core.get("name"))
        if not entity_name:
            continue
        if name_key(alias) == name_key(entity_name):
            row["user_alias_reject_reason"] = "same_as_entity_name"
            continue
        try:
            wrote = _write_alias(state, eid, alias, quote=quote, round_no=r)
        except Exception as e:      # noqa: BLE001 - 单个 pair 失败不阻断本轮
            row["user_alias_error"] = f"{type(e).__name__}: {e}"
            continue
        if wrote:
            row["user_alias_written"] = True
            report.setdefault("aliases", []).append(
                {"entity_id": eid, "alias": alias, "user_quote": quote})
            report.setdefault("counts", {})["llm_alias"] = int(
                report.get("counts", {}).get("llm_alias", 0)) + 1
        else:
            reason = _alias_reject_reason(state, eid, alias)
            row["user_alias_reject_reason"] = reason or "known"
            if reason in ("too_long", "limit"):
                report.setdefault("aliases_rejected", []).append(
                    {"entity_id": eid, "alias": alias,
                     "reason": reason, "rule": "user_pair"})
                report.setdefault("counts", {})["alias_rejected"] = int(
                    report.get("counts", {}).get("alias_rejected", 0)) + 1


def _pending_entry_is_place(entry: dict) -> bool:
    """pending 提案的类型字段是否指 place（只读既有字段，不猜）。

    结构化提取 pending 行用 ``etype``；entity_intake 提案另有
    ``etype_hint`` / ``type_hint``。任一为 place（忽略大小写）即视为 place；
    读不到 → False（非 place 不自动登记）。
    """
    for key in ("etype", "etype_hint", "type_hint", "type", "entity_type"):
        if str(entry.get(key) or "").strip().lower() == KIND_PLACE:
            return True
    return False


def reconcile_pending_entities(state, round_no: int = 0,
                               narrative_text: str = "") -> dict:
    """轮末对账 ``extraction.temp`` 的 pending 实体。

    规则：
      · 只处理 ``kind=pending_entity`` 且 ``status=pending`` 的行；
      · 用当前名册（``known_entities``，含 core.name / core.aliases / alias 条目）
        的精确 name/alias（strip+casefold）命中 → 写
        ``status="resolved"`` + ``entity_id`` + ``resolved_round``；
      · 未命中且类型为 place、name 逐字出现在本轮 ``narrative_text`` 里 →
        经 ``state.create_entity('place', ..., source=entity_scan)`` 建立实体
        （不写别名/不改 placement），并同上标 resolved（matched_by=place_created）；
      · 其余（非 place / name 不在叙事 / 空叙事）未命中保持 pending，不动其它
        字段；非 place 不自动登记、不新建。
    返回报告 ``{round, resolved[], unmatched[], created[], error}``；任何异常只记 error。
    """
    r = int(round_no or 0)
    text = str(narrative_text or "")
    _admission_on = place_admission_enabled()
    rep: dict = {"round": r, "resolved": [], "unmatched": [],
                 "created": [], "error": ""}
    if _admission_on:
        rep["place_admission_skipped"] = []
        rep["counts"] = {"place_admission_skipped": 0}
    try:
        temp = state.get_data(EXTRACTION_TYPE, EXTRACTION_TEMP_KEY, []) or []
    except Exception as e:      # noqa: BLE001 - 对账失败不阻断本轮
        rep["error"] = f"{type(e).__name__}: {e}"
        return rep
    if not isinstance(temp, list):
        return rep
    try:
        by_name, by_alias = _build_index(known_entities(state))
    except Exception as e:      # noqa: BLE001 - 名册读失败不阻断本轮
        rep["error"] = f"{type(e).__name__}: {e}"
        return rep
    changed = False
    for entry in temp:
        if not isinstance(entry, dict):
            continue
        if str(entry.get("kind") or "") != PENDING_KIND_ENTITY:
            continue
        if str(entry.get("status") or "") != PENDING_STATUS_PENDING:
            continue
        name = normalize_mention(entry.get("name"))
        key = name_key(name)
        temp_id = str(entry.get("id") or "")
        eid = (by_name.get(key) or by_alias.get(key) or "") if key else ""
        matched_by = ("name" if key in by_name else "alias") if eid else ""
        created_here = False
        if (not eid and key and name and text and name in text
                and _pending_entry_is_place(entry)):
            # 地点准入（第一切片）：pending place 新建与 apply_mentions 同闸；
            # 缺 place_type/micro/threshold/未知 → 不建，保持 pending。
            _ptype = _normalize_place_type(entry.get("place_type"))
            _pt_ok, _pt_reason = (True, "")
            if _admission_on:
                _pt_ok, _pt_reason = _place_admission_decision(_ptype)
            if not _pt_ok:
                rep["place_admission_skipped"].append({
                    "temp_id": temp_id, "name": name,
                    "place_type": _ptype, "reason": _pt_reason,
                })
                rep["counts"]["place_admission_skipped"] += 1
            else:
                try:
                    eid = _create_place_via_scene_graph(
                        state, name, place_type=_ptype, round_no=r,
                        kp_text=text, current_id=_current_place_id(state))
                except Exception as e:      # noqa: BLE001 - 单条失败只记该条
                    eid = ""
                    rep.setdefault("create_errors", []).append({
                        "temp_id": temp_id, "name": name,
                        "error": f"{type(e).__name__}: {e}"})
                if eid:
                    created_here = True
                    matched_by = "place_created"
                    by_name[key] = eid
                    by_alias.pop(key, None)
                    rep["created"].append({
                        "temp_id": temp_id, "name": name, "entity_id": eid})
        if not key or not eid:
            rep["unmatched"].append({"temp_id": temp_id, "name": name})
            continue
        entry["status"] = PENDING_STATUS_RESOLVED
        entry["entity_id"] = eid
        entry["resolved_round"] = r
        changed = True
        rep["resolved"].append({
            "temp_id": temp_id,
            "name": name,
            "entity_id": eid,
            "matched_by": matched_by or ("place_created" if created_here else ""),
            "created": created_here,
        })
    if changed:
        try:
            state.set_data(EXTRACTION_TYPE, EXTRACTION_TEMP_KEY, temp,
                           source=MODULE_NAME)
        except Exception as e:      # noqa: BLE001 - 写失败只记报告
            rep["error"] = f"{type(e).__name__}: {e}"
    return rep


# 钩子把 ctx.gateway 放进请求作用域（ContextVar），供 scan_and_apply 在对账之后
# 调 gateway.replay_deferred()；scan_and_apply 也接受显式 gateway 参数（测试/直调）。
# 不改钩子对 scanner().scan_and_apply 的调用签名（旧 stub/旧测试零感知）。
_ACTIVE_GATEWAY: ContextVar = ContextVar("entity_scan_active_gateway", default=None)
# 钩子把本轮 entity_scan 最小的 ProposalScope 放进请求作用域，供
# scan_and_apply 把扫描结果登记成事件提案（不改钩子对 scan_and_apply 的调用
# 签名；旧 stub/旧测试零感知）。提交由 game_loop 在本轮提交阶段调用一次。
_ACTIVE_ENTITY_SCOPE: ContextVar = ContextVar(
    "entity_scan_active_scope", default=None)


def _save_report(state, report: dict) -> None:
    """落报告：last 覆盖 + rounds 追加（保留最近 KEEP_ROUNDS 轮）。"""
    _ensure_type(state)
    rounds = state.get_data(STATE_TYPE, REPORT_ROUNDS_KEY, []) or []
    rounds = [r for r in rounds if isinstance(r, dict)]
    rounds.append(report)
    state.set_data(STATE_TYPE, REPORT_ROUNDS_KEY,
                   rounds[-KEEP_ROUNDS:], source=MODULE_NAME)
    state.set_data(STATE_TYPE, REPORT_LAST_KEY, report, source=MODULE_NAME)


def _save_report_replace(state, report: dict) -> None:
    """提交后回填报告：同轮末条替换、否则追加（不产生重复轮记录）。"""
    _ensure_type(state)
    rounds = state.get_data(STATE_TYPE, REPORT_ROUNDS_KEY, []) or []
    rounds = [r for r in rounds if isinstance(r, dict)]
    try:
        same = bool(rounds) and int(rounds[-1].get("round", -1) or 0) == int(
            report.get("round", 0) or 0)
    except (TypeError, ValueError):
        same = False
    if same:
        rounds[-1] = report
    else:
        rounds.append(report)
    state.set_data(STATE_TYPE, REPORT_ROUNDS_KEY,
                   rounds[-KEEP_ROUNDS:], source=MODULE_NAME)
    state.set_data(STATE_TYPE, REPORT_LAST_KEY, report, source=MODULE_NAME)


# ============================================================
# Phase 5：entity_scan 事件提案 → RoundChangeSet / 提交阶段 writer
# ============================================================
# 分工原则：扫描/抽取只产客观提案，程序侧 apply_mentions 与其副作用（登记/
# 别名/槽位/mention_log/状态变化）只在 commit_round 提交阶段执行一次；
# AI 判断权保留：程序不预判、不凭用户输入造实体事实；开关法：提案期零状态
# 写入；剃刀：复用 ProposalScope/commit_round，不新建实体专用事务层。
def _entity_proposal_exists(scope, round_no: int):
    """本轮 scope 里是否已有未决的 world.entity 事实提案（无 → None）。"""
    if scope is None:
        return None
    r = int(round_no or 0)
    try:
        for p in (getattr(scope, "proposals", ()) or ()):
            if (str(getattr(p, "event_type", "") or "") == ENTITY_EVENT_TYPE
                    and int(getattr(p, "round_no", 0) or 0) == r
                    and str(getattr(p, "status", "") or "")
                    in _tp.OPEN_PROPOSAL_STATUSES):
                return p
    except Exception:      # noqa: BLE001 - 坏对象按无提案
        return None
    return None


def _build_entity_scan_proposal(scope, report: dict, *, known,
                                round_no: int, player_input: str,
                                narrative_text: str, candidates):
    """把一次扫描结果登记成 world.entity 事件提案（fact_proposal，kp_output）。

    证据 = 本轮 KP 叙事原文（本提案只描述对它的程序登记结果，不猜不补）；
    op 只携带扫描结果快照，真正写入由提交口调 ``apply_write`` 一次。
    """
    r = int(round_no or 0)
    raw = copy.deepcopy(report if isinstance(report, dict) else {})
    mentions = (raw.get("mentions")
                if isinstance(raw.get("mentions"), list) else [])
    status_changes = (raw.get("status_changes")
                      if isinstance(raw.get("status_changes"), list) else [])
    item_losses = (raw.get("item_losses")
                   if isinstance(raw.get("item_losses"), list) else [])
    args = {"round": r, "mentions": copy.deepcopy(mentions),
            "status_changes": copy.deepcopy(status_changes),
            "item_losses": copy.deepcopy(item_losses)}
    key = _tp.idempotency_key(
        session_id=str(getattr(scope, "session_id", "") or ""),
        round_no=r, call_seq=0, tool=ENTITY_EVENT_TYPE, args=args)
    body = str(narrative_text or "")[:MAX_TEXT_CHARS]
    builder = _tp.ProposalBuilder(
        scope, tool=ENTITY_EVENT_TYPE,
        intent_id=f"entity_scan:{r}", args=args, writer="engine",
        call_seq=0, draft_text=str(narrative_text or ""),
        idempotency_key_value=key,
        source_kind=_tp.SOURCE_KP_OUTPUT,
        authority=_tp.AUTHORITY_FACT_PROPOSAL,
        merge_key=(r, "entity", "scan"),
        event_type=ENTITY_EVENT_TYPE)
    builder.add_evidence(body)
    builder.apply_entity_scan({
        "round": r,
        "narrative_text": str(narrative_text or ""),
        "player_input": str(player_input or ""),
        "report": raw,
        "known": copy.deepcopy(known if isinstance(known, list) else []),
        "candidates": copy.deepcopy(
            candidates if isinstance(candidates, dict) else {}),
    })
    return builder.build()


def find_commit_result(commit_report):
    """从 RoundCommitReport 取 apply_entity_scan 的 applied report 与提交摘要。"""
    info = {
        "committed": len(getattr(commit_report, "committed", ()) or ()),
        "rejected": len(getattr(commit_report, "rejected", ()) or ()),
        "rolled_back": bool(getattr(commit_report, "rolled_back", False)),
        "error": str(getattr(commit_report, "error", "") or ""),
    }
    for receipt in (getattr(commit_report, "committed", ()) or ()):
        for row in (getattr(receipt, "writes", ()) or ()):
            if str((row or {}).get("op") or "") != "apply_entity_scan":
                continue
            result = (row or {}).get("result")
            if isinstance(result, dict):
                return copy.deepcopy(result), info
    return None, info


def apply_write(state, round_no: int, payload: dict) -> dict:
    """提交阶段 entity scan writer：唯一落账面（只由 commit_round 调用一次）。

    按扫描快照顺序执行：apply_mentions（登记/别名/槽位/mention_log/状态变化）
    → 用户提案 pair alias → 轮末 pending 对账 → 落报告。保留原业务语义与拒绝
    语义（单条失败不阻断批内其余条目）；不再有 pre_persist 直写路径。
    """
    p = payload if isinstance(payload, dict) else {}
    r = int(round_no or p.get("round") or 0)
    raw = p.get("report") if isinstance(p.get("report"), dict) else {}
    scan_report = copy.deepcopy(raw)
    mentions = (scan_report.get("mentions")
                if isinstance(scan_report.get("mentions"), list) else [])
    status_changes = (scan_report.get("status_changes")
                      if isinstance(scan_report.get("status_changes"), list)
                      else [])
    item_losses = (scan_report.get("item_losses")
                   if isinstance(scan_report.get("item_losses"), list)
                   else [])
    item_losses_rejected = (
        scan_report.get("item_losses_rejected")
        if isinstance(scan_report.get("item_losses_rejected"), list) else [])
    known = p.get("known") if isinstance(p.get("known"), list) else []
    candidates = (p.get("candidates")
                  if isinstance(p.get("candidates"), dict) else None)
    narrative_text = str(p.get("narrative_text") or "")
    player_input = str(p.get("player_input") or "")
    applied = apply_mentions(
        state, mentions, known, r, player_input=player_input,
        narrative_text=narrative_text,
        status_changes=status_changes, candidates=candidates,
        item_losses=item_losses, item_losses_rejected=item_losses_rejected)
    final = scan_report
    final.update(applied)
    final["round"] = r
    _write_user_proposal_aliases(state, final, player_input, r)
    final["pending_reconcile"] = reconcile_pending_entities(
        state, r, narrative_text=narrative_text)
    _save_report(state, final)
    return final


def _emit_scan_trace(bus, report: dict, round_no: int) -> None:
    """发扫描汇总 trace（提交后回填路径与钩子直调路径共用）。"""
    if bus is None or not isinstance(report, dict):
        return
    counts = report.get("counts") or {}
    r = int(round_no or 0)
    bus.trace(MODULE_NAME, "scan",
              f"round={r} 指代 {len(report.get('mentions') or [])} 条："
              f"名 {counts.get('name', 0)}/别名 {counts.get('alias', 0)}/"
              f"新别名 {counts.get('llm_alias', 0)}/"
              f"登记 {counts.get('created', 0)}/错 {counts.get('error', 0)}"
              f"（{report.get('latency_ms', 0)}ms）"
              f"场景={report.get('scene_active') or '无'}"
              f"{(' 场景门hold ' + str(counts.get('scene_hold', 0))) if counts.get('scene_hold') else ''}"
              f"{(' 槽位绑 ' + str(counts.get('slot_bound', 0))) if counts.get('slot_bound') else ''}"
              f"{(' 槽位冲突 ' + str(counts.get('slot_conflict', 0))) if counts.get('slot_conflict') else ''}"
              f"{(' 移动事件 ' + str(counts.get('move_event', 0))) if counts.get('move_event') else ''}"
              f"{(' echo ' + str(counts.get('move_echo', 0))) if counts.get('move_echo') else ''}"
              f"{(' 证据 ' + str(counts.get('evidence_quote', 0))) if counts.get('evidence_quote') else ''}"
              f"{(' 证据缺 ' + str(counts.get('evidence_missing', 0))) if counts.get('evidence_missing') else ''}"
              f"{(' 节点缺 ' + str(counts.get('place_missing', 0))) if counts.get('place_missing') else ''}"
              f"{(' ambient跳过 ' + str(counts.get('ambient_skipped', 0))) if counts.get('ambient_skipped') else ''}"
              f"{(' 否定跳过 ' + str(counts.get('negated_skipped', 0))) if counts.get('negated_skipped') else ''}"
              f"{(' 地点准入跳过 ' + str(counts.get('place_admission_skipped', 0))) if counts.get('place_admission_skipped') else ''}")


def finalize_commit(state, round_no: int, result: dict | None = None, *,
                    pending_report: dict | None = None,
                    replay: dict | None = None, bus=None,
                    emit_scan_trace: bool = False,
                    commit_info: dict | None = None) -> dict:
    """提交后回填报告：补 deferred_replay / 证据链 trace / 补池调度 / 落报告。

    只写观测面（报告/补池调度），不改本轮已提交的实体/别名/槽位/日志/状态；
    任何异常只记 report_error，不向上抛、不阻断本轮。
    """
    r = int(round_no or 0)
    base = (result if isinstance(result, dict)
            else (pending_report if isinstance(pending_report, dict)
                  else {"round": r}))
    report = copy.deepcopy(base)
    report["round"] = r
    if isinstance(commit_info, dict) and commit_info:
        report["commit"] = copy.deepcopy(commit_info)
    if isinstance(replay, dict):
        report["deferred_replay"] = copy.deepcopy(replay)
    if evidence_chain_enabled():
        try:
            if bus is not None:
                for miss in report.get("evidence_missing") or []:
                    bus.trace(
                        MODULE_NAME, "evidence_missing",
                        f"round={r} "
                        f"entity={miss.get('entity_id', '')} "
                        f"name={miss.get('name', '')} "
                        f"称呼={miss.get('mention', '')} "
                        f"→ quote 置空（取不到逐字原句，不编）")
                for miss in report.get("place_missing") or []:
                    bus.trace(
                        MODULE_NAME, "place_missing",
                        f"round={r} "
                        f"entity={miss.get('entity_id', '')} "
                        f"name={miss.get('name', '')} "
                        f"→ place_id 置空（当前节点不可得）")
        except Exception:      # noqa: BLE001 - trace 面不影响本轮回检
            pass
    if report.get("pool_binds"):
        try:
            status = schedule_replenish(state, r, bus)
            report["pool_replenish_schedule"] = status
            report["pool_replenish_pending"] = pending_replenish(state)
            counts = report.setdefault("counts", {})
            if status == "scheduled":
                counts["pool_replenish_scheduled"] = int(
                    counts.get("pool_replenish_scheduled", 0) or 0) + 1
                _replenish_trace(
                    bus, "replenish_schedule",
                    f"round={r} 绑定 "
                    f"{len(report.get('pool_binds') or [])} 张 → "
                    f"异步补池任务已调度（不等待）")
            elif status == "deduped":
                counts["pool_replenish_deduped"] = int(
                    counts.get("pool_replenish_deduped", 0) or 0) + 1
                _replenish_trace(
                    bus, "replenish_schedule",
                    f"round={r} 绑定 "
                    f"{len(report.get('pool_binds') or [])} 张 → "
                    f"同池已有补池任务，去重（不再新建）")
        except Exception as e:      # noqa: BLE001 - 补池调度失败不阻断
            report["pool_replenish_error"] = f"{type(e).__name__}: {e}"
    if emit_scan_trace:
        try:
            _emit_scan_trace(bus, report, r)
        except Exception:      # noqa: BLE001 - trace 面失败不阻断
            pass
    try:
        _save_report_replace(state, report)
    except Exception as e:      # noqa: BLE001 - 报告落盘失败不影响本轮
        report["report_error"] = f"{type(e).__name__}: {e}"
    return report


def _extract_error_text(error) -> str:
    """统一内核错误串 → entity_scan 旧报告错误口径（兼容旧测试/调用方）。"""
    err = str(error or "").strip()
    if not err:
        return ""
    if err == "timeout":
        return "timeout"
    if err == "no_llm":
        return ("RuntimeError: entity_scan: 未绑定 llm"
                "（coc/assembly 应注入同一实例）")
    if err.startswith("llm_exception:"):
        return err[len("llm_exception:"):]
    if err.startswith("llm_fork_exception:"):
        return "RuntimeError: " + err[len("llm_fork_exception:"):]
    return err


# ============================================================
# 扫描器
# ============================================================
class EntityMentionScanner:
    """回检实体指代扫描器。

    只做两件事：① 调一次判定 LLM 拿「称呼/类别/别名指认」；② 交给程序侧
    `apply_mentions` 落账，并把报告写进 state。**不登记、不判剧情、不改正文。**

    用法::

        scanner = EntityMentionScanner(llm)          # 或 None（取 bind_llm/作用域）
        report = await scanner.scan(text, known, round)
        # report["mentions"] / ["created"] / ["aliases"] / ["error"]

    `scan` 永不抛异常：超时/异常/JSON 不通 → 报告带 error 字段返回（失败不阻断）。
    """

    def __init__(self, llm=None, *, timeout: float = SCAN_TIMEOUT,
                 max_tokens: int = SCAN_MAX_TOKENS,
                 attempts: int = SCAN_ATTEMPTS) -> None:
        self._llm = llm
        self._timeout = float(timeout)
        self._max_tokens = int(max_tokens)
        self._attempts = max(1, int(attempts))

    # ---------------- 内部：一次判定请求 ----------------
    def _attempt_max_tokens(self, attempt: int) -> int:
        """第 attempt 次（0 起）请求的输出预算。

        首次 = 配置的 max_tokens（默认 600）；后续重试按 2 倍递增，封顶
        SCAN_RETRY_MAX_TOKENS（但绝不压到比配置值更低）——只解决多实体/
        多线索 JSON 中途截断，不改变重试次数与重试条件。
        """
        if attempt <= 0:
            return self._max_tokens
        cap = max(self._max_tokens, SCAN_RETRY_MAX_TOKENS)
        return min(self._max_tokens * (2 ** attempt), cap)

    def _llm_handle(self):
        if self._llm is not None:
            return self._llm
        return _llm_now()

    async def judge_full(self, text: str, known: list[dict],
                         player_input: str = "",
                         candidates: dict | None = None,
                         round_no: int = 0
                         ) -> tuple[list[dict], list[dict], str, dict]:
        """经统一内核 world.entity schema 抽取：返回
        (mentions, status_changes, error, meta)。

        只从 KP 输出抽取（source=kp_output，authority=fact_proposal）；
        LLM 调用/authority/quote 校验都在 ``engine.extract_route.extract_events``，
        默认不再直连 ``stream_chat``。``candidates`` 透传给 scan_messages 作为
        【候选名单】；status_changes 仍从同一份 scan JSON 顶层取（程序侧 apply
        校验 quote/kind）。
        重试策略与旧路径一致：仅 JSON/schema 解析不通过时重发（带 nudge），
        超时/异常不重发；错误串映射回旧报告口径。
        """
        t0 = time.monotonic()
        meta = {"latency_ms": 0, "attempts": 0}
        body = str(text or "")[:MAX_TEXT_CHARS]
        base_msgs = scan_messages(body, known, player_input,
                                  candidates=candidates)
        r = int(round_no or 0)
        source = _extract_route.Source.kp_output(
            position="kp_narrative",
            round=r,
            quote=body,
            provenance={
                "module": MODULE_NAME,
                "schema": _extract_route.WORLD_ENTITY_EVENT_TYPE,
                "pipeline": "extract_route",
                "round": r,
            },
        )
        err = ""
        for attempt in range(self._attempts):
            meta["attempts"] = attempt + 1
            attempt_max_tokens = self._attempt_max_tokens(attempt)
            msgs = [dict(m) for m in base_msgs]
            if attempt > 0:
                msgs[-1]["content"] = (
                    str(msgs[-1].get("content") or "") + SCAN_RETRY_NUDGE)
            context = {
                "messages": msgs,
                "kp_text": body,
                "player_input": str(player_input or ""),
                "round": r,
            }
            try:
                result = await _extract_route.extract_events(
                    self._llm_handle(), source,
                    _extract_route.WORLD_ENTITY_EVENT_TYPE,
                    context=context, timeout=self._timeout,
                    temperature=SCAN_TEMPERATURE,
                    max_tokens=attempt_max_tokens)
            except Exception as e:      # noqa: BLE001 - 内核本不抛，兜底不炸本轮
                meta["latency_ms"] = int((time.monotonic() - t0) * 1000)
                return [], [], f"{type(e).__name__}: {e}", meta
            if result.error:
                meta["latency_ms"] = int((time.monotonic() - t0) * 1000)
                return [], [], _extract_error_text(result.error), meta
            if result.ok:
                mentions = [dict(p.payload)
                            for p in (result.proposals or [])
                            if isinstance(p, _extract_route.EventProposal)
                            and isinstance(p.payload, dict)]
                _attach_place_types(mentions, result.raw, body)
                sc = (result.metadata.get("status_changes")
                      if isinstance(result.metadata, dict) else None)
                losses = (result.metadata.get("item_losses")
                          if isinstance(result.metadata, dict) else None)
                rejected_losses = (
                    result.metadata.get("item_losses_rejected")
                    if isinstance(result.metadata, dict) else None)
                meta["latency_ms"] = int((time.monotonic() - t0) * 1000)
                meta["llm_calls"] = int(result.llm_calls or 0)
                meta["quote_ok"] = bool(result.quote_ok)
                meta["item_losses"] = (
                    list(losses) if isinstance(losses, list) else [])
                meta["item_losses_rejected"] = (
                    list(rejected_losses)
                    if isinstance(rejected_losses, list) else [])
                return (mentions,
                        list(sc) if isinstance(sc, list) else [],
                        "", meta)
            err = str(result.parse_error or "schema_error")
        meta["latency_ms"] = int((time.monotonic() - t0) * 1000)
        return [], [], err or "schema_error", meta

    async def judge(self, text: str, known: list[dict], player_input: str = "",
                    candidates: dict | None = None
                    ) -> tuple[list[dict], str, dict]:
        """旧接口：只返回 (mentions, error, meta{latency_ms, attempts})。

        ``player_input`` 透传给 ``scan_messages`` 作为 user_alias/user_quote
        的逐字依据；``candidates`` 透传【候选名单】；缺省保持旧调用可用。
        status_changes 走 ``judge_full``。
        """
        mentions, _status_changes, err, meta = await self.judge_full(
            text, known, player_input, candidates=candidates)
        return mentions, err, meta

    # ---------------- 公开：扫描 + 落账 + 报告 ----------------
    async def scan(self, text: str, known: list[dict], round_no: int = 0,
                   player_input: str = "",
                   candidates: dict | None = None) -> dict:
        """只判定：LLM 标注 → 解析 → 报告（不落账、不写状态）。永不抛异常。"""
        r = int(round_no or 0)
        body = str(text or "")
        report: dict = {"round": r, "text_len": len(body), "mentions": [],
                        "status_changes": [], "item_losses": [],
                        "item_losses_rejected": [],
                        "created": [], "aliases": [], "error": "",
                        "skipped": "", "counts": {"name": 0, "alias": 0,
                                                  "llm_alias": 0, "created": 0,
                                                  "error": 0}}
        if not body.strip():
            report["skipped"] = "empty_text"
            return report
        if len(body) > MAX_TEXT_CHARS:
            report["truncated"] = True
        mentions, status_changes, err, meta = await self.judge_full(
            body, known, player_input, candidates=candidates, round_no=r)
        report["latency_ms"] = meta.get("latency_ms", 0)
        report["attempts"] = meta.get("attempts", 0)
        if err:
            report["error"] = err
            return report
        if len(mentions) > MAX_MENTIONS:
            report["truncated_mentions"] = len(mentions) - MAX_MENTIONS
            mentions = mentions[:MAX_MENTIONS]
        report["mentions"] = mentions
        report["status_changes"] = status_changes
        report["item_losses"] = list(meta.get("item_losses") or [])
        report["item_losses_rejected"] = list(
            meta.get("item_losses_rejected") or [])
        return report

    async def scan_and_apply(self, state, text: str, round_no: int = 0,
                             known: list[dict] | None = None,
                             player_input: str = "",
                             bus=None, gateway=None, scope=None) -> dict:
        """一轮完整回检：读 known → 判定 → 生成事件提案 → 提交阶段落账。

        生产入口（钩子）用本方法；`scan()` 只判定不落账（供测试/离线复核）。
        `player_input` 只供场景显式切换门判断移动意图（原文包含，不推断）。
        `bus` 只用于异步补池任务的失败/完成 trace（钩子传 ctx.bus；直调可空）。
        `gateway` 用于对账后统一重放延迟效果（缺省取钩子放入的请求作用域网关）。
        `scope`（或请求作用域内绑定）给出本轮 ProposalScope 时：本方法只把扫描
        结果登记成 world.entity 事件提案（fact_proposal，kp_output），**零状态
        写入**；apply_mentions 等副作用由 commit_round 提交阶段调 ``apply_write``
        一次。未提供 scope 的直调（测试/离线）走同一提案→commit_round 路径，
        提交后回填报告并重放延迟效果（不保留直写旁路）。
        """
        scope = scope if scope is not None else _ACTIVE_ENTITY_SCOPE.get()
        _kn_fail: dict = {}
        _known = (known if known is not None
                  else known_entities(state, failures=_kn_fail))
        # 统一候选目录（confirmed + pending）：只读一次，供本轮送判【候选名单】
        # 与程序侧 candidate_id 校验共用同一快照。
        try:
            _catalog = _reference_resolution.candidate_catalog(state)
        except Exception:      # noqa: BLE001 - 候选读失败按空，不阻断本轮
            _catalog = {"confirmed": [], "pending": []}
        report = await self.scan(text, _known, round_no,
                                 player_input=player_input,
                                 candidates=_catalog)
        # 别名读失败必须可观测——报告位 + 本轮 trace 一条（0 = 正常；失败时仍用
        # 已读到的别名，不静默丢整批）。
        report["alias_read_failed"] = int(_kn_fail.get("alias_read_failed") or 0)
        if report["alias_read_failed"]:
            try:
                if bus is not None:
                    bus.trace(MODULE_NAME, "alias_read_failed",
                              f"round={int(round_no or 0)} 别名读失败 "
                              f"{report['alias_read_failed']} 行"
                              f"（保留可读别名，名册结构不变）")
            except Exception:      # noqa: BLE001 - trace 面不影响本轮回检
                pass
        r = int(round_no or 0)
        if report.get("error") or report.get("skipped"):
            # 失败/跳过不产实体提案；有 scope 时报告落盘延到提交后回填，
            # 提案期零状态写入（开关法）；无 scope 直调保留原「失败报告落盘」。
            if scope is None:
                try:
                    _save_report(state, report)
                except Exception as e:      # noqa: BLE001
                    report["report_error"] = f"{type(e).__name__}: {e}"
            else:
                try:
                    scope._entity_scan_pending_report = report
                except Exception:      # noqa: BLE001
                    pass
                report["pending_commit"] = True
            return report
        # ---- 成功扫描：生成事件提案（事实提案，kp_output） ----
        local_scope = None
        using_scope = scope is not None
        if not using_scope:
            try:
                local_scope = _tp.ProposalScope(
                    session_id=str(getattr(state, "session_id", "") or ""),
                    round_no=r, state=state, rules=None)
            except Exception as e:      # noqa: BLE001 - 构造失败按扫描失败报告
                report["error"] = f"{type(e).__name__}: {e}"
                try:
                    _save_report(state, report)
                except Exception:      # noqa: BLE001
                    pass
                return report
            scope = local_scope
        try:
            scope._entity_scan_pending_report = report
        except Exception:      # noqa: BLE001
            pass
        if str(getattr(scope, "status", "open") or "") != "open":
            # 本轮作用域已提交/回滚：同轮重入不再产新提案、不再写状态（幂等）。
            report["already_proposed"] = True
            report["proposed"] = True
            return report
        existing = _entity_proposal_exists(scope, r)
        if existing is not None:
            report["already_proposed"] = True
            report["proposed"] = True
            report["proposal_id"] = existing.proposal_id
            return report
        prop = _build_entity_scan_proposal(
            scope, report, known=_known, round_no=r,
            player_input=player_input, narrative_text=text,
            candidates=_catalog)
        scope.add_proposal(prop)
        report["proposal_id"] = prop.proposal_id
        if using_scope:
            # 提交前零写入：只返回扫描报告；game_loop 在实体提交阶段提交并回填。
            report["proposed"] = True
            return report
        # 无 scope 直调：同一提案 → 同一 commit_round 内核提交一次。
        try:
            commit_report = _tp.commit_round(
                local_scope, str(text or ""), state=state)
        except Exception as e:      # noqa: BLE001 - 提交异常不阻断直调调用方
            report["error"] = f"{type(e).__name__}: {e}"
            try:
                _save_report(state, report)
            except Exception:      # noqa: BLE001
                pass
            return report
        applied, info = find_commit_result(commit_report)
        if applied is None:
            report["commit"] = info
            return report
        _gw = gateway if gateway is not None else _ACTIVE_GATEWAY.get()
        replay = None
        if _gw is not None and hasattr(_gw, "replay_deferred"):
            try:
                # 兼容扫描直调；真实轮次由 game_loop 在实体提交后统一重放。
                if hasattr(_gw, "bind_round"):
                    _gw.bind_round(round_no=r)
                replay = await _gw.replay_deferred(round_no=r)
            except Exception as e:      # noqa: BLE001 - 重放面异常不阻断本轮
                replay = {
                    "attempted": 0, "succeeded": 0, "failed": 0,
                    "results": [], "error": f"{type(e).__name__}: {e}"}
        return finalize_commit(
            state, r, applied, replay=replay, bus=bus,
            emit_scan_trace=False, commit_info=info)


# 模块级单例（装配期 bind_llm；钩子复用，避免每轮重建）
_SCANNER = EntityMentionScanner()


def scanner() -> EntityMentionScanner:
    """模块级扫描器单例（llm 取值：作用域 → bind_llm 全局）。"""
    return _SCANNER


# ============================================================
# 意图路由门控（INTENT_ROUTER；缺省 1）
# ============================================================
INTENT_ROUTER_ENV = "INTENT_ROUTER"


def intent_router_enabled() -> bool:
    """缺省 1 → 开；显式 0/其他非 1 值 → 关（关态零 import/零调用/零 trace）。"""
    return os.environ.get(INTENT_ROUTER_ENV, "1").strip() == "1"


def _intent_route_modes(route_result) -> list[str]:
    """取路由结果里的 mode 列表（modes 优先；缺失/空时回退 items[*].mode）。"""
    if not isinstance(route_result, dict):
        return []
    raw_modes = route_result.get("modes")
    modes: list[str] = []
    if isinstance(raw_modes, (list, tuple)):
        modes = [str(m) for m in raw_modes if str(m or "")]
    if modes:
        return modes
    items = route_result.get("items")
    if isinstance(items, (list, tuple)):
        for it in items:
            if isinstance(it, dict) and str(it.get("mode") or ""):
                modes.append(str(it.get("mode")))
    return modes


def _intent_route_is_meta_only(route_result) -> bool:
    """路由结果是否**仅有 meta**（纯函数；空/非 dict/混合 → False）。"""
    modes = _intent_route_modes(route_result)
    return bool(modes) and set(modes) == {"meta"}


# ============================================================
# 接线：pre_persist 阶段钩子（S1 之后、commit 之前；失败不阻断）
# ============================================================
async def entity_scan_hook(ctx):
    """阶段钩子：每轮叙事定稿后扫一次实体指代（开关 ENTITY_SCAN_ENABLED）。

    触发门：开关开 ∧ 非 OOC 轮 ∧ 正文非空。关态一次判断直接返回——零 LLM
    调用、零状态写入、零 trace（开关法：关掉即逐字回到加本钩子之前）。
    钩子内部整体 try/except：任何异常只 trace 一条 warn，不向上抛（第二层
    「失败不阻断」；第一层是 scan() 自带的不抛）。
    """
    if not bool(getattr(config, "ENTITY_SCAN_ENABLED", False)):
        return
    round_no = int(getattr(ctx, "round_no", 0) or 0)
    player_input = str(getattr(ctx, "player_input", "") or "")
    # 意图路由门控：INTENT_ROUTER=1（缺省）且仅 meta → 跳过扫描并 trace skipped；
    # 其他模式照常；显式 0 不 import、不调用路由、零额外 trace（旧路径不变）。
    # 放在 OOC/空正文早退之前：跳过判据只看玩家输入，meta 轮即使正文是
    # OOC 注释（//…）也照样留一条 skipped trace。
    if intent_router_enabled():
        route_result = None
        try:
            from coc.intent_router import route_intent
            route_result = route_intent(player_input)
        except Exception as e:      # noqa: BLE001 - 路由失败照常扫描（有序度）
            try:
                ctx.bus.trace(MODULE_NAME, "intent_router_gate",
                              f"round={round_no} router_failed "
                              f"{type(e).__name__}: {e}（照常扫描）")
            except Exception:       # noqa: BLE001 - trace 不可用也不抛
                pass
        if _intent_route_is_meta_only(route_result):
            try:
                modes = ",".join(_intent_route_modes(route_result))
                ctx.bus.trace(MODULE_NAME, "intent_router_gate",
                              f"round={round_no} skipped modes={modes} "
                              f"reason=only_meta")
            except Exception:       # noqa: BLE001 - trace 不可用也不抛
                pass
            return
    if getattr(ctx, "is_ooc", False):
        return
    text = str(getattr(ctx, "round_text", "") or "")
    if not text.strip() or text.strip().startswith("//"):
        return
    _gw_token = _ACTIVE_GATEWAY.set(getattr(ctx, "gateway", None))
    _scope = getattr(ctx, "entity_scan_scope", None)
    if _scope is None:
        _scope = getattr(ctx, "proposal_scope", None)
    _scope_token = _ACTIVE_ENTITY_SCOPE.set(_scope)
    try:
        rep = await scanner().scan_and_apply(ctx.state, text, round_no,
                                             player_input=player_input,
                                             bus=ctx.bus)
    except Exception as e:      # noqa: BLE001 - 回检旁路绝不阻断本轮
        try:
            ctx.bus.trace(MODULE_NAME, "warn",
                          f"扫描异常（{type(e).__name__}: {e}），本轮跳过")
        except Exception:       # noqa: BLE001 - trace 不可用也不抛
            pass
        return
    finally:
        _ACTIVE_GATEWAY.reset(_gw_token)
        _ACTIVE_ENTITY_SCOPE.reset(_scope_token)
    try:
        ctx.entity_scan_report = rep
    except Exception:      # noqa: BLE001 - 旧 ctx/槽位缺失也不阻断
        pass
    try:
        counts = rep.get("counts") or {}
        if rep.get("error"):
            ctx.bus.trace(MODULE_NAME, "warn",
                          f"回检失败（{rep['error']}）round={round_no}，本轮跳过；"
                          f"已标指代 {len(rep.get('mentions') or [])} 条")
            return
        if rep.get("skipped"):
            return
        if rep.get("proposed"):
            # 已进本轮 ProposalScope（fact_proposal）：提交阶段落账后由
            # game_loop 回填报告并补发 scan 汇总 trace（提交前零写入）。
            return
        _emit_scan_trace(ctx.bus, rep, round_no)
        # 调度 trace 在 `scan_and_apply` 里落（module=npc_pool_generator，
        # event=replenish_schedule）；补池结果由后台任务完成后自己 trace
        # （event=replenish / replenish_error）。本钩子只报扫描。
    except Exception:      # noqa: BLE001 - trace 面失败同样不阻断
        pass



