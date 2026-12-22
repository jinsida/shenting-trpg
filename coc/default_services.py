# -*- coding: utf-8 -*-
"""COC 缺省服务装配。

Engine.__init__ 不直接构造 COC 四服务，缺省构造集中在本模块
（game_loop 只 import 本模块，不 import 四服务类）。
零旁路纪律：四服务仍走同一 llm 实例。
"""

from coc.fact_checker import FactChecker, RetconWeaver  # noqa: E402  （COC 包内单源；核心侧不反向依赖实例包）
from coc.reviewer import Reviewer  # noqa: E402  （COC 包内单源）
from coc.screenwriter import Screenwriter  # noqa: E402  （COC 包内单源）
from coc.trunk_tools import register_trunk_tools
from coc.character_setup import CharacterSetup
from coc.time_flow import migrate_clock_date_desc, migrate_meta_mode  # noqa: E402  （旧档迁移链；time_flow 仅依赖 base_module/clock_text/config，零回引，顶层 import 安全）


def build_reviewer(llm):
    """缺省审卡器（走同一 llm 实例，零旁路）。"""
    return Reviewer(llm)


def build_fact_checker(llm):
    """缺省事实核查器（同实例零旁路）。"""
    return FactChecker(llm)


def build_retcon(llm):
    """缺省圆谎编织器（同实例零旁路）。"""
    return RetconWeaver(llm)


def build_screenwriter(llm):
    """缺省编剧 AI（同实例零旁路）。

    仅持有不调用——dry-run 阶段不接 new_game/process_round 流程；缺省构造
    语义不变（隔离态：剧本产出走手动触发）。
    """
    return Screenwriter(llm)


def build_trunk_tools():
    """COC trunk 三工具（HP 变动/物品栏/PC 背景查询）缺省注册 callable。

    实现在 coc/trunk_tools.py；签名 (gateway, state, rules)，
    由 Engine.__init__ 在注册时按实例注入值调用。
    """
    return register_trunk_tools


def build_character_setup():
    """COC 角色创建策略——CharacterSetup 实例。

    new_game 角色卡公式/引力种子 + 每轮在场·性格·引力注入的 COC 专属逻辑，
    位于 coc/character_setup.py；核心按 duck-type 四方法消费（build_card /
    seed_world / inject_presence / inject_gravity），经 Engine 第 9 构造参数
    character_setup 注入。
    依赖无环（character_setup 仅引 config + fact_sheet + gravity_reader，
    均不回引本模块/game_loop），顶层 import 安全（与 build_stage_hooks 的
    惰性链不同源——彼处 coc.guards 回引 game_loop 常量才需惰性）。
    """
    return CharacterSetup()


def build_test_channel():
    """//mock: 测试者命令通道——MockChannel 实例或 None。

    TEST_MOCK_CHECK 开关联动读取点（开关定义留 config.py 全局配置表不动）：
    开 → MockChannel()（核心轮始/工具执行两薄挂点生效）；关 → None（挂点
    天然跳过，//mock: 走普通 OOC，语义不变）。构造期一次读取——运行时改
    config.TEST_MOCK_CHECK 不影响已构造 Engine（测试侧按「换通道」驱动）。
    惰性 import：本模块在 game_loop 装载早期被顶层导入，coc.mock_channel
    互引需待调用时；import config 同款。
    """
    import config
    from coc.mock_channel import MockChannel
    return MockChannel() if config.TEST_MOCK_CHECK else None


def build_event_chain():
    """事件链注入模块——EventChain 实例。

    只在开关 config.EVENT_CHAIN_ENABLED=1 时由 coc/assembly.build_coc_engine
    注册进模块总线（关态不装配 = 零行为，见 config 开关注释）。模块本体
    on_player_input 每轮注入历史窗口外旧事件卡（≤5 条，priority=3）。
    惰性 import：与 build_stage_hooks 同源纪律（本模块在 game_loop 装载早期
    被顶层导入，事件链模块经 base_module 链回引，待调用时再取）。
    """
    from coc.event_chain import EventChain
    return EventChain()


