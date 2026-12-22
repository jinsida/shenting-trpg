"""
主干模块①：规则引擎（不可拆卸、不可禁用）
==========================================
规则引擎 = 唯一有权决定成功/失败的主干核心：
  - 分工原则：程序管客观是否，AI 管叙事应该——AI 永远不得自行判定成败，
    只能通过 coc__check / coc__san_check 工具请求本引擎判定
  - 硬地基：角色属性结构支持扩展字段——主干只读写核心字段（HP/SAN/状态/物品），
    规则专属字段（STR/CON/技能等）由规则配置管理
  - 软地基：工具注册表动态注册——规则专属工具带 coc__ 命名空间前缀
"""
from __future__ import annotations

import json
import random
import re
from typing import Optional

from config import COC_RULES_PATH, TUNABLE  # noqa: E402
from engine import tool_proposal  # noqa: E402  （规则工具提案访问口）
from engine.errors import RuleEngineError  # noqa: E402  （coc/ 无 errors 邻居，指向核心 engine.errors）

SUCCESS_LEVELS = ["大成功", "极难成功", "困难成功", "常规成功", "失败", "失败大"]

# 不提供 DIFFICULTY_MET_LEVELS 难度对照表，也不让 coc__check 返回 difficulty/difficulty_met 两键：
# difficulty 与成功等级语义重叠，met 布尔徒增 AI 混淆；缺口在叙事层，
# 叙事口径由 kp_general【等级叙事】难度对照句承接。


