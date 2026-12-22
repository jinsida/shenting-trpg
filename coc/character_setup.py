# -*- coding: utf-8 -*-
"""COC 角色创建策略（new_game 的 COC 专属逻辑）。

各方法由 Engine 按 duck-type 调用（state/assembler 经参数传入）：
  · build_card      —— 角色卡公式 + rule 包形状 + creation_ui 钳帽
  · seed_world      —— gravity_source 初始化 + core_goal 落库
  · inject_presence —— 在场/他处/下落不明行 + 性格底色块
                       + play_brief 块
  · inject_gravity  —— 每轮引力读+注
  · seed_items      —— 新局初始物品 → item 实体 + 物品栏 ID

边界（核心侧保留，时机不动）：
  · new_game 的 on_new_session 循环 / session 建立 / display_mode / world_prefs 落库
  · 在场/引力注入的调用时机（注入时序红线）

注入方式：Engine 第 9 构造参数 character_setup，
缺省由 coc/default_services.build_character_setup() 组装 COC 版（本类）；
与 trunk_tools / stage_hooks 同构。核心只按 duck-type 调用（四方法全 sync，
纯计算/纯注入零 I/O；`seed_items` 为可选第五方法——引擎 `getattr` 探测，缺失 = 跳过）。

三项归属判定（全归 COC）：present_groups / gravity_source /
personality_pool——判定依据见设计说明。
"""

from __future__ import annotations

from contextlib import nullcontext

import config  # noqa: E402  （TUNABLE：核心全局调节表，只读引用）
from coc import npc_pool as _npc_pool  # noqa: E402  （play_brief 只读渲染面——不写状态、不生成内容）
from coc import inventory as _inventory  # noqa: E402  （物品栏唯一写入面）
from engine.narrative.fact_sheet import present_groups  # noqa: E402  （B6 在场分组单一事实源，L1 直连）
from coc.gravity_reader import read_gravity  # noqa: E402  （B8 引力方向出口，coc 直连）


