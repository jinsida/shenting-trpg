# -*- coding: utf-8 -*-
"""COC 侧整机组装（整机工厂）。

定位与归属：
  · 本文件 = 「COC 缺省长什么样 + 怎么把一台整机装出来」的家——Engine（核心）
    不持有任何 COC 缺省知识（缺省链拆除、game_loop 三行 COC import 归零）；
    消费站点（含生产码 main.py 与 test_engine）统一经本工厂「一行换一行」。
  · 分层判据：default_services = 单件构建器之家（保持零 engine
    import 纯净度）；本文件 = 整机组装 + 工厂入口——两级不同层。本文件
    import engine（coc→engine 正向依赖合法；反向 engine→coc 禁止，核心不得
    知实例）。
  · 零环论证：EngineAssembly（dataclass）与 Engine（game_loop）均不
    import 本文件。
  · 零副作用纪律：本文件建件时零消费方；满配装配器 ≡ 旧缺省链行为等价
    （等价机理：Engine 各字段「X or COC 缺省」式——满配=全字段命中注入值，
    跳过缺省分支逐字等价）；拆 Engine 缺省链后本文件成为唯一缺省入口（单源纪律）。

三个入口（按消费者分层）：
  · build_default_assembly(llm, **overrides) —— 只装 assembly（8 字段满配
    EngineAssembly；overrides 值级覆盖：只填给定键，其余键仍 COC 缺省）。
  · build_coc_engine(llm=None, messages_text=None, session_migrations=None,
    assembly=None, **overrides) —— 整机工厂（消费站点统一替换入口；
    assembly 与 overrides 互斥，显式 assembly 尊重调用方——探针/自建
    装配用）。

build_default_assembly 在填旧字段之后额外建 ProviderRegistry
（EngineAssembly.providers），把 dice_offer / attr_gate / strict_commit 以
**同一实例**双填；Engine 在 config.COC_PROVIDER_REGISTRY=1（缺省）时只从
注册表取，0 回退旧字段（两态同对象，行为逐字等价）。其他字段仍走旧字段。
"""
from __future__ import annotations

import config  # noqa: E402  （EVENT_CHAIN_ENABLED 开关——开关开才注册 EventChain 模块）

from coc import default_services as _ds
from coc import dice_offer as _dice_offer  # noqa: E402  （骰子交棒机制——注册 coc__offer_dice + dice_check 状态类型；Engine 只 duck-type 消费）
from coc import attr_gate as _attr_gate  # noqa: E402  （属性变动前置检定门禁：provider 注入 EngineAssembly.attr_gate；Engine 只 duck-type 消费）
from coc import strict_commit as _strict_commit  # noqa: E402  （严格提交：provider 注入 EngineAssembly.strict_commit；Engine 只 duck-type 消费）
from coc import entity_scan as _entity_scan  # noqa: E402  （回检登记：pre_persist 钩子已由 default_services 装配；此处只绑同一 llm 实例——零旁路）
from coc import entity_intake as _entity_intake  # noqa: E402  （候选实体全量归属：pre_persist 1.4 钩子已由 default_services 装配；此处只绑同一 llm 实例——零旁路）
from coc import event_chain as _event_chain  # noqa: E402  （事件链压缩：钩子/装配在 default_services，开关开时在 build_coc_engine 注册模块；此处绑同一 llm 实例——零旁路）
from coc import npc_pool_generator as _npc_pool_generator  # noqa: E402  （NPC 内层生成器：开关开时在 build_coc_engine 注册模块；此处绑同一 llm 实例——零旁路）
from engine.narrative.fact_sheet import build_fact_sheet  # noqa: E402  （L1 叙事引擎层直连）
from coc.rules_engine import RulesEngine  # noqa: E402  （COC 规则引擎）
from engine.engine_assembly import EngineAssembly
from engine.provider_registry import ProviderRegistry  # noqa: E402  （实例注入口注册表——本工厂是「同一实例双填」的唯一责任方）
from engine.game_loop import Engine  # noqa: E402  （coc→engine 正向依赖——合法方向；反向禁止）
from engine.llm_client import LLMClient