class RulesEngine:
    """规则引擎：读取 rules/coc.json，唯一行使成败判定权。"""

    def __init__(self) -> None:
        with open(COC_RULES_PATH, "r", encoding="utf-8") as f:
            self.cfg = json.load(f)
        self._state = None  # 注入的 StateStore（setup 时绑定）
        self._forced_roll: Optional[int] = None  # //mock: 测试通道：一次性强制骰槽位（进程内存）

    def set_forced_roll(self, roll: int) -> None:
        """//mock:（测试者命令通道）：设置一次性强制骰。下一次 coc__check 消费；
        coc__san_check 不读取本槽位（边界：只影响 coc__check）。"""
        self._forced_roll = max(1, min(100, int(roll)))

    def clear_forced_roll(self) -> None:
        """清除强制骰槽位（coc__check 消费后即清；game_loop 在异常路径兜底再清，防跨检定残留）。"""
        self._forced_roll = None

    # ======================================================
    # 骰子核心
    # ======================================================
    @staticmethod
    def _d(n: int) -> int:
        return random.randint(1, n)

    def roll_d100(self, bonus_dice: int = 0, penalty_dice: int = 0) -> dict:
        """COC 百面骰（支持奖惩骰）：个位骰一次，十位骰多枚，奖励骰取最优、惩罚骰取最劣。"""
        if bonus_dice and penalty_dice:
            # 奖惩骰同时存在时相互抵消（COC 惯例）
            n = abs(bonus_dice - penalty_dice)
            mode = "bonus" if bonus_dice > penalty_dice else "penalty" if penalty_dice > bonus_dice else "none"
        else:
            n, mode = max(bonus_dice, penalty_dice), ("bonus" if bonus_dice else "penalty" if penalty_dice else "none")
        units = self._d(10)  # 0-9
        tens_pool = [self._d(10) for _ in range(n + 1)]
        candidates = []
        for t in tens_pool:
            if t == 0 and units == 0:
                candidates.append(100)
            else:
                candidates.append((t % 10) * 10 + (10 if units == 0 else units))
        if mode == "bonus":
            roll = min(candidates)
        elif mode == "penalty":
            roll = max(candidates)
        else:
            roll = candidates[0]
        return {"roll": roll, "units": units, "tens_pool": tens_pool, "mode": mode}

    def roll_dice_expr(self, expr: str) -> int:
        """解析骰子表达式（如 1d6、1d4+1、2d6+6、3d6*5）。供 SAN 扣减与创卡使用。"""
        expr = expr.strip().replace(" ", "").replace("×", "*").replace("D", "d")
        if expr.isdigit():
            return int(expr)
        m = re.fullmatch(r"(\d*)d(\d+)(?:([+\-*])(\d+))?", expr)
        if not m:
            raise RuleEngineError(f"无法解析骰子表达式: '{expr}'")
        cnt = int(m.group(1) or 1)
        faces = int(m.group(2))
        op, num = m.group(3), int(m.group(4) or 0)
        total = sum(self._d(faces) for _ in range(cnt))
        if op == "+":
            total += num
        elif op == "-":
            total -= num
        elif op == "*":
            total *= num
        return total

    def roll_stats(self) -> dict:
        """COC 标准创卡掷骰：STR/CON/DEX/APP/POW=3d6*5；SIZ/INT/EDU/LUK=(2d6+6)*5。"""
        attrs = {}
        for key, spec in self.cfg["attributes"].items():
            if key.startswith("_") or not isinstance(spec, dict) or "formula" not in spec:
                continue  # 跳过注释键与子配置段（如 creation 创卡约束段）
            formula = spec["formula"]
            if formula == "3d6*5":
                attrs[key] = sum(self._d(6) for _ in range(3)) * 5
            elif formula == "(2d6+6)*5":
                attrs[key] = (sum(self._d(6) for _ in range(2)) + 6) * 5
            else:
                attrs[key] = self.roll_dice_expr(formula)
        con, siz, pow_ = attrs["CON"], attrs["SIZ"], attrs["POW"]
        return {
            "attributes": attrs,
            "hp_max": max(1, (con + siz) // 10),
            "san": pow_,
            "mp": max(1, pow_ // 5),
        }

    # ======================================================
    # 成败判定（唯一权威）
    # ======================================================
    def judge(self, skill_value: int, bonus_dice: int = 0, penalty_dice: int = 0,
              forced_roll: Optional[int] = None,
              base_skill: Optional[int] = None) -> dict:
        """执行一次 COC 检定并判定成败等级。除本方法外，系统内任何组件无权判定成败。
        forced_roll（//mock: 测试通道，默认 None 零影响）：非 None 时跳过掷骰直接
        采用该值（强制值即最终骰，奖惩骰本检定不参与）；成功等级照常走判定链。
        base_skill（可选，默认 None 零影响）：大成功/大失败判定用未折算的技能值；
        skill_value 仍是本次成功等级的阈值（交棒路径 skill_value = 难度折算后的 target，
        base_skill = 角色原始技能值——96-99 是否大失败按原始技能判，成功档位按 target 判）。"""
        if forced_roll is not None:
            roll = max(1, min(100, int(forced_roll)))
            d = {"roll": roll, "units": roll % 10, "tens_pool": [(roll // 10) % 10], "mode": "forced"}
        else:
            d = self.roll_d100(bonus_dice, penalty_dice)
            roll = d["roll"]
        _crit_skill = skill_value if base_skill is None else base_skill
        if roll == self.cfg["dice"]["crit_value"]:
            level = "大成功"
        elif _crit_skill >= 50 and roll == 100:
            level = "失败大"
        elif _crit_skill < 50 and roll >= 96:
            level = "失败大"
        elif roll <= skill_value // self.cfg["difficulty"]["extreme_factor"]:
            level = "极难成功"
        elif roll <= skill_value // self.cfg["difficulty"]["hard_factor"]:
            level = "困难成功"
        elif roll <= skill_value:
            level = "常规成功"
        else:
            level = "失败"
        return {**d, "skill_value": skill_value, "success_level": level, "success": not level.startswith("失败")}

    # ======================================================
    # 技能取值（核心字段 + 规则专属字段分工）
    # ======================================================
    def resolve_attribute(self, pc_entity: dict, skill: str) -> Optional[int]:
        """属性通道（全属性）：skill 串与属性匹配则取角色卡
        属性值，未命中返回 None。匹配规则：英文键仅精确（防 "POINT" 含 "INT" 类误伤）；
        中文名精确优先、包含别名次之（幸运检定→幸运）。取值读 pc rule.attributes
        （创卡掷出的 LUK/STR/…），无该字段→None（旧卡回落原链）。"""
        rule = pc_entity["data"].get("rule", {})
        attrs = rule.get("attributes", {}) or {}
        name_map = {}
        for key, spec in self.cfg.get("attributes", {}).items():
            if not key.startswith("_") and isinstance(spec, dict) and spec.get("name"):
                name_map[key] = str(spec["name"])
        if skill in name_map:   # 英文键仅精确
            val = attrs.get(skill)
            return int(val) if val is not None else None
        for key, cname in name_map.items():   # 中文名精确优先/包含别名次之（字典序稳定）
            if cname and (cname in skill or skill in cname):
                val = attrs.get(key)
                if val is not None:
                    return int(val)
        return None

    def get_skill_value(self, pc_entity: dict, skill: str) -> int:
        rule = pc_entity["data"].get("rule", {})
        skills = rule.get("skills", {})
        if skill in skills:
            return int(skills[skill])
        # 别名宽松匹配（AI 可能写"侦查检定""斗殴(拳击)"等）
        for name, val in skills.items():
            if name in skill or skill in name:
                return int(val)
        # attributes 通道全量化：skill 字段技能+属性双查（幸运特例的泛化）。优先级：技能精确
        # →技能别名→属性（英文键精确/中文名别名）→defaults 别名→兜底；技能恒先于属性。
        val = self.resolve_attribute(pc_entity, skill)
        if val is not None:
            return val
        defaults = self.cfg["skills"]["defaults"]
        for name, val in defaults.items():
            if name in skill or skill in name:
                return int(val)
        return int(defaults.get("斗殴", 25) if "斗殴" in skill else 5)

    def set_san(self, pc_entity: dict, new_san: int) -> None:
        core = {"san": max(0, new_san)}
        self._state.update_entity(pc_entity["id"], {"core": core}, source="rules_engine")

    def set_hp(self, pc_entity: dict, new_hp: int) -> None:
        core = {"hp": max(0, new_hp)}
        self._state.update_entity(pc_entity["id"], {"core": core}, source="rules_engine")

    def set_mp(self, pc_entity: dict, new_mp: int) -> None:
        """MP 唯一写者（与 set_hp / set_san 同口径）：只兜底 ``>=0``，不设上限。

        clamp 上限（``mp_max``）由调用方 event_apply 给——与 ``set_hp``/``set_san``
        的分工一致（本层只认「不写负数」，不复制资源的派生规则）。
        """
        core = {"mp": max(0, new_mp)}
        self._state.update_entity(pc_entity["id"], {"core": core}, source="rules_engine")

    # ======================================================
    # 规则专属工具注册（coc__ 命名空间，由规则配置驱动）
    # ======================================================
    def setup_tools(self, gateway, state_store) -> None:
        """把 COC 规则专属工具注册进工具调用网关。"""
        self._state = state_store

        def coc_check(args: dict) -> dict:
            """对玩家角色执行技能检定。返回骰值与成败等级，AI 必须依据结果叙事。"""
            builder = tool_proposal.current_builder()
            if builder is not None:
                pc = (builder.find_entity_by_name(args.get("_pc_name", ""))
                      or self._default_pc(builder))
            else:
                pc = state_store.find_entity_by_name(args.get("_pc_name", "")) or self._default_pc(state_store)
            if pc is None:
                raise RuleEngineError("未找到玩家角色实体")
            skill = args["skill"]
            attr_val = self.resolve_attribute(pc, skill)   # 通道标注（双查可区分）
            value = self.get_skill_value(pc, skill)
            forced = self._forced_roll   # //mock: 一次性槽位只在 coc__check 消费
            self._forced_roll = None     # 读取即清（一次一清；san_check 不读取不清）
            res = self.judge(
                value,
                bonus_dice=int(args.get("bonus_dice", 0) or 0),
                penalty_dice=int(args.get("penalty_dice", 0) or 0),
                forced_roll=forced,
            )
            if builder is not None:
                builder.append_event(
                    actor=pc["data"]["core"]["name"], target="规则引擎",
                    action=f"{skill}检定", detail=f"{res['roll']}/{value} {res['success_level']}")
                if builder.draft_text:
                    builder.add_evidence(builder.draft_text)
                builder.add_system_record()
            else:
                state_store.append_event(
                    actor=pc["data"]["core"]["name"], target="规则引擎",
                    action=f"{skill}检定", detail=f"{res['roll']}/{value} {res['success_level']}")
            if res["success"]:
                hint = "请严格依据该结果叙事；发现应克制、留余地。"
            else:
                # 失败信息纪律：失败只开放过程/环境/感受三通道
                hint = ("请严格依据该结果叙事。【失败信息纪律】本次检定失败：只允许描写行动过程、"
                        "环境静态细节与角色主观感受，不得给出任何内容层面的信息或事件——"
                        "NPC 不松口就是真的没有透露，不得借表情、动作或只言片语暗示真相，"
                        "也不得出现新的发现或线索。失败的表现是此路不通，而非换一种方式给出答案。")
                # 解读类检定失败加严：感受通道也封闭，只留可观察行为
                if skill in TUNABLE["check_trigger"]["interpretive_skills"]:
                    hint += (f"【解读类加严】本次为解读类检定（{skill}）失败：你只能描写可直接观察的行为"
                             f"（对方做了什么、说了什么），不得给出任何心理判断或动机解读"
                             f"——不得写'你感觉到他在隐瞒/他心里另有打算'这类结论；"
                             f"解读失败就是解读失败，判断权留给玩家。")
            return {
                "skill": skill, "skill_type": "属性" if attr_val is not None else "技能",
                "skill_value": value, "roll": res["roll"],
                "success_level": res["success_level"], "success": res["success"],
                "hint": hint,
            }

        def coc_san_check(args: dict) -> dict:
            """理智检定：自动与角色当前 SAN 对比，并按给定表达式扣除。"""
            builder = tool_proposal.current_builder()
            pc = self._default_pc(builder if builder is not None else state_store)
            if pc is None:
                raise RuleEngineError("未找到玩家角色实体")
            cur = int(pc["data"]["core"].get("san", 50))
            res = self.judge(cur)
            loss_expr = args.get("loss_success") if res["success"] else args.get("loss_fail")
            loss_expr = loss_expr or (self.cfg["san_check"]["default_loss_success"] if res["success"]
                                      else self.cfg["san_check"]["default_loss_fail"])
            loss = self.roll_dice_expr(loss_expr) if str(loss_expr) not in ("0", "") else 0
            new_san = cur - loss
            if builder is not None:
                builder.update_entity(pc["id"], {"core": {"san": max(0, new_san)}})
                builder.append_event(
                    actor=pc["data"]["core"]["name"], target="规则引擎",
                    action="理智检定", detail=f"{res['roll']}/{cur} {res['success_level']} SAN-{loss}")
                if builder.draft_text:
                    builder.add_evidence(builder.draft_text)
                builder.add_system_record()
            else:
                self.set_san(pc, new_san)
                state_store.append_event(
                    actor=pc["data"]["core"]["name"], target="规则引擎",
                    action="理智检定", detail=f"{res['roll']}/{cur} {res['success_level']} SAN-{loss}")
            return {
                "roll": res["roll"], "san_before": cur, "loss": loss, "san_after": new_san,
                "success_level": res["success_level"],
                "hint": "若 SAN 损失≥5 请描写角色的强烈不安；低 SAN 时可加入错觉与焦虑。",
            }

        gateway.register_tool(
            name="coc__check", source="rule", handler=coc_check,
            description="对玩家角色执行 COC 技能检定。凡成败存疑的行动必须先调用本工具。",
            parameters={
                "type": "object", "required": ["skill"],
                "properties": {
                    "skill": {"type": "string",
                              "description": "技能名或属性名。技能如：侦查/聆听/斗殴/说服/潜行；"
                                             "属性如：幸运/力量/敏捷（幸运检定、属性对抗直接传属性名，"
                                             "引擎自动读角色卡属性值）"},
                    "difficulty": {"type": "string", "enum": ["常规", "困难", "极难"],
                                    "description": "难度（影响叙事要求）"},
                    "bonus_dice": {"type": "integer", "minimum": 0, "maximum": 2,
                                    "description": "奖励骰数量（优势情境）"},
                    "penalty_dice": {"type": "integer", "minimum": 0, "maximum": 2,
                                     "description": "惩罚骰数量（劣势情境）"},
                    "reason": {"type": "string", "description": "一句话说明为何检定"},
                },
            })
        gateway.set_tool_write_mode("coc__check", "proposal")

        gateway.register_tool(
            name="coc__san_check", source="rule", handler=coc_san_check,
            description="理智检定（COC）。目睹恐怖/诡异事物时必须调用。",
            parameters={
                "type": "object", "required": [],
                "properties": {
                    "loss_success": {"type": "string", "description": "成功时扣减表达式，如 0 或 1"},
                    "loss_fail": {"type": "string", "description": "失败时扣减表达式，如 1d6"},
                    "reason": {"type": "string", "description": "触发理智检定的原因"},
                },
            })
        gateway.set_tool_write_mode("coc__san_check", "proposal")

    @staticmethod
    def _default_pc(state_store) -> Optional[dict]:
        pcs = [e for e in state_store.list_entities() if e["type"] == "pc"]
        return pcs[0] if pcs else None