class CharacterSetup:
    """COC 角色创建策略（duck-type 四方法；_inject_personality / _inject_play_brief 为内部私有辅助）。"""

    def build_card(self, character: dict) -> dict:
        """角色卡（核心字段 + 规则专属字段 + creation_ui 钳帽）。

        返回 {"core": {...}, "rule": {...}}（pc 实体 data 全量）；
        键名归属 COC 侧。"""
        # 角色卡：核心字段 + 规则专属字段
        attrs = character.get("attributes", {})
        skills = dict(character.get("skills", {}))
        con, siz = attrs.get("CON", 50), attrs.get("SIZ", 50)
        pow_ = attrs.get("POW", 50)
        core = {
            "name": character.get("name", "无名者"),
            "age": character.get("age", 25), "gender": character.get("gender", "?"),
            "bg": character.get("bg", ""),
            "hp": max(1, (con + siz) // 10), "hp_max": max(1, (con + siz) // 10),
            "san": pow_, "san_max": 99, "mp": max(1, pow_ // 5),
            # 物品栏只存 ID：卡片只存 ID；初始物品名字来自
            # 玩家输入（`seed_items(state, card, character)` 落实体后写 ID）。
            "status": "健康", "possessions": [], "money": "普通",
        }
        # 职业选技能列表落卡（缺省 [] 兼容旧调用；skills 数值已由服务入口合并，此处仅留档）
        rule = {"attributes": attrs, "skills": skills,
                "occupation_skills": list(character.get("occupation_skills", []))}
        # possessions 语义=键在即照传（UI 预填两件可删可改，删光=空栏）。
        # 物品栏只存 ID：此处不写名字；名字归一/钳帽移到 seed_items，
        # 落库只有 ID（`_initial_item_names` 与建卡同口径）。
        _cui = config.TUNABLE.get("creation_ui", {})
        # 性格标签落卡（为性格沉底铺路；去空去重钳帽，服务端已洗一道，此处兑底）
        core["traits"] = list(dict.fromkeys(
            str(x).strip()[: int(_cui.get("trait_max_chars", 16))]
            for x in (character.get("traits") or []) if str(x).strip()))[: int(_cui.get("traits_max", 8))]
        return {"core": core, "rule": rule}

    @staticmethod
    def _initial_item_names(character: dict) -> list[str]:
        """建卡输入 → 初始物品名列表（键在=照传；键缺省=旧调用默认两件）。

        物品栏只存 ID：名字只在建卡/实体化这一瞬使用，落库的是 ID。
        归一/钳帽语义（逐项 item_max_chars 截断、整体 possessions_max）。
        """
        character = character or {}
        _cui = config.TUNABLE.get("creation_ui", {})
        if "possessions" in character:
            raw = character.get("possessions") or []
        else:
            raw = ["手电筒", "记事本"]          # 无 possessions 键时的默认两件
        return list(dict.fromkeys(
            str(x).strip()[: int(_cui.get("item_max_chars", 20))]
            for x in raw if str(x).strip()
        ))[: int(_cui.get("possessions_max", 15))]

    def seed_items(self, state, card: dict, character: dict | None = None) -> list[str]:
        """新局初始物品 → item 实体 + 物品栏 ID。

        每件物品一个 `type="item"` 实体：core.name = 物品名、core.brief = "初始携带"；
        同名实体已存在 → 复用（不重复创建）；空名跳过。返回本次新建的实体 id 列表。
        物品栏写入只经 `coc.inventory.ensure_owned`（实体 + ID 一次完成），
        卡片 `core.possessions` 不再出现名字字符串。
        时机（留核心）：PC 实体创建、地基 pc_id 写入之后（game_loop.new_game 调用）。
        归属：ensure_owned 成功后转 holder（PC 随身），与 acquire_item/trunk 同口径，
        复用已登记归属写者 `trunk_tools._claim_item_owner`（内部只经
        `entity_model.set_placement`，唯一写者；场景坐标按唯一所属清空）。
        事务：已在调用方事务内（new_game）→ 复用外层；独立调用 → 本方法开事务，
        任一件入栏/转归属失败整笔回滚（不落半写）。
        失败：本方法不吞异常，由调用方只 trace、不阻断新局。

        设计依据：程序=物理支柱（「每件随身物在世界上有实体、栏里存引用」是客观
        落库，名字原样取自角色卡，程序不判断物品内容）；分工原则（是否/有无归程序，
        叙事称呼归 AI）；剃刀（复用 item_entities + inventory 最小面）；盲 AI
        （不注入、不注册工具、不输出系统词）。
        """
        names = self._initial_item_names(character or {})
        if not names:
            return []
        pc = next((e for e in state.list_entities() if e["type"] == "pc"), None)
        if pc is None:
            return []
        created: list[str] = []
        pc_id = str(pc.get("id") or "")
        from coc import trunk_tools as _trunk_tools   # 惰性：已登记归属写者
        # StateStore 事务不支持嵌套：新局（game_loop.new_game）已开外层事务，
        # 直接复用；独立调用时由本方法开事务保证「入栏 + 转 holder」原子。
        _tx = (nullcontext() if getattr(state, "_in_transaction", False)
               else state.transaction())
        with _tx:
            for name in names:
                eid, is_new, _added = _inventory.ensure_owned(
                    state, pc, name, brief="初始携带", source="new_game")
                # 初始物品属于 PC 随身：入栏成功即转 holder（场景坐标清空）。
                _trunk_tools._claim_item_owner(state, pc_id, eid)
                if is_new:
                    created.append(eid)
        return created

    def seed_initial_scene(self, state, background_card: dict | None = None) -> str:
        """新局初始地点/场景种子：background_canon.initial_place（缺失/空回退 region）
        → 初始 place + clock.now.place + scene.active（经既有 entity_scan.set_scene_active
        单写面）。

        范围（只做 new_game seed 初始化）：
          · 初始地点优先取 background_canon.initial_place（开场 PC 所在的具体地点）；
            缺失/空回退 background_canon.region；再空回退
            world_foundation.module_config.region；都空 → 零行为（不建实体、不写 clock/scene）。
          · 已有 place 实体或 clock.now.place 非空 → 不重复创建、不覆盖，直接返回。
          · 新建 place：state.create_entity("place", {"core":{"name": 初始地点}},
            source="new_game")。
          · clock.now 保留已有 day/slot/year_note/season 等字段，只补 place=初始地点；
            source="new_game"（标明新局初始化）。
          · scene.active 只经 coc.entity_scan.set_scene_active(state, place_id, round_no=0)
            设置；不改 entity_scan（沿用其唯一写面与 ENTITY_SCAN 无关的既有语义）。

        时机（留核心）：new_game 在 background_canon 写入后、事务内调用。
        设计依据：分工原则（地点名来自背景卡客观落库；initial_place 是开场 PC 具体地点、
        region 是更大范围地域，故优先具体地点）/ 剃刀（复用 create_entity +
        set_scene_active 单写面，不建第二写面/模块/开关）/ 开关法（set_scene_active 的
        开关语义由 owner 保持不变）/ 有序度（初始地点空即零行为）。返回新 place_id；
        跳过/空时返回 ""。
        """
        card = background_card if isinstance(background_card, dict) else {}
        place_name = str(card.get("initial_place") or "").strip()
        if not place_name:
            place_name = str(card.get("region") or "").strip()
        if not place_name:
            mc = state.get_data("world_foundation", "module_config", {}) or {}
            if isinstance(mc, dict):
                place_name = str(mc.get("region") or "").strip()
        if not place_name:
            return ""
        if any(e.get("type") == "place" for e in state.list_entities(only_world=False)):
            return ""
        now = state.get_data("clock", "now", None)
        if isinstance(now, dict) and str(now.get("place") or "").strip():
            return ""
        if "clock" not in state.list_types():
            state.register_type("clock", version=1,
                                description="游戏内时间：day/slot/year_note/season"
                                            "+place（place=AI 锚定当前地点）")
        from coc import entity_scan as _entity_scan  # 惰性：场景指针唯一写面
        place_id = state.create_entity(
            "place", {"core": {"name": place_name}}, source="new_game")
        now_new = dict(now) if isinstance(now, dict) else {}
        now_new["place"] = place_name
        state.set_data("clock", "now", now_new, source="new_game")
        _entity_scan.set_scene_active(state, place_id, round_no=0)
        return place_id

    def seed_world(self, character: dict, state) -> None:
        """B4：引力种子写入（开局定死，游戏中不可改）。

        时机（留核心）：new_game world_prefs 落库后、模块 on_new_session 前。
        gravity_type 经 world_prefs 携带（UI「构造」下拉）；未传/非法值 → 默认 hybrid
        （旧档兼容同源：旧档无 gravity_source 时 read_gravity 也回退 hybrid，不报错）。
        plotMode 过滤不波及本方法所读两键（gravity_type/plot 均非 plotMode）。"""
        wp = character.get("world_prefs") or {}
        _gtype = str(wp.get("gravity_type") or "").strip()
        if _gtype not in ("outline", "time", "goal", "hybrid"):
            _gtype = "hybrid"
        # 沙盒贴标签：gravity_source=本局数据=module
        state.write_foundation(
            "gravity_source",
            {"type": _gtype, "direction": "", "source_module": "", "updated_round": 0},
            source="new_game", layer="module")
        # 剧情构想升格 core_goal（与 gravity_source 同层；目标导向类引力读此）。
        _plot = str(wp.get("plot") or "").strip()
        if _plot:
            # 沙盒贴标签：core_goal=剧情构想=本局数据=module（同上表）
            state.write_foundation("core_goal", {"desc": _plot, "created_round": 0},
                                    source="new_game", layer="module")

    def inject_presence(self, state, assembler, round_no: int, is_ooc: bool) -> None:
        """B6+B7+B7.5：在场行 + play_brief 块 + 性格底色块（节奏判定共用一入口，
        OOC/IC 同口径）。

        is_ooc 供实例区分场景（COC 实现当前不分支——两分支行为一致）。"""
        # ---- B6 在场行注入 ----
        # 节奏=事件必注（任一记录 last_updated_round >= 本轮-1）或每 (interval+1) 轮。
        # 无记录的已登记 NPC 默认 present（默认一直在/旧档兼容）；
        # pending 实体不是实体表成员，天然不进本行（pending 不写位置）。
        # 名字取自实体 core（登记名失真时以实体表为准）；已删实体自然消失。
        cfg = config.TUNABLE.get("npc_location", {})
        locs = state.get_data("npc_location", "locations", {}) or {}
        # 分组逻辑收敛为 fact_sheet.present_groups 单一事实源（事实清单在场行反向
        # 复用，分组规则一处维护）；本行独有信息=他处/下落不明两组（事实清单只带 present）
        groups = present_groups(state)
        if not (groups["present"] or groups["nearby"] or groups["unknown"]):
            return
        # 有卡 NPC 的 play_brief 每轮在场必注
        # （不跟位置行的节奏——它是「这一场怎么演」，不是「他在不在」的重复）。
        # 一次建「实体→卡」表供本函数三处共用（play_brief 注入 / 旧倾向抑制）。
        bound = self._bound_cards(state)
        event_fresh = any(r.get("last_updated_round", -1) >= round_no - 1
                          for r in locs.values())
        interval = int(cfg.get("inject_interval", 1))
        periodic = interval > 0 and round_no % (interval + 1) == 0
        due = bool(event_fresh or periodic)
        if due:
            lines = []
            if groups["present"]:
                lines.append("【在场】" + "、".join(groups["present"]))
            if groups["nearby"]:
                lines.append("【他处】" + "、".join(groups["nearby"]))
            if groups["unknown"]:
                lines.append("【下落不明】" + "、".join(groups["unknown"]))
            text = "\n".join(lines)
            cap = int(cfg.get("max_inject_chars", 120))
            if len(text) > cap and groups["unknown"]:   # 超帽先丢下落不明行（保在场/他处）
                lines = [ln for ln in lines if not ln.startswith("【下落不明】")]
                text = "\n".join(lines)
            if len(text) > cap:                          # 仍超 → 截名字列表
                text = text[: cap - 1] + "…"
            if text.strip():
                assembler.inject("state", text, priority=1, source="trunk")
        # B7.5：play_brief 块（在场+有卡才注；不跟位置行节奏）
        self._inject_play_brief(state, assembler, bound)
        # 4-E：性格底色块——注入频率同位置字段（本节奏判定共用，出场必注+隔轮注同一入口），
        # 位置行文本零变化（LOC 组断言零波及）
        if due:
            self._inject_personality(state, assembler, bound)

    @staticmethod
    def _bound_cards(state) -> dict:
        """实体 id → 已绑内层池卡（只读；池空 → {}）。

        `has_cards` 先探针：池不存在（生成器关 / 生成失败 / 旧档无池）→ 直接 {}，
        **不触发 list_cards 的 register_type 与快照读取**（开关法：关态零读取主流）。
        一次建表供 play_brief 注入与旧倾向抑制共用，同一轮不重复扫池。
        """
        if not _npc_pool.has_cards(state):
            return {}
        try:
            cards = _npc_pool.list_cards(state)
        except Exception:      # noqa: BLE001 - 只读防呆：读不到按没池
            return {}
        out: dict = {}
        for card in cards:
            if str(card.get("status") or "") != "bound":
                continue
            eid = str(card.get("bound_entity_id") or "")
            if eid:
                out[eid] = card
        return out

    def _inject_play_brief(self, state, assembler, bound: dict) -> None:
        """B7.5 · play_brief 块。

        口径：
          · **只对在场 NPC**：present 组才注；他处（nearby）/下落不明（unknown）
            不注（与 B6 在场行同一分组事实源，不另造判据）；
          · **有卡才注**：没绑池卡的 NPC 不注（名字/倾向仍走原有通道）；
          · **一段一块**：每个 NPC 单独一次 inject，四行短笺自成一段，不与他人
            拼行、不加任何块头；
          · **不注旧 tendency**：有卡时 `_inject_personality` 对该实体跳过——
            双源只留卡（避免同一个 NPC 两句不同的性格描述进上下文）；
          · **无机制词/secret content**：文本完全取自
            `npc_pool.render_play_brief`（名字 / 底色 / 台词 / 边界四类世界内
            描述；secret 只露 flag+hints），本方法不加任何系统话术。
        盲 AI：注入里不出现卡 / 池 / 权重 / 绑定等零件名；本方法不发 trace、
        不写状态（纯读+注入）。
        """
        if not bound:
            return
        locs = state.get_data("npc_location", "locations", {}) or {}
        blocks: list[str] = []
        for e in state.list_entities():
            if e["type"] != "npc" or e["scene_only"]:
                continue
            card = bound.get(e["id"])
            if not card:
                continue
            rec = locs.get(e["id"]) or {}
            status = rec.get("status") if rec.get("status") in ("present", "nearby",
                                                               "unknown") else "present"
            if status != "present":           # 只在场
                continue
            name = str(e["data"].get("core", {}).get("name") or e["id"])
            brief = _npc_pool.render_play_brief(card, name)
            if brief:                          # 无名/坏卡 → 整张不渲染（npc_pool 保证）
                blocks.append(brief)
        for block in blocks:
            assembler.inject("state", block, priority=1, source="trunk")

    def _inject_personality(self, state, assembler, bound: dict | None = None) -> None:
        """B7 · 4-E 性格底色块：前台 NPC 五维判断倾向注入（state 层独立块，单块头只写一次）。

        前台=在场（present/nearby，无记录默认 present 同 present_groups 语义）∧ 有 seed
        ∧ 近 interact_window 轮内交流过；后台（在场未交流/超窗）与不在场（unknown）零注入，
        seed 留档不删不重抽（一抽定终身）。
        **有卡抑制**：绑了内层池卡的 NPC 不再注旧
        tendency——卡是唯一性格源（双源会给出两句不同描述）；brief 由
        `_inject_play_brief` 另段承载（只在场）。
        状态信号红线：判定只用事实字段（在场状态/轮次/last_interact_round），
        零场景类型判断；盲AI：块内只有名字+判断倾向句，无池/权重/五维键名。"""
        cfg = config.TUNABLE.get("personality_pool", {})
        win = int(cfg.get("interact_window", 5))
        locs = state.get_data("npc_location", "locations", {}) or {}
        rnd = state.get_round()
        bound = bound or {}
        lines = []
        for e in state.list_entities():
            if e["type"] != "npc" or e["scene_only"]:
                continue
            if e["id"] in bound:              # 有卡：旧倾向抑制（双源只留卡）
                continue
            seed = e["data"].get("personality_seed")
            if not seed:                      # 旧档兼容：无 seed 跳过（不报错不注入）
                continue
            rec = locs.get(e["id"]) or {}
            status = rec.get("status") if rec.get("status") in ("present", "nearby", "unknown") else "present"
            if status == "unknown":           # 不在场：不注（seed 留档）
                continue
            last_i = rec.get("last_interact_round")
            if last_i is None or (rnd - last_i) > win:   # 后台：只注位置（位置行已承载）
                continue
            name = str(e["data"].get("core", {}).get("name") or e["id"])
            lines.append(f"{name}：{seed['tendency_text']}")
        if not lines:
            return
        assembler.inject("state", "【性格底色】\n" + "\n".join(lines),
                         priority=1, source="trunk")

    def inject_gravity(self, state, assembler) -> None:
        """B8：每轮引力读+注（动态读链合成方向，避免陈旧）。

        方向感出口纪律（四不做四要做）：不预设事件/不描述玩家该
        怎么做/不描述因果/不催推进；direction 为空（数据不足）= 本轮无引力段，
        不硬编不虚构。"""
        _g = read_gravity(state.get_data("world_foundation", "module_config", {}) or {},
                          state)
        # 沙盒贴标签：回写与开局同 key 同 layer=module（侧表随写随刷保持一致）
        state.write_foundation("gravity_source", _g, source="gravity_reader",
                               layer="module")
        if _g["direction"]:
            assembler.inject("static", f"【世界引力】{_g['direction']}",
                             priority=1, source="trunk")