def _stage_hooks_dict(triples) -> dict:
    """(phase, hook, order) 三元组列表 → 相位 → [(hook, order)] dict。

    dict 化：走
    Engine 既有 dict 注入通道。最终 _stage_hooks
    列表与旧直附形态逐位相等的断言由等价脚本承载（
    stage_hooks 相序：排序 (order, 注册序) 对注册序敏感——
    四钩子构造序 pre_generate→5.5→5.65→pre_persist 与旧直附序一致，
    round_guards 最终序 [核心5.6(1.0), COC5.5(0.0), COC5.65(2.0)] 逐位
    相同；执行序排序后 5.5→5.6→5.65 原序保真）。
    """
    out: dict = {}
    for _ph, _hk, _od in triples:
        out.setdefault(_ph, []).append((_hk, float(_od)))
    return out


def build_default_assembly(llm, **overrides) -> EngineAssembly:
    """COC 缺省整机装配：11 字段 + providers 注册表一次填满，返回满配 EngineAssembly。

    11 字段值与 Engine 缺省链同源（满配等价）：
      fact_sheet_builder ← engine.narrative.fact_sheet.build_fact_sheet（函数 identity 同源·L1）
      rules              ← coc.rules_engine.RulesEngine()
      services           ← default_services.build_all(llm)——**同一 llm 实例**
                          （零旁路纪律：四服务与 self.llm 走同一实例）
      trunk_tools        ← default_services.build_trunk_tools()（函数 identity 同源）
      stage_hooks        ← default_services.build_stage_hooks() 三元组 → dict 化
      character_setup    ← default_services.build_character_setup()
      test_channel       ← default_services.build_test_channel()（TEST_MOCK_CHECK 双态）
      guard_lexicon      ← default_services.build_guard_lexicon()（= 26 蛇形模块名）
      dice_offer         ← coc.dice_offer 模块本体（骰子交棒；COC 机制归 COC，
                           Engine 侧零 coc import——只按 duck-type 调协议函数）
      attr_gate          ← coc.attr_gate 模块本体（属性变动前置检定门禁；
                           同一 llm 实例经 bind_llm 绑定——分类器请求零旁路；
                           开关 config.COC_ATTR_GATE，缺省 0=零行为）
      strict_commit      ← coc.strict_commit 模块本体（严格提交；开关
                           config.COC_STRICT_COMMIT，缺省 1；同 llm 实例经 bind_llm）
    第 12 项 providers   ← ProviderRegistry：
                           把 dice_offer/attr_gate/strict_commit **同一实例**登记进
                           注册表；开关 config.COC_PROVIDER_REGISTRY=1（缺省）时 Engine 只
                           从注册表取，0 回退到上面的旧字段（两态同对象）。

    overrides：值级覆盖（只填给定键，其余键仍 COC 缺省）——部分注入消费
    形态（自定义 fact_sheet / 自定义词表）的
    直系通道；未知键 TypeError（防字段名拼错静默漏配）。overrides 替换
    provider 时 registry 按覆盖后的最终值重登记（identity 不破）。
    """
    fields = dict(
        fact_sheet_builder=build_fact_sheet,
        rules=RulesEngine(),
        services=_ds.build_all(llm),
        trunk_tools=_ds.build_trunk_tools(),
        stage_hooks=_stage_hooks_dict(_ds.build_stage_hooks()),
        character_setup=_ds.build_character_setup(),
        test_channel=_ds.build_test_channel(),
        guard_lexicon=_ds.build_guard_lexicon(),
        dice_offer=_dice_offer,
        attr_gate=_attr_gate,
        strict_commit=_strict_commit,
        # 每会话池文件仓库的生命周期适配器
        # （engine 在 _load_session/new_game 回调；池正文不进 StateStore 快照）。
        # 无状态单例；engine/ 侧零 coc import（只按 duck-type 调）。
        session_store=_ds.build_npc_pool_session_store(),
    )
    # 属性门禁分类器与主 KP 同一 llm 实例（零旁路纪律；attr_gate 关态下不调用）
    _attr_gate.bind_llm(llm)
    # 严格提交的「按结果修补」与主 KP 同一 llm 实例（零旁路；关态/无冲突不调用）
    _strict_commit.bind_llm(llm)
    # 回检实体指代扫描的判定调用与主 KP 同一 llm 实例（零旁路；开关关态不调用。
    # 钩子本体在 coc/entity_scan，装配在
    # default_services.build_stage_hooks，此处只补 llm 绑定，供直调兜底；
    # 生产轮经 engine.llm_scope 请求作用域取同一实例）
    _entity_scan.bind_llm(llm)
    # 候选实体全量归属的抽取/分类调用与主 KP 同一 llm 实例（零旁路；开关关态
    # 不调用。钩子本体在
    # coc/entity_intake，装配在 default_services.build_stage_hooks（pre_persist
    # order 1.4），此处只补 llm 绑定，供直调兜底；生产轮经
    # engine.llm_scope 请求作用域取同一实例）
    _entity_intake.bind_llm(llm)
    # 事件链提取的判定调用与主 KP 同一 llm 实例（零旁路；开关关态不调用。
    # 钩子本体在 coc/event_chain，装配在
    # default_services.build_stage_hooks（pre_persist order 2.5），此处只补
    # llm 绑定，供直调兜底；生产轮经 engine.llm_scope 请求作用域取同一实例）
    _event_chain.bind_llm(llm)
    # NPC 内层生成器的生成调用与主 KP 同一 llm 实例（零旁路；开关关态不调用。
    # 模块本体在 coc/npc_pool_generator，
    # 装配在 default_services.build_npc_pool_generator，此处只补 llm 绑定，供
    # 直调兜底；生产 new_game 不在 process_round 内，经 bind_llm 全局取值）
    _npc_pool_generator.bind_llm(llm)
    unknown = set(overrides) - set(fields)
    if unknown:
        raise TypeError(f"build_default_assembly: 未知 override 字段: {sorted(unknown)}"
                        f"（可用: {sorted(fields)}）")
    fields.update(overrides)
    _asm = EngineAssembly(**fields)
    # ------------------------------------------------------------
    # 同时填旧字段和 registry
    # ------------------------------------------------------------
    # 顺序要点：在 overrides 生效之后、按 _asm 的**最终字段值**登记——若调用方
    # override 了某个 provider（探针/自建替换实现），registry 跟着换，identity
    # 不破（registry[name] is asm.<name> 恒成立）。Engine 开关
    # config.COC_PROVIDER_REGISTRY=1（缺省）时只从 registry 取，0 回退旧字段；
    # 两条路径拿到的是同一实例，故两态行为等价。
    # 只登记本批三个机制 provider（dice_offer/attr_gate/strict_commit）；
    # 其他 assembly 字段仍走旧字段。
    _providers = ProviderRegistry()
    _providers.register("dice_offer", _asm.dice_offer, order=10)
    _providers.register("attr_gate", _asm.attr_gate, order=20)
    _providers.register("strict_commit", _asm.strict_commit, order=30)
    _asm.providers = _providers
    return _asm


