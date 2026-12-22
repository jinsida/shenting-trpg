"""
可插拔模块：实体白名单
============================================================
- 做法：每轮注入已注册有效实体列表，AI 不得虚构
- 复杂度：极低。降低"系统性不可靠"为"偶发性不可靠"
- 只读模块：reads=[entity, extraction, scene]，无写入
  （extraction 只读 open 冲突 → 注入「同名待确认」一行；
   只读不写，冲突消解仍归 AI 叙事判断）
  （按类型分视图：pc/npc/item/place/其他 分组，
   组标题+条目；只改注入格式，不改状态/检索，条目仍带 name/id/brief）
  （scene.active 存在时只注该场景的实体——
   坐标 scene_id 指向别的场景的实体不注；ambient 只随场景/父注（scene_id 必须是
   当前场景）；未定位实体（无 placement / scene_id 为空）维持现状照注。
   无 scene.active = 零行为变化。依据「有序度」：旧档/未定位不隐藏，避免把
   存量实体一次性从上下文里抹掉；依据「AI 判断权保留」：只筛"在哪"，不判"重要"。）
 （空壳实体潮汐呈现：
   空壳 = active 条目恰好 1 条且 kind=identity；默认不进白名单的普遍背景。
   空壳只在用户本轮点名 / 当前场景 / PC / 有池卡时注入；有效实体（>1 active
   条目）照旧注入。保留层不写、不删——本模块仍只读。
   依据「分工原则」：空壳是客观条目形状判断，程序只判数量与 kind；
   「AI 判断权保留」：是否值得呈现仍归 AI，本模块只做潮汐的默认不注；
   「有序度」：0 条目/读失败按非空壳维持旧行为，不把存量实体抹掉；
   「剃刀原理」：不新增表/开关，复用 entity_context 解析与 entity_model 条目读；
   「开关法」：模块整体仍可经既有开关禁用，禁用时零读取、零注入。）
"""
from __future__ import annotations

from coc import entity_model  # noqa: E402  （坐标只读：get_placement，唯一模型）
from config import TUNABLE  # noqa: E402
import config  # noqa: E402  （KP_READONLY 开关运行时读）
from modules.base_module import BaseModule, ModuleContext  # noqa: E402  （跨包绝对 import：base_module 留 modules/，不走包内相对）

# 按 type 分组。组序固定（与既有 tmap 同词），
# 空组不出标题；四类之外的 type（含 unknown）统一归「其他」，不丢条目。
_GROUP_TITLES = (("pc", "玩家角色"), ("npc", "NPC"), ("item", "物品"), ("place", "地点"))
_OTHER_KEY, _OTHER_TITLE = "other", "其他"


def _is_shell_entity(state, entity_id: str) -> bool:
    """空壳判定：active 条目恰好 1 条且 kind=identity（只读）。

    无条目 / 读失败 → False（按非空壳维持旧行为，有序度：不隐藏存量）。
    """
    try:
        rows = entity_model.list_entries(state, entity_id, active_only=True)
    except Exception:      # noqa: BLE001 - 只读防呆：读不到按非空壳
        return False
    return (len(rows) == 1
            and str(rows[0].get("kind") or "").strip() == "identity")


def _has_pool_card(state, entity_id: str) -> bool:
    """实体是否绑定了池卡（只读；读失败按无卡，不阻断本轮）。"""
    try:
        from coc import npc_pool as _pool
        return bool(_pool.find_bound_card(state, entity_id))
    except Exception:      # noqa: BLE001 - 只读防呆：读不到按无卡
        return False