def build_entity_brief_inject():
    """EntityBrief 叙事角色卡注入模块——EntityBriefInject 实例。

    只在开关 config.ENTITY_BRIEF_INJECT=1 时由 coc/assembly.build_coc_engine
    注册进模块总线（关态不装配 = 模块数不变、零行为，见 config 开关注释）。
    模块本体 on_player_input 每轮读 `state.typed_data.entity_brief` 最近一轮的
    briefs，把 pc/npc 的转成最多 3 张叙事角色卡注入 state 层（priority=3）；
    **只读不写**（writes 为空集），不改 brief 生成/提示词/事实清单/事件链/条目/
    坐标/正文，与 fact_sheet 并存不替代。
    惰性 import：与 build_event_chain 同源纪律。
    """
    from coc.entity_brief_inject import EntityBriefInject
    return EntityBriefInject()


def build_recall_contract():
    """回忆契约模块——RecallContract 实例。

    只在开关 config.RECALL_CONTRACT_ENABLED=1 时由 coc/assembly.build_coc_engine
    注册进模块总线（关态不装配 = 零行为，见 config 开关注释）。模块本体
    on_player_input 每轮问句命中时只读取既有 entity_entry / event_chain 记录，
    注入 state 层 priority=1（≤5 事实行；无记录 → 固定「没记录」一行）。
    惰性 import：与 build_event_chain 同源纪律。
    """
    from coc.recall_contract import RecallContract
    return RecallContract()


def build_narrative_log():
    """叙事日志模块——NarrativeLog 实例。

    只在开关 config.NARRATIVE_LOG_ENABLED=1 时由 coc/assembly.build_coc_engine
    注册进模块总线（关态不装配 = 零写入、零 trace、模块数不变，见 config 开关注释）。
    模块本体 on_round_end 把助手正文（截断 800 字）与正文里的已登记实体名追加进
    state.typed_data.narrative_log（append-only），供回忆契约做旧事原文检索；
    只写不注入、不写条目、不调 LLM。
    惰性 import：与 build_recall_contract 同源纪律。
    """
    from coc.narrative_log import NarrativeLog
    return NarrativeLog()


def build_memory_recheck(strict_commit=None):
    """回检 AI 模块——MemoryRecheck 实例。

    只在 config.MEMORY_RECHECK_ENABLED=1 且（config.RECALL_CONTRACT_ENABLED=1
    或 config.RECHECK_DRAFT_ENTITIES_ENABLED=1）时由
    coc/assembly.build_coc_engine 注册为 pre_persist 阶段钩子（order=1.5）；
    新开关开时钩子改走「草稿实体 → 程序取全部 active 条目/相关事件 → 再判」
    路径（不依赖记忆召回），关态走旧路径。严格提交关闭时钩子自身跳过
    （保证「上屏前」语义）。阶段钩子不是总线模块，不注册模块/不新增状态类型、
    不写状态（只改本轮最终正文）。
    惰性 import：与 build_recall_contract 同源纪律。
    """
    from coc.memory_recheck import MemoryRecheck
    return MemoryRecheck(strict_commit=strict_commit)


def build_placement_guard():
    """场景瞬移守卫模块——PlacementGuard 实例。

    只在开关 config.PLACEMENT_GUARD_ENABLED=1 时由 coc/assembly.build_coc_engine
    注册进模块总线（关态不装配 = 模块数不变、零行为，见 config 开关注释）。
    模块本体 on_player_input 记玩家坐标、on_round_end 兜底比对；主判点在
    pre_persist 阶段钩子（见 build_stage_hooks，order 2.1，实体扫描 2.0 之后——
    自然轮 entity_scan 落的坐标不再漏判），钩子按名
    取**同一模块实例**（轮初基线/已判快照都在实例上），模块未注册 → 钩子零动作。
    缺省只报不改（finding 落 placement_guard 只读报告 + trace，不注入 KP 提示、
    不碰事件链）；config.PLACEMENT_REPAIR_ENABLED=1（缺省 0）时检出后经
    entity_model.restore_placement 恢复上一判定点 scene/parent/coord（不改叙事）。
    惰性 import：与 build_event_chain 同源纪律。
    """
    from coc.placement_guard import PlacementGuard
    return PlacementGuard()


def build_location_sync():
    """地点行程序同步模块——LocationSync 实例。

    只在开关 config.LOCATION_SYNC_ENABLED=1 时由 coc/assembly.build_coc_engine
    注册进模块总线（关态不装配 = 模块数不变、零行为，见 config 开关注释）。
    模块本体无自身状态；实际执行点是 pre_persist 阶段钩子（见 build_stage_hooks，
    order 2.2，实体扫描 2.0 / 位移守卫 2.1 之后）：读本轮最后一条非 echo
    move_event → to.scene 实体名 → clock.now.place 不含该名才写（已含 = KP 更
    精确地点，不覆盖）。不写叙事、不调 LLM、不碰事件链/实体/坐标。
    惰性 import：与 build_event_chain 同源纪律。
    """
    from coc.location_sync import LocationSync
    return LocationSync()