def build_coc_engine(llm=None, messages_text=None,
                     session_migrations=None, assembly=None,
                     saves_dir=None, **overrides):
    """COC 整机工厂（消费站点统一入口——「一行换一行」目标形态）。

    直参名与 Engine 构造签名同名（llm / messages_text / session_migrations /
    assembly），外加 overrides 透传 build_default_assembly（值级覆盖通道：
    build_coc_engine(fact_sheet_builder=自建版) 一行即可部分覆盖）。语义：
      · llm=None → LLMClient() 缺省构造（核心件缺省，非 COC 知识——保留）。给定 llm 时装配器与 Engine 用同一
        实例（services=build_all(engine.llm) 零旁路纪律同源）。
      · session_migrations=None → **默认带 COC 链**（build_session_migrations：
        mode 补缺 + clock 旧档转换——旧档读档兼容的保命行为，工厂默认值，
        严禁静默改 ()；裸核心语义由调用方显式传 () 自取）。
      · assembly=None → build_default_assembly(llm, **overrides) 满配装配
        （工厂缺省形态）；显式 assembly 尊重调用方（探针/自建消费口），
        与 overrides 互斥（两者同传 TypeError——防配置双源歧义）。
      · saves_dir=None → 全局缺省（单实例零回归）；显式传 = 一实例一档池
        （saves 通道物理分离）——直参不走 overrides（sessions 不在装配 8
        字段，直参通道语义更清晰）。
    """
    # 启动期校验 Claim 单源四开关组合。
    # import config 时已做一次；这里再校验一次，覆盖「import 后运行时改 config」
    # 的脚本路径（如测试/探针）。错配 → RuntimeError，拒绝启动，不静默双写。
    config.validate_claim_switch_matrix()
    if assembly is not None and overrides:
        raise TypeError("build_coc_engine: assembly 与 **overrides 不可同传"
                        "（双源歧义——显式 assembly 已含全部装配意图）")
    _llm = llm if llm is not None else LLMClient()
    _sm = session_migrations if session_migrations is not None \
        else _ds.build_session_migrations()
    if assembly is None:
        _asm = build_default_assembly(_llm, **overrides)
    else:
        _asm = assembly
    _eng = Engine(llm=_llm, messages_text=messages_text,
                  session_migrations=_sm, assembly=_asm, saves_dir=saves_dir)
    _apply_recheck_prompt(_eng)
    # KP_READONLY=1 时在**生效提示词**上删写工具
    # 与提取协议（先回检变体、后只读化；关态本函数首行返回，零行为）。
    _apply_kp_readonly_prompt(_eng)
    # 事件链压缩（装配）：开关开才把 EventChain 模块
    # 注册进模块总线（on_player_input 每轮注入窗口外旧事件，priority=3）。
    # 关态（缺省 0）不装配 = 模块数不变、零行为，与关闭态逐项相同；
    # 注册时 on_register 顺带登记 event_chain 状态类型（钩子侧 _ensure_type 幂等兜底）。
    # 只在工厂入口注册（coc/assembly 层），engine/game_loop 零 coc import。
    if bool(getattr(config, "EVENT_CHAIN_ENABLED", False)):
        _eng.register_module(_ds.build_event_chain())
    # EntityBrief 接入（装配）：开关开才把 EntityBriefInject
    # 模块注册进模块总线（on_player_input 每轮读 `entity_brief` 最近一轮的
    # briefs，把 pc/npc 的转成最多 3 张叙事角色卡注入 state 层 priority=3；
    # 只读不写、不调 LLM、不改 brief 生成/提示词/事实清单）。关态（缺省 0）不
    # 装配 = 模块数不变、零读取、零注入，与关闭态逐项相同；只在工厂入口
    # 注册（coc/assembly 层），engine/game_loop 零 coc import。
    if bool(getattr(config, "ENTITY_BRIEF_INJECT", False)):
        _eng.register_module(_ds.build_entity_brief_inject())
    # 回忆契约（装配）：开关开才把 RecallContract 模块
    # 注册进模块总线（on_player_input 每轮问句命中时注入已有记录，state 层
    # priority=1）。关态（缺省 0）不装配 = 模块数不变、零行为，与加本功能之前
    # 逐项相同。只在工厂入口注册（coc/assembly 层），engine/game_loop 零 coc
    # import。
    if bool(getattr(config, "RECALL_CONTRACT_ENABLED", False)):
        _eng.register_module(_ds.build_recall_contract())
    # 回忆历史检索（装配）：开关开才把 NarrativeLog 模块
    # 注册进模块总线（on_round_end 追加本轮正文/实体名；on_register 登记
    # `narrative_log` 扩展类型）。关态（缺省 0）不装配 = 模块数不变、零写入，
    # 与关闭态逐项相同；只在工厂入口注册（engine/game_loop 零 coc import）。
    if bool(getattr(config, "NARRATIVE_LOG_ENABLED", False)):
        _eng.register_module(_ds.build_narrative_log())
    # 位置守卫（装配）：开关开才把 PlacementGuard 模块注册进
    # 模块总线（on_player_input 轮初记玩家坐标、on_round_end 轮末比对；缺省只报
    # 不改，只落自己的只读报告 + trace，不注入 KP 提示、不碰事件链；
    # PLACEMENT_REPAIR_ENABLED=1（缺省 0）时检出后经 entity_model.restore_placement
    # 恢复轮初 scene/parent/coord）。关态（缺省 0）不装配 = 模块数不变、零行为，
    # 与关闭态逐项相同。只在工厂入口注册（coc/assembly 层），
    # engine/game_loop 零 coc import。
    if bool(getattr(config, "PLACEMENT_GUARD_ENABLED", False)):
        _eng.register_module(_ds.build_placement_guard())
    # 地点行同步（装配）：开关开才把 LocationSync 模块
    # 注册进模块总线（pre_persist 2.2 钩子按名取本实例；无自身状态）。关态
    # （缺省 0）不装配 = 模块数不变、零行为，与关闭态逐项相同。只在工厂
    # 入口注册（coc/assembly 层），engine/game_loop 零 coc import。
    if bool(getattr(config, "LOCATION_SYNC_ENABLED", False)):
        _eng.register_module(_ds.build_location_sync())
    # 地点唯一真源（装配）：开关开才把 LocationAuthority
    # 模块注册进模块总线（pre_persist 2.15 钩子按名取本实例；无自身状态）。同时
    # location_sync.enabled() 在 AUTHORITY=1 时返回 False（旧三条来源整体停用）、
    # note_location 从 KP 菜单移除——见 config / game_loop._setup_core_tools。
    # 关态（缺省 0）不装配 = 模块数不变、零行为，与关闭态逐项相同。只在工厂
    # 入口注册（coc/assembly 层），engine/game_loop 零 coc import。
    if bool(getattr(config, "LOCATION_AUTHORITY_ENABLED", False)):
        _eng.register_module(_ds.build_location_authority())
    # Portal 最小实现（装配）：开关开才把 SceneGraph 模块注册进
    # 模块总线（pre_persist 2.16 钩子按名取本实例；on_register 登记 scene_graph
    # 扩展类型）。同时 location_authority.enabled() / location_sync.enabled() 在
    # B=1 时返回 False、note_location 从 KP 菜单移除——见 config /
    # game_loop._setup_core_tools。关态（缺省 0）不装配 = 模块数不变、零行为，
    # 与关闭态逐项相同。只在工厂入口注册（coc/assembly 层），
    # engine/game_loop 零 coc import。
    if bool(getattr(config, "LOCATION_SCENE_GRAPH_ENABLED", False)):
        _eng.register_module(_ds.build_scene_graph())
    # 通用变更声明（装配）：开关开才把 DeclareChange 模块注册
    # 进模块总线（on_register 注册 `gen__declare_change` 工具 + `fact_change` 台账
    # 类型；工具被调用时才校验/写入——无每轮钩子、无后台 LLM 调用）。关态（缺省 0）
    # 不装配 = 工具不存在、类型不注册、零行为，与关闭态逐项相同。只在工厂
    # 入口注册（coc/assembly 层），engine/game_loop 零 coc import。
    if bool(getattr(config, "DECLARE_CHANGE_ENABLED", False)):
        _eng.register_module(_ds.build_declare_change())
    # NPC 内层生成器（装配）：开关开才把
    # NpcPoolGeneratorModule 注册进模块总线（on_new_session 生成一次 5 张内层卡，
    # 存 npc_pool；不注入 KP 提示、不注册工具、不绑定实体）。关态（缺省 0）不
    # 装配 = 新会话零 LLM 调用、零写入、零 trace，与关闭态逐项相同。
    # 只在工厂入口注册（coc/assembly 层），engine/game_loop 零 coc import。
    if bool(getattr(config, "NPC_POOL_GENERATOR_ENABLED", False)):
        _eng.register_module(_ds.build_npc_pool_generator())
    # 回检 AI（装配）：两个开关都开才把 MemoryRecheck
    # 注册为 pre_persist 阶段钩子（order=1.5：敏感词 1.0 之后、实体扫描 2.0 /
    # 事件链 2.5 之前——重写后的正文才进实体/事件提取）。只在回忆契约命中轮
    # 动作（钩子内 build_injection_text 判定），严格提交关时钩子自身跳过，
    # 保证「上屏前」。关态（缺省 0）不注册 = 零 LLM 调用、零 trace，与加本功能
    # 之前逐项相同。阶段钩子不是总线模块（不注册模块/不新增状态类型），
    # engine/game_loop 只把 pre_persist 的 messages/llm_calls 放进 HookContext，
    # 引擎侧零 coc import。
    # 回检按草稿取实体：RECHECK_DRAFT_ENTITIES_ENABLED=1
    # 时钩子改走「草稿实体 → 程序取事实 → 再判」路径，**不再要求**回忆契约开
    # （该路径不读记忆块）；关态仍要求回忆契约开，走旧路径逐项不变。
    if (bool(getattr(config, "MEMORY_RECHECK_ENABLED", False))
            and (bool(getattr(config, "RECALL_CONTRACT_ENABLED", False))
                 or bool(getattr(config,
                                 "RECHECK_DRAFT_ENTITIES_ENABLED", False)))):
        _mr = _ds.build_memory_recheck(strict_commit=_asm.strict_commit)
        _eng.add_stage_hook("pre_persist", _mr.hook, 1.5)
    # 变更声明接回检（装配）：开关开才注册变更声明 checker
    # 钩子（pre_persist order=1.45——回检 AI
    # 1.5 之前，先取变更提案；记忆回检 1.5 读 `ctx.change_proposals` 放行已确认
    # 变更。实体扫描 2.0 / 事实写回 2.2 之前——本轮写入的变更条目在写回去重窗口里）。
    # 钩子内读 draft/active 条目/故事时间 → checker 出 changes → 逐条
    # fact_change.apply_change；失败只 trace 不阻断；关态（缺省 0）不注册 =
    # 零 LLM 调用、零写入、零 trace，与关闭态逐项相同（开关法）。
    # 阶段钩子不是总线模块（不改模块数、不新增状态类型），engine/game_loop 零
    # coc import。
    if bool(getattr(config, "CHANGE_RECHECK_ENABLED", False)):
        _eng.add_stage_hook("pre_persist", _ds.build_change_recheck(), 1.45)
    return _eng