class EntityWhitelist(BaseModule):
    name = "entity_whitelist"
    description = "实体白名单：每轮注入有效实体列表，约束 AI 不得虚构实体"
    reads = {"entity", "extraction", "scene"}
    writes = set()
    execution_order = 20
    priority = 0          # 白名单是硬约束

    def on_player_input(self, ctx: ModuleContext, text: str) -> None:
        max_desc = TUNABLE["entity_whitelist"]["max_desc_chars"]
        # 当前场景（entity_scan 维护；只读）。无记录/坏档 → ""（维持现状）。
        active = ""
        try:
            rec = ctx.state.get_data("scene", "active", None)
        except Exception:      # noqa: BLE001 - 只读防呆：读不到当无场景
            rec = None
        if isinstance(rec, dict):
            active = str(rec.get("entity_id") or "").strip()
        elif isinstance(rec, str):
            active = rec.strip()
        # 用户本轮点名的实体（只读解析；失败按无点名，不阻断本轮）。
        named_ids: set[str] = set()
        try:
            from coc import entity_context as _entity_context
            named_ids = set(
                _entity_context.resolve_player_entities(ctx.state, text or ""))
        except Exception:      # noqa: BLE001 - 只读防呆：读不到按无点名
            named_ids = set()
        groups: dict[str, list[str]] = {key: [] for key, _ in _GROUP_TITLES}
        groups[_OTHER_KEY] = []
        for ent in ctx.state.list_entities(only_world=True):
            placement = entity_model.get_placement(ctx.state, ent["id"])
            if active:
                scene_id = placement.get("scene_id") or ""
                # 已定位到别的场景 → 不注（只注当前场景）；
                # ambient 只随场景/父注：没有当前场景坐标的 ambient 不注。
                if scene_id and scene_id != active:
                    continue
                if placement.get("importance") == "ambient" and scene_id != active:
                    continue
            # 空壳默认不注；用户本轮点名 / 当前场景 / PC / 有池卡 → 当轮注入。
            # 有效实体（>1 active 条目）与 0 条目/读失败实体照旧注入。
            if _is_shell_entity(ctx.state, ent["id"]):
                if not (ent["id"] in named_ids
                        or ent["id"] == active
                        or str(ent.get("type") or "") == "pc"
                        or _has_pool_card(ctx.state, ent["id"])):
                    continue
            core = ent["data"].get("core", {})
            name = core.get("name", ent["id"])
            brief = (core.get("brief") or core.get("bg") or "")[:max_desc]
            # 条目仍带 name/id/brief（brief 缺省不补造，沿用原「无简介即无冒号尾」形态）
            line = f"- {name}（{ent['id']}）：{brief}" if brief else f"- {name}（{ent['id']}）"
            groups[ent["type"] if ent["type"] in groups else _OTHER_KEY].append(line)
        blocks: list[str] = []
        for key, title in _GROUP_TITLES:
            if groups[key]:
                blocks.append(f"【{title}】")
                blocks.extend(groups[key])
        if groups[_OTHER_KEY]:
            blocks.append(f"【{_OTHER_TITLE}】")
            blocks.extend(groups[_OTHER_KEY])
        whitelist = "\n".join(blocks) if blocks else "（暂无已注册实体）"
        # KP_READONLY=1 时写工具退场，
        # 「需新增先登记」这句指令已无处可执行
        # （登记改由程序侧从草稿抽取）；只留约束，不留登记指令。
        # 开关缺省 0 → 逐字走原文（开关法）。名单本体/分组/优先级零改动。
        if config.kp_write_tools_off():
            _wl_text = f"【已注册实体】名单外具名实体禁止虚构：\n{whitelist}"
        else:
            _wl_text = f"【已注册实体】名单外具名实体禁止虚构；需新增先登记：\n{whitelist}"
        ctx.ai.inject_context("state", _wl_text, priority=0)
        # 消费 structured_extraction 落账的
        # open 冲突，注入「同名待确认」一行。只读状态、只给事实与不确定性，
        # 不消解冲突（同一人/重名/误会仍由 AI 按叙事判断）。
        conflicts = ctx.state.get_data("extraction", "conflicts", []) or []
        names: list[str] = []
        for c in conflicts:
            if c.get("status") != "open":
                continue
            nm = str(c.get("name") or "").strip()
            if nm and nm not in names:
                names.append(nm)
        if names:
            ctx.ai.inject_context(
                "state",
                "【同名待确认】" + "；".join(names) +
                "：待确认实体与已登记实体同名，澄清前不得当作同一人或确定事实。",
                priority=0)