def build_location_authority():
    """地点到达录入模块——LocationAuthority 实例。

    只在开关 config.LOCATION_AUTHORITY_ENABLED=1 时由
    coc/assembly.build_coc_engine 注册进模块总线（关态不装配 = 模块数不变、零行为，
    见 config 开关注释）。模块本体无自身状态；执行点是 pre_persist 阶段钩子
    （见 build_stage_hooks，order 2.15，实体扫描 2.0 / EntityClaim 2.1 之后、
    地点行同步·事实写回 2.2 之前）：读当前轮
    `state.typed_data.entity_claim.last` 里 PC 的 location claim（到达证据 =
    movement_type=arrive/enter/return 或 quote 含到达动词；且 quote 无否定/未完成；
    exit/depart/transit 与纯提及不认）→ 写 clock.now.place，并把 scene.active
    派生同步为该 place（经 entity_scan.
    set_scene_active 单写面；entity_scan 开态不再因 place 提及写 scene.active）；
    目的地未登记且名字是地点性名词 → 建 type=place（source=authority、带
    origin.quote；每轮最多 1 个，失败不写）；无合格到达 claim 不写、不调 LLM、
    不改叙事/事件链/实体坐标。AUTHORITY=1 时旧来源（location_sync /
    note_location）由各自开关面停用。
    惰性 import：与 build_event_chain 同源纪律。
    """
    from coc.location_authority import LocationAuthority
    return LocationAuthority()


def build_scene_graph():
    """场景图 B 模块——SceneGraph 实例。

    只在开关 config.LOCATION_SCENE_GRAPH_ENABLED=1 时由
    coc/assembly.build_coc_engine 注册进模块总线（关态不装配 = 模块数不变、
    零行为，见 config 开关注释）。模块本体无每轮状态；执行点是 pre_persist
    阶段钩子（见 build_stage_hooks，order 2.16，LocationAuthority 2.15 之后、
    地点行同步/事实写回 2.2 之前）：读本轮 player_input（请求）与 round_text
    （KP 终稿）→ 路径否决闸门 → KP 到达证据闸门 → 单边 Portal 或 fallback
    Transfer → 写 clock.now.place。B=1 时 A / location_sync / note_location
    由各自开关面停用（地点行单写面）。惰性 import：与 build_event_chain 同源纪律。
    """
    from coc.scene_graph import SceneGraph
    return SceneGraph()


def build_declare_change():
    """通用变更声明模块——DeclareChange 实例。

    只在开关 config.DECLARE_CHANGE_ENABLED=1 时由 coc/assembly.build_coc_engine
    注册进模块总线（关态不装配 = 工具不存在、fact_change 类型不注册、零行为，
    见 config 开关注释）。模块 on_register 注册 `fact_change` 台账类型与
    `gen__declare_change` 工具；工具被调用时才校验/写入（无每轮钩子、无后台
    LLM 调用）。校验/写入口径见 coc/fact_change.py 头注。
    惰性 import：与 build_event_chain 同源纪律。
    """
    from coc.fact_change import DeclareChange
    return DeclareChange()


def build_change_recheck():
    """变更声明接回检——阶段钩子函数。

    只在 config.CHANGE_RECHECK_ENABLED=1 时由 coc/assembly.build_coc_engine
    注册为 pre_persist 阶段钩子（order=1.45：回检 AI 1.5 之前，先产变更提案；
    实体扫描 2.0 之前）。钩子内读本轮 draft / 当前 active 条目 /
    当前故事时间，调一次独立 checker AI 出 `changes`，逐条走
    `coc.fact_change.apply_change` 校验执行；
    失败只 trace、不阻断。关态不装配 = 零 LLM 调用、零写入、零 trace
    （开关法）。阶段钩子不是总线模块，不注册模块、不新增状态类型。
    惰性 import：与 build_recall_contract 同源纪律。
    """
    from coc.change_recheck import change_recheck_hook
    return change_recheck_hook