def _apply_recheck_prompt(eng) -> None:
    """回检协议——提示词换血。

    COC_DICE_RECHECK=1 时把 `kp_general.txt` 的缓存指向
    `prompts/kp_general_recheck.txt`（交棒＝正文里一句自然话，不写标记、不必停笔），
    走 ContextAssembler.set_prompt 既有通道：kp_general.txt 文件本体零改动，
    关掉开关即自动回落到文件本体（标记协议提示词）。
    读取失败/文件缺失 → 保持文件本体并 print 留痕（不阻断装配，与 kp_pool 同纪律）。
    """
    if not _dice_offer.recheck_enabled():
        return
    import os
    from config import PROMPTS_DIR
    path = os.path.join(PROMPTS_DIR, "kp_general_recheck.txt")
    try:
        with open(path, "r", encoding="utf-8") as f:
            text = f.read().strip()
        if not text:
            raise OSError("empty")
        eng.assembler.set_prompt("kp_general.txt", text)
        print(f"[dice_recheck] 提示词已切换：kp_general_recheck.txt（{len(text)} 字）", flush=True)
    except OSError as e:
        print(f"[dice_recheck] 留痕：回检提示词读取失败（{type(e).__name__}: {e}），"
              f"保持 kp_general.txt 本体", flush=True)


