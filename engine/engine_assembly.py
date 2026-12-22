# -*- coding: utf-8 -*-
"""EngineAssembly：Engine 实例注入口收拢容器。

性质与归属：
  · 中性容器，零实例知识——各字段全可选、全 Any/Callable/dict 形状；COC
    缺省解析不在本类（在 Engine.__init__ 经 default_services）。「换跑团
    系统全换」判据通过：类本体一字不改，换系统只换装配值的来源。
  · 归核心（engine/）：本类无任何 COC 知识；Engine（核心）消费本类，
    其他实例同样可构造本类。若落 coc/ 则其他实例包→COC 包依赖，
    破坏「其他实例只 import 核心即闭环」；且 game_loop import
    coc.engine_assembly 会破「engine/ 非 shim 文件零实例 import」口径。
  · 桥位：本类是两个实例共用的桥，桥必须落在两岸都能合法依赖的中立地
    （核心）；桥落在任一侧河岸，对岸即产生跨实例依赖。
  · 形态：@dataclass 裸构造 EngineAssembly() ≡ assembly=None ≡ 全字段
    None——三者等价，Engine 侧逐字段走 default_services 缺省（行为逐字
    不变；「缺省收窄为核心最小」属装配上移，本类不抢跑）。
  · 协议：duck-type 消费——Engine 不做 isinstance 检查（其他实例包可自建
    同形对象）；字段缺失在 Engine.__init__ 构造期 AttributeError 早爆。

字段族（实例注入口；三态语义 None→COC 缺省 / 假值→裸核心或整体跳过 /
值→覆盖，逐字段语义见 Engine.__init__ 对应注释）：guard_lexicon 与留在
Engine 签名上的 session_migrations/messages_text 共享「三态注入族」语义，
但其缺省构建器在 coc/default_services（同 rules/services/trunk_tools/
character_setup/test_channel 一侧），故入组装器；session_migrations /
messages_text 缺省分别在核心侧与占位债，留 Engine 直参。

dice_offer：骰子交棒机制的 provider——缺省 None（裸核心/其他实例自建
装配不注入＝无交棒），COC 工厂注入 coc.dice_offer 模块。同「值→覆盖」
单态（None 无缺省解析），故不改三态族语义。

providers：可选注册表（engine.provider_registry.ProviderRegistry）——与
上面三个 provider 字段**并存不替代**（旧字段语义/顺序零改动，向后兼容）。
Engine 在开关 config.COC_PROVIDER_REGISTRY=1 时改从 registry 取 dice_offer/
attr_gate/strict_commit（同一实例，identity 由 coc/assembly 保证），=0/缺省
时仍走旧字段（行为逐字不变）。registry 缺省 None（其他实例/探针自建
assembly 不填＝旧字段路径）；本字段存在的意义是「新机制只注册省字段」，
不再改 dataclass。
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Callable, Optional

from engine.provider_registry import ProviderRegistry  # noqa: E402  （注入口注册表；engine 包内，零实例 import）


@dataclass
class EngineAssembly:
    """Engine 实例注入参数收拢容器（13 字段全可选；None → Engine 侧 COC 缺省）。"""

    # 事实清单构建 callable（None→COC 装配工厂装 L1 叙事引擎层 build_fact_sheet；
    # 其他实例可传自建版本——经 assembly 注入，是唯一构造形态）
    fact_sheet_builder: Optional[Callable] = None
    # 规则引擎（None→coc.RulesEngine；duck-type：setup_tools/roll_stats/...）
    rules: Any = None
    # 四服务按键覆盖 dict（reviewer/fact_checker/retcon/screenwriter——
    # 按同名键覆盖缺省构造，未给键走缺省；{} ≡ None）
    services: Optional[dict] = None
    # trunk 工具注册 callable，签名 (gateway, state, rules)（None→COC 缺省
    # 三工具；显式假值 False/() → 整体跳过——非 COC 实例不注册）
    trunk_tools: Any = None
    # 阶段钩子注入 dict（相位 → [callable 或 (callable, order)]；None→COC
    # 三实例守卫缺省；dict→核心守卫照常在位+注入钩子按相位追加）
    stage_hooks: Optional[dict] = None
    # 角色创建策略（None→coc.character_setup；duck-type 四方法协议：
    # build_card / seed_world / inject_presence / inject_gravity；
    # 可选第五方法 seed_items(state, card, character)：
    # 初始物品名字来自 character/建卡输入，落实体后写 ID；无此方法 = 跳过（零影响））
    character_setup: Any = None
    # 测试者命令通道（None→COC 缺省 build_test_channel 双态；显式假值→
    # 无通道语义 None）
    test_channel: Any = None
    # 段级守卫实例词表（None→COC 缺省 26 名；()→裸核心空表 Fail-Safe 退化；
    # 元组→整表覆盖。与 session_migrations/messages_text 同一三态注入族）
    guard_lexicon: Any = None
    # 骰子交棒机制（None→无此机制＝非 COC 实例
    # / 裸核心）。duck-type：provider 对象需具备 register(gateway, state, rules)
    # ＋ pending/drop_pending/resolve/resolved/offer_result/check_request/
    # injected_text/summary_text 等函数（协议全文见 coc/dice_offer.py 头注）。
    # 归核心容器、值来自 COC 装配工厂——engine/ 不 import coc。
    dice_offer: Any = None
    # 属性变动前置检定门禁（None→无门禁=
    # 裸核心/伴侣自建装配/回退）。duck-type：provider 需具备
    # register(state, rules) / pre_execute(...) / record_result(...) /
    # handoff_result(result) / note_resume(state, record)（协议全文见
    # coc/attr_gate.py 头注）；开关 config.COC_ATTR_GATE 在 provider 内读，
    # 关态下 provider 存在但零行为（便于开关法逐项等价验证）。
    attr_gate: Any = None
    # 严格提交模式（None→无此模式＝裸核心/其他实例自建
    # 装配/回退）。duck-type：provider 需具备 enabled() / register(state) /
    # begin(state, round_no) / reconcile(...) / request_check(...) / stash(...) /
    # draft(state) / drop_draft(...) / drop_stale(...) / settle(...) /
    # note_commit(...) / note_record(...)（协议全文见 coc/strict_commit.py 头注）；
    # 开关 config.COC_STRICT_COMMIT 在 provider 内读，关态下零行为（便于开关法
    # 逐项等价验证）。
    strict_commit: Any = None
    # 实例注入口注册表（可选）。None（缺省）=
    # 旧字段路径（与旧字段路径逐字等价）；ProviderRegistry 实例 = 新路径的取值来源
    # （Engine 侧只在开关 config.COC_PROVIDER_REGISTRY=1 时消费）。COC 工厂
    # （coc/assembly.build_default_assembly）在 overrides 生效后按最终字段值登记
    # dice_offer/attr_gate/strict_commit——registry 与上面三个字段是**同一实例**
    # （identity 保证在工厂侧，Engine 不做拷贝/包装）。此处不登记其他字段；
    # 未登记的 name 在开关 1 下取到 None = 无此机制。
    # 归核心容器、值来自 COC 装配工厂——engine/ 不 import coc。
    providers: Optional[ProviderRegistry] = None
    # 会话级外部仓库适配器。None（缺省）=
    # 无外部仓库语义（裸核心/伴侣自建装配）；COC 工厂注入 coc/npc_pool_store 的
    # 适配器。协议（engine 只按 duck-type 调，零 coc import）：
    #   on_load(session_id, state, saves_dir) -> dict
    #   on_new(session_id, state, saves_dir)  -> dict
    # engine 在 `_load_session`（restore 之后）与 `new_game`（会话标识生成之后）
    # 两个生命周期点回调；异常由 engine trace 后跳过（读档/开局不因池文件失败中断）。
    session_store: Any = None