def build_npc_pool_generator():
    """NPC 内层生成器模块——模块实例。

    只在开关 config.NPC_POOL_GENERATOR_ENABLED=1 时由
    coc/assembly.build_coc_engine 注册进模块总线（关态不装配 = 新会话钩子
    不存在、零 LLM 调用、零写入、零 trace，见 config 开关注释）。模块本体
    on_new_session 只读世界基调 → 生成 5 张内层卡（3/1/1）→ 客观校验 →
    经 coc/npc_pool.save_card 存**每会话独立池文件**；失败只 trace，不阻塞开局。
    惰性 import：与 build_event_chain 同源纪律。
    """
    from coc.npc_pool_generator import NpcPoolGeneratorModule
    return NpcPoolGeneratorModule()


def build_npc_pool_session_store():
    """NPC 池外部仓库的会话生命周期适配器。

    返回 `coc.npc_pool_store.session_store()`（模块级无状态单例）。EngineAssembly
    在 build_default_assembly 里注入；engine/game_loop 在 `_load_session` /
    `new_game` 两个生命周期点回调 `on_load` / `on_new`——池正文存在
    `<saves_dir>/npc_pool/<session_id>/npc_pool.json`，不进 StateStore 快照。
    关态（生成器开关关、从不绑卡）→ 适配器只绑定不读文件（无文件 = 空池），
    零目录、零写入；删掉该字段/方法即回到池不在外部仓库的旧形态。
    惰性 import：与 build_event_chain 同源纪律。
    """
    from coc.npc_pool_store import session_store
    return session_store()