# ============================================================
# KP 提示删写工具与提取协议
# ------------------------------------------------------------
# 只改**运行时生效文本**（经 ContextAssembler.set_prompt 既有通道），
# `prompts/kp_general.txt` 文件本体一字不动——关态零行为（开关法）。
# 采用「按行前缀/整行锚」替换而非整段切分：回检提示词变体
# （kp_general_recheck.txt，交棒段不同）与本体共用同一段工具清单与
# 一致性纪律，按行改对两份都生效；锚不命中只记 missing，不大改文本
# （有序度：提示词文件改版时不崩，缺失项由打印留痕暴露）。
# 依据（宪法）：提示词泥沼——功能不靠堆提示词，删的是「系统会做什么」
# 的流程话术，KP 的职责/能力/输出规范仍保留（盲 AI 原则：能力可告知）。
# ============================================================

# 逐行删除的写工具行前缀（三件；gen__register_entity 第四批已从 KP 菜单退役，
# 其提示已改为后台登记语义，不再需要按行删除）
_KP_RO_DROP_PREFIXES = (
    "register_content(",
    "gen__acquire_item(",
    "note_temp(",
    # 【每轮流程】第 5 条（回扫补登记）
    "5. 每轮输出完叙事：如果有新出现的具名实体",
    # 【一致性纪律】漏登记补调工具
    "- 漏登记时补调工具",
)

# 整行替换：旧行前缀 → 新行（只换匹配到的那一行；不匹配记 missing）
_KP_RO_LINE_REPLACE = (
    ("工具按先验分三级",
     "工具按需调用，下文省略 gen__／trunk__ 前缀。"),
    ("- 不得虚构没有来由的已命名实体",
     "- 不得虚构没有来由的已命名实体；需要新实体时，在叙事里自然写出即可（后台会自动登记）。"),
    ("query_content()：",
     "query_content()：查回此前的地址/留言/密码；"),
    ("register_clue(name)：",
     "register_clue(name)：发现/确立线索即记下，前置成网；"),
    ("事实清单＝登记总账",
     "上下文列出的事实（地点/身边/随身）就是当前真实状态：没写到的，用时即无中生有。"),
    ("- 叙事中发现前文有矛盾",
     "- 叙事中发现前文有矛盾（物品对不上、事实不一致）：照常继续叙事；程序会处理修正。"),
)

# 行内子串删除（强先验行的「剧情获得走 acquire_item」尾巴）
_KP_RO_DROP_SUBSTR = "；剧情获得走 gen__acquire_item（勿混用）"

# 只读能力一行（盲 AI：AI 需要知道「能调哪些工具」；插在【工具调用】中先验行后）
_KP_RO_QUERY_LINE = (
    "- 追问旧事/查旧记录：query_his(question, entity?)——只读，返回已有的"
    "记录与旧事原文；上下文里没写到的细节不要编。"
)
_KP_RO_ANCHOR_MID_PRIOR = "- 中先验："