def build_stage_hooks() -> list:
    """COC 阶段钩子的缺省装配——返回 [(phase, hook, order), ...]。

    3.95 输入覆盖（pre_generate, 0）/ 5.5 检定纪律守卫（round_guards, 0.0）/
    轮末敏感词检测（pre_persist, 1.0——开关/词表/清洗/缓冲语义一行不改，四方法
    缓冲随 COC 自持）/ Entity/Coref 单阶段只读报告（pre_persist, 1.3；开关
    ENTITY_COREF_ENABLED 缺省 0 = 零行为，只写自己的报告）/ 候选实体全量归属
    （pre_persist, 1.4；开关 ENTITY_INTAKE_ENABLED 缺省 0 = 零行为）/ 回检实体
    指代扫描（pre_persist, 2.0；开关 ENTITY_SCAN_ENABLED 缺省 1；显式 0 = 零行为）/
    EntityClaim 只读报告（pre_persist, 2.1；排在实体扫描 2.0 之后——本轮新登记
    place/item 先落实体表，claim 才解析得到；开关 ENTITY_CLAIM_ENABLED 缺省 0 =
    零 LLM/零写入/零 trace，只读 KP 终稿，只写自己的报告）/ 位移守卫判定
    （pre_persist, 2.1，与 EntityClaim 同序、按注册序排其后；开关
    PLACEMENT_GUARD_ENABLED 缺省 0 且模块未注册 = 钩子零动作）/ 地点唯一真源
    （pre_persist, 2.15，排在 EntityClaim 2.1 之后——只读同轮 claim 报告；开关
    LOCATION_AUTHORITY_ENABLED 缺省 0 = 零读取/零写入/零 trace）/ 地点行同步
    （pre_persist, 2.2；开关 LOCATION_SYNC_ENABLED 缺省 0 且模块未注册 = 钩子零
    动作；与事实写回 2.2 同序、按注册序排其前）/ 事实写回（pre_persist, 2.2；
    开关 FACT_WRITEBACK_ENABLED 缺省 0 = 零行为）/ 无据条目检查
    （pre_persist, 2.25；模块未注册 = 钩子零动作）/ 事实关系判定
    （pre_persist, 2.3；开关 FACT_COMPARE_ENABLED 缺省 0 = 零行为，前置
    FACT_COMMIT_ENABLED=1 + FACT_WRITEBACK_ENABLED=1；只判、只产
    ctx.relation_proposals，不写）/ relation 应用（pre_persist, 2.35；
    `fact_commit.apply_relations` 是唯一折进面——same 新折进旧、update 旧折进新、
    conflict 记候选、unrelated 不动；开关 FACT_COMMIT_ENABLED=1 ∧
    FACT_COMPARE_ENABLED=1）/ 回检事件链提取（pre_persist, 2.5；开关
    EVENT_CHAIN_ENABLED 缺省 0 = 零行为）/ 实体叙事概述只读报告
    （pre_persist, 2.6；开关 ENTITY_BRIEF_ENABLED 缺省 0 = 零读取/零写入/
    零 trace；只读实体/条目/坐标/事件卡，只写自有 cache/report，不接注入）/
    裁决回流（pre_persist, 2.65；开关 ADJUDICATION_ENABLED 缺省 0 = 零读取/
    零 LLM/零写入/零 trace；收集本轮冲突 → 每轮≤1 后台 LLM 裁决；结果由
    pre_inject 0.5 下一轮经 apply_result 落既有写面）；
    round_guards 核心 5.6 由核心自注册（order=1.0），排序保 5.5→5.6 原执行序；
    pre_persist 现为「敏感词 1.0 → Entity/Coref 只读报告 1.3 → 候选归属 1.4 →
    实体扫描 2.0 → EntityClaim 只读报告 2.1 → 位移守卫 2.1 → Claim 单源提案 2.12 →
    地点唯一真源 2.15 → 场景图 B 2.16 → 地点语义检定报告 2.17 →
    地点行同步 2.2 →
    事实写回 2.2 →
    无据条目 2.25 → 关系判定 2.3 → relation 应用 2.35 → 事件链 2.5 →
    实体概述 2.6 → 裁决回流 2.65」十八环，各环互不
    改写正文；Entity/Coref 只读报告只读实体表/只写自己的报告类型（不注册实体、
    不写条目），EntityClaim 只读报告只读 KP 终稿/实体表/active 条目、只写自己的
    报告类型（不写条目、不建实体），候选归属只读实体表/只写
    自己的报告类型（不注册实体、不写条目），实体登记只写 entity/entity_entry、
    位移守卫只落自己报告（修复开关缺省 0 = 坐标不回写）、地点行同步只写
    clock.now.place（缺省 0 = 不注册，坐标/地点一字不动）、场景图 B 只写自有图/
    clock（缺省 0 = 不注册）、地点语义检定报告只读 B 报告/只写自有
    报告类型（缺省 0 = 零 LLM/零写入，不写地点）、事实写回只追加
    entity_entry 条目 + 写自己的报告类型、无据条目只报（修复开关缺省 0 =
    条目不失效）并复用原提示灯出口、关系判定只产提案 + 写自己的报告类型、
    relation 应用只折进既有 entity_entry 条目（`entity_model.fold_entry_into`）、
    事件链只写 event_chain 扩展类型，均不碰 round_text。
    圆谎润色（round_guards, order=2.0）不在本装配内：hook 函数体与 RetconWeaver
    源码保留（coc/guards.py 已标「已退役」），运行时停用；5.5/5.6 两环 order 与
    相对序不动。
    惰性 import coc.guards：本模块在 game_loop 模块装载早期被顶层导入，
    互引会循环（game_loop 常量彼时未定义完）；调用时 game_loop 已全量加载。
    """
    from coc.guards import (_fact_cover_hook, _check_discipline_hook,
                            _sensitive_persist_hook)
    # 实体指代扫描（order=2.0，排敏感词 1.0 之后——扫描看终稿；位置在
    # round_guards/on_round_end 之后、strict commit 之前）。开关
    # config.ENTITY_SCAN_ENABLED 在钩子内读，缺省 1；显式 0 = 一次判断直接返回（零行为）。
    from coc.entity_scan import entity_scan_hook
    # 候选实体全量归属（order=1.4，排敏感词 1.0 之后、回检 AI 1.5 之前——
    # 回检第一遍可复用本报告 bound_entity_ids）。开关 config.ENTITY_INTAKE_ENABLED
    # 在钩子内读，缺省 0 = 一次判断直接返回（零 LLM、零写入、零 trace；开关法）。
    from coc.entity_intake import entity_intake_hook
    # Entity/Coref 单阶段只读报告（order=1.3，排敏感词 1.0 之后、候选归属 1.4 /
    # 回检 1.5 之前——一次调用同时抽实体与代词指代，只写自己的报告类型）。开关
    # config.ENTITY_COREF_ENABLED 在钩子内读，缺省 0 = 一次判断直接返回
    # （零 LLM、零写入、零 trace；开关法）。
    from coc.entity_coref import entity_coref_hook
    # EntityClaim 只读报告（order=2.1，排实体扫描 2.0 之后——本轮新登记的
    # place/item 先落实体表，claim 才解析得到；只从 KP 终稿抽 claim，只写自己
    # 的报告类型）。
    # 开关 config.ENTITY_CLAIM_ENABLED 在钩子内读，缺省 0 = 一次判断直接返回
    # （零 LLM、零写入、零 trace；开关法）。
    from coc.entity_claim import entity_claim_hook
    # 事件链提取（order=2.5，排实体扫描 2.0 之后；同样在 S1 定稿后、commit 前）。
    # 开关 config.EVENT_CHAIN_ENABLED 在钩子内读，缺省 0 = 一次判断直接返回（零行为）。
    from coc.event_chain import event_chain_hook
    # 实体叙事概述只读报告（order=2.6，事件链 2.5 之后——最近事件卡在本轮
    # 已落库，brief 能读到）。只读实体/条目/坐标/事件卡，只写自有 cache/report，
    # 不接注入。开关 config.ENTITY_BRIEF_ENABLED 在钩子内读，缺省 0 = 一次判断
    # 直接返回（零读取、零写入、零 trace；开关法）。
    from coc.entity_brief import entity_brief_hook
    # 显式事实写回（order=2.2，排实体扫描 2.0 之后——本轮新登记实体也能当
    # 主体；事件链 2.5 之前）。开关 config.FACT_WRITEBACK_ENABLED 在钩子内读，
    # 缺省 0 = 一次判断直接返回（零 LLM、零写入、零 trace；开关法）。
    from coc.fact_writeback import fact_writeback_hook
    # relation 应用（order=2.35，关系判定 2.3 之后、事件链 2.5 之前——**同轮应用**）。
    # 2.3 `fact_compare_hook` 只判、只产 `ctx.relation_proposals`；折进/记候选
    # 只由本钩子（fact_commit.apply_relations）执行 = 事实表仍单写入口。
    # 开关：`FACT_COMMIT_ENABLED=1` ∧ `FACT_COMPARE_ENABLED=1`（钩子内读）。
    from coc.fact_commit import fact_commit_relations_hook
    # 关系判定（order=2.3，紧跟事实写回 2.2 之后——只判本轮写回的新条目；
    # 事件链 2.5 之前、落档之前，判定结果随本轮存档持久化）。开关
    # config.FACT_COMPARE_ENABLED 在钩子内读（缺省 0 = 直接返回；另要求
    # config.FACT_WRITEBACK_ENABLED=1 与 config.FACT_COMMIT_ENABLED=1 作为前置，
    # 见钩子首两行——只判不写）。
    from coc.fact_compare import fact_compare_hook
    # 位移守卫判定（order=2.1，排实体扫描 2.0 之后、事实写回 2.2 之前——
    # 自然轮 entity_scan 落的坐标 + 记的 move_event 在同一段里判，消除窗口
    # 错位）。开关 config.PLACEMENT_GUARD_ENABLED 在钩子内读，且要求模块已注册
    # （关态 build_coc_engine 不注册 = 钩子取不到实例 = 零动作；开关法）。
    from coc.placement_guard import placement_guard_hook
    # 地点行同步（order=2.2，排实体扫描 2.0 / 位移守卫 2.1 之后——自然轮
    # entity_scan 记的 move_event 在同段里可读；与事实写回 2.2 同序、按注册序
    # 排其前）。开关 config.LOCATION_SYNC_ENABLED 在钩子内读，且要求模块已注册
    # （关态 build_coc_engine 不注册 = 钩子取不到实例 = 零动作；开关法）。
    from coc.location_sync import location_sync_hook
    # 地点唯一真源（order=2.15，排 EntityClaim 2.1 之后、地点行同步/事实写回
    # 2.2 之前——同轮 claim 报告已落库，本钩子只读它并按需写 clock.now.place，
    # 再把 scene.active 派生同步为该 place；无合格 claim 不写、不调 LLM）。开关
    # config.LOCATION_AUTHORITY_ENABLED 在钩子内读，缺省 0 = 一次判断直接返回
    # （零读取/零写入/零 trace；开关法）。
    from coc.location_authority import location_authority_hook
    # 场景图 B（order=2.16，排 LocationAuthority 2.15 之后、地点行同步/事实
    # 写回 2.2 之前——同轮实体扫描 2.0 已登记 place；本钩子读
    # player_input/round_text 与本模块图状态，不读 claim、不调 LLM）。开关
    # config.LOCATION_SCENE_GRAPH_ENABLED 在钩子内读，缺省 0 = 一次判断直接
    # 返回（零读取/零写入/零 trace；开关法）。B=1 时 A 的 enabled() 返回 False，
    # 2.15 钩子零动作（本臂优先）。
    from coc.scene_graph import scene_graph_hook
    # 地点语义检定报告（order=2.17，场景图 B 2.16 之后——同轮 scene_graph.last
    # 已落库；只读移动候选，每轮最多 1 次短 JSON LLM，按到达门控算 would_write）。
    # 开关 config.LOCATION_VERIFIER_SHADOW 在钩子内读，缺省 0 = 一次判断直接
    # 返回（零读取/零 LLM/零写入/零 trace；开关法）。
    # LOCATION_VERIFIER_WRITE=1（∧ B=1）时 2.16 只产候选（不写
    # clock/Place/Transfer/Portal/placement），2.17 在同一 would_write 为真时执行
    # 唯一写入（clock/Place≤1/Transfer/单边 Portal/scene.active 派生）；拒写保留
    # 旧 place、只标 suspect。开关缺省 0 = 原行为。
    from coc.location_verifier import location_verifier_hook
    # claim 物化提案（order=2.12，排 EntityClaim 2.1 之后——同轮 claim 报告
    # 已落库；排 fact_writeback 2.2 之前——提案必须先于提交点存在）。本钩子只把
    # objective + new 的 claim 转成 `ctx.claim_assert_proposals`，不写库；
    # 2.2 写回钩子把提案并入 fact_commit.commit 统一写（claim_to_entry 全文件
    # 零 add_entry）。开关 config.CLAIM_TO_ENTRY_ENABLED 在钩子内读，且要求
    # FACT_WRITEBACK_ENABLED=1 / FACT_COMMIT_ENABLED=1 /
    # FACT_WRITEBACK_OBJECTIVE=0；不满足 → 一次判断直接返回（零读取/零写入/
    # 零 trace；开关法）。
    from coc.claim_to_entry import claim_to_entry_hook
    # 裁决回流：pre_inject 0.5 应用上一轮后台裁决结果（经 `apply_result` 走既有
    # 写面；下一轮开轮、事实清单之前 → 下一轮可见）；pre_persist 2.65 收集本轮
    # 冲突 → 每轮最多 1 条 → 后台 LLM 裁决（不 await）。开关
    # config.ADJUDICATION_ENABLED 在两个钩子内读，缺省 0 = 一次判断直接返回
    # （零读取/零 LLM/零写入/零 trace；开关法）。
    from coc.adjudication import (adjudication_apply_hook,
                                  adjudication_hook)
    # 无据条目检查（order=2.25，事实写回 2.2 之后、关系判定 2.3 之前——本轮
    # 写回的 assertion 条目在窗口里，分母不再恒 0）。模块未注册（一致性检测不在
    # 场）→ 钩子零动作；已判轮标记在模块实例上，on_round_end 同轮重入按标记跳过
    # （防双报）。
    from coc.consistency_check import consistency_check_hook
    _hooks = [
        ("pre_generate", _fact_cover_hook, 0),
        ("round_guards", _check_discipline_hook, 0.0),
        # 裁决回流：下一轮开轮、事实清单构建之前，应用上一轮后台裁决 ready
        # 结果（唯一写入面 = apply_result）。关态钩子首行返回。
        ("pre_inject", adjudication_apply_hook, 0.5),
        # 圆谎润色（round_guards, order=2.0）不在此注册：源码保留，见
        # coc/guards.py 该 hook 的退役标记。
        ("pre_persist", _sensitive_persist_hook, 1.0),
        ("pre_persist", entity_coref_hook, 1.3),
        ("pre_persist", entity_intake_hook, 1.4),
        ("pre_persist", entity_scan_hook, 2.0),
        # EntityClaim 在实体扫描 2.0 之后——本轮新登记 place/item 先落表，claim
        # 才解析得到。与位移守卫 2.1 同序、按注册序排其前（claim 只读、不改坐标，
        # 先判后判同义）。
        ("pre_persist", entity_claim_hook, 2.1),
        ("pre_persist", placement_guard_hook, 2.1),
        # claim → assert 提案（只读报告、不写库）；排在 2.1 claim 之后、
        # 2.2 提交点之前。
        ("pre_persist", claim_to_entry_hook, 2.12),
        # LocationAuthority 2.15（EntityClaim 2.1 之后、地点行同步/事实写回
        # 2.2 之前——读同轮 claim）。
        ("pre_persist", location_authority_hook, 2.15),
        # 场景图 B（请求 + KP 叙事 → 单边 Portal / fallback Transfer →
        # clock.now.place）。A=1 或 B=0 时钩子首行返回；B=1 时 A 让位（单写面）。
        # LOCATION_VERIFIER_WRITE=1 时本钩子只产候选（不写 clock/图/实体），
        # 写入由 2.17 verifier 执行。
        ("pre_persist", scene_graph_hook, 2.16),
        # 地点语义检定报告（2.17）。读同轮 scene_graph.last 的移动候选；每轮
        # ≤1 次短 JSON LLM；只报告 would_write（到达门控）。关态首行返回。
        # WRITE=1（∧ B=1）时本钩子是地点唯一写入面（would_write 为真才写
        # clock/Place/Transfer/单边 Portal/scene.active）；scene_graph 2.16 同时
        # 降为候选臂。
        ("pre_persist", location_verifier_hook, 2.17),
        ("pre_persist", location_sync_hook, 2.2),
        ("pre_persist", fact_writeback_hook, 2.2),
        ("pre_persist", consistency_check_hook, 2.25),
        ("pre_persist", fact_compare_hook, 2.3),
        ("pre_persist", fact_commit_relations_hook, 2.35),
        ("pre_persist", event_chain_hook, 2.5),
        ("pre_persist", entity_brief_hook, 2.6),
        # 裁决回流：冲突收集/后台裁决排在本轮所有冲突源之后（2.35 relation
        # 应用、2.5 事件链、2.6 实体概述之后）；只读报告、只派发后台任务，
        # 不写条目。结果由 pre_inject 0.5 下一轮应用。关态
        # （ADJUDICATION_ENABLED=0）钩子首行返回 = 零行为。
        ("pre_persist", adjudication_hook, 2.65),
    ]
    # NPC 池正文在绑定/补池各自路径上立即写每会话独立文件（coc/npc_pool_store），
    # 会话快照只存实体 pool_card_id；落档（SessionManager.save）不 flush 补池，
    # 后台补池任务晚于存档完成也不会丢卡（下一轮 restore 不动池文件）。
    # 开关法：钩子三元组顺序固定，关态零行为；pre_persist 止于 2.65 裁决回流
    # （缺省关）。
    return _hooks