def kp_readonly_prompt(text: str) -> tuple[str, dict]:
    """KP 提示 → 只读化文本（纯函数，供装配与单测直调）。

    做四件事：① 删四件写工具行；② 删/改「登记类」指引与【一致性纪律】的
    补登记话术；③ 删【每轮流程】第 5 条（回扫补登记）；④ 在【工具调用】
    中先验行后插一行 `query_his` 只读能力说明。
    返回 `(新文本, {"removed": n, "replaced": n, "missing": [旧锚…]})`；
    幂等（同一文本二次调用不再产生改动——第二次 removed/replaced 均为 0）。
    """
    stats = {"removed": 0, "replaced": 0, "missing": []}
    lines = str(text or "").splitlines()
    out: list[str] = []
    _replaced_prefixes: set[str] = set()
    _dropped_prefixes: set[str] = set()
    # 幂等：query_his 能力行已在文本里 → 不再插（二次调用不产生重复行）
    _query_inserted = _KP_RO_QUERY_LINE in (text or "")
    for line in lines:
        _stripped = line.strip()
        if any(_stripped.startswith(p) for p in _KP_RO_DROP_PREFIXES):
            for p in _KP_RO_DROP_PREFIXES:
                if _stripped.startswith(p):
                    _dropped_prefixes.add(p)
            stats["removed"] += 1
            continue
        _new = None
        for old, new in _KP_RO_LINE_REPLACE:
            if _stripped == new:
                # 已经是改写后的样子（幂等：二次调用不再计数/不再改写）
                _replaced_prefixes.add(old)
                break
            if _stripped.startswith(old):
                _new = new
                _replaced_prefixes.add(old)
                break
        if _new is not None and _new != line:
            line = _new
            stats["replaced"] += 1
        if _KP_RO_DROP_SUBSTR in line:
            line = line.replace(_KP_RO_DROP_SUBSTR, "")
            stats["replaced"] += 1
        out.append(line)
        if not _query_inserted and _KP_RO_ANCHOR_MID_PRIOR in line:
            out.append(_KP_RO_QUERY_LINE)
            _query_inserted = True
    stats["missing"] = sorted(
        [p for p in _KP_RO_DROP_PREFIXES if p not in _dropped_prefixes]
        + [o for o, _ in _KP_RO_LINE_REPLACE if o not in _replaced_prefixes])
    if not _query_inserted:
        stats["missing"].append(_KP_RO_ANCHOR_MID_PRIOR)
    return "\n".join(out), stats


def _apply_kp_readonly_prompt(eng) -> None:
    """KP_READONLY=1 时改写 kp_general.txt 的生效文本（文件本体不动）。

    必须在 `_apply_recheck_prompt` **之后** 调用：先让回检变体进缓存，再在
    生效文本上做只读化改写——两开关同开时读到的是「回检交棒 + 只读工具面」。
    读取失败 → 保持原文本并 print 留痕（不阻断装配）。
    """
    if not bool(getattr(config, "KP_READONLY", False)):
        return
    try:
        base = eng.assembler.load_prompt("kp_general.txt")
    except OSError as e:
        print(f"[kp_readonly] 留痕：KP 提示读取失败（{type(e).__name__}: {e}），"
              f"保持原文本", flush=True)
        return
    text, stats = kp_readonly_prompt(base)
    eng.assembler.set_prompt("kp_general.txt", text)
    _miss = "、".join(stats["missing"]) if stats["missing"] else "无"
    print(f"[kp_readonly] KP 提示已只读化：删 {stats['removed']} 行 / "
          f"换 {stats['replaced']} 行 / query_his 指引 "
          f"{'已插' if _KP_RO_QUERY_LINE in text else '未插'} / 未命中锚 {_miss}"
          f"（{len(base)} → {len(text)} 字）", flush=True)