def build_guard_lexicon() -> tuple:
    """段级守卫实例词表缺省装配——H 级蛇形模块名元组。

    = tuple(config.SENSITIVE_HARD_MODULES)（26 名，COC 实例词表）；机制词表
    （结构标记/协议术语/W 级）不在此——它们是 scan_sensitive_words 的核心
    缺省（settings 直读），本函数只拼「实例附加层」。

    挂点 = 构造期（Engine.__init__ 一次读取快照），理由：
      1. 病根消除完整：段级闸门是核心流式流程代码——调用期读 config =
         核心侧每轮读实例配置；构造期注入后核心侧零 config 实例读（唯一读点
         在本函数）。
      2. 注入族同构：与 session_migrations（None→缺省链 / ()→裸核心 /
         链→覆盖）、messages_text（键控覆盖）同一装配语义。
      3. 确定性：构造期快照——轮中 config 热改不影响已装配引擎（与
         build_test_channel 构造期一次读取同款；测试「换实例」驱动先例）。
      4. 调用期的可 patch 性优势（运行时热改词表）在现测试形态里零消费方
         （YAGNI：零消费者的泛化预留=死代码）。
    惰性 import config：与 build_test_channel 同源纪律。
    """
    import config
    return tuple(config.SENSITIVE_HARD_MODULES)


def build_session_migrations() -> tuple:
    """旧档读时迁移链缺省装配（SessionManager DI）。

    (migrate_meta_mode, migrate_clock_date_desc)：mode 补缺 + clock 旧档
    date_desc 转换——实现位于 coc/time_flow.py（逐项幂等，执行序保持
    mode→clock）。
    Engine(session_migrations=None) → 本缺省链；显式传 () → 无迁移
    （裸核心语义）；显式传链 → 整链覆盖。
    """
    return (migrate_meta_mode, migrate_clock_date_desc)


def build_all(llm) -> dict:
    """COC 四服务缺省装配，返回实例 dict（键：reviewer/fact_checker/retcon/screenwriter）。

    value 为「实例」——services dict 的实例覆盖语义一致（消费点
    self.reviewer / self.fact_checker / self.retcon / self.screenwriter
    调用方式不变）。
    """
    return {
        "reviewer": build_reviewer(llm),
        "fact_checker": build_fact_checker(llm),
        "retcon": build_retcon(llm),
        "screenwriter": build_screenwriter(llm),
    }
