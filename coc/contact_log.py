"""
可插拔模块：接触记录（contact_log）
=============================================================
职责：每轮扫描 tool_log 中的实体接触工具，轻记「谁在何时接触了什么」；
     首次接触给真实存在的实体打「已接触」标签。
用途：世界档案馆「仅接触过可见」的过滤数据源——【本模块只记录，消费方在世界档案馆】：
     关系值沉淀 / 档案馆可见性过滤不在本模块边界内。

边界：
  - 对 AI 零注入、零工具注册（AI-程序通信墙外纯程序侧记录，魔术原则：AI 不感知）；
  - gen__register_clue 不记（线索=知识非实体，无 entity 落点；linked_entity 留给消费方评估）；
  - 轻记粒度=每轮每实体一条（同轮多工具合并进 how）；条目不设上限（保留策略归消费方定）；
  - 「已接触」标签仅在实体真实存在时打（pending/暂挂实体只记 log，防引用冲突+防未转正
    实体提前进入可见集）。
存储：register_type("contact_log") v1 → set_data key="log" 追加式数组；
     随快照存档/恢复零成本；旧档缺类型由 get_data 缺省兜底（零迁移）。
"""
from __future__ import annotations

from clock_text import ui_time_line  # noqa: E402  （接触日志时间戳与状态栏同源）
from typing import TYPE_CHECKING

from modules.base_module import BaseModule, ModuleContext  # 跨包绝对导入（base_module 在 modules/ 包内）

if TYPE_CHECKING:
    from engine.state_store import StateStore

CONTACT_TAG = "已接触"          # 世界档案馆「仅接触过可见」的标记位（消费方在世界档案馆）


def _ent_name(state: "StateStore", eid: str) -> str:
    ent = state.get_entity(eid) if eid else None
    return ((ent or {}).get("data", {}).get("core", {}) or {}).get("name", "")


# ---- 提取器：从 (args, result) 取 (entity_id, entity_name)；返回 ("", "") 表示跳过 ----
# 拒绝形态逐工具核对：allowed:False / error 键 / updated:False 均跳过。

def _ex_register_entity(state, args, result):
    if result.get("allowed") is False:
        return "", ""
    return (str(result.get("entity_id") or ""), str(args.get("name") or "").strip())

def _ex_acquire_item(state, args, result):
    if result.get("allowed") is False:
        return "", ""
    return (str(result.get("entity_id") or ""), str(args.get("item_name") or "").strip())

def _ex_update_npc_state(state, args, result):
    if result.get("updated") is False or result.get("error"):
        return "", ""
    eid = str(args.get("npc_id") or "").strip()
    return (eid, _ent_name(state, eid))

def _ex_register_content(state, args, result):
    if result.get("allowed") is False:
        return "", ""
    eid = str(args.get("entity_id") or "").strip()
    return (eid, _ent_name(state, eid))

def _ex_add_possession(state, args, result):
    if result.get("error"):
        return "", ""
    name = str(args.get("name") or "").strip()
    ent = state.find_entity_by_name(name) if name else None
    return ((ent or {}).get("id", ""), name)


# 接触工具白名单：name -> 提取器
CONTACT_TOOLS = {
    "gen__register_entity":  _ex_register_entity,
    "gen__acquire_item":     _ex_acquire_item,
    "gen__update_npc_state": _ex_update_npc_state,
    "gen__register_content": _ex_register_content,
    "trunk__add_possession": _ex_add_possession,
}


class ContactLog(BaseModule):
    """接触记录（只记录不消费）。execution_order=78 末位：tool_log 已定局，无下游读取方。"""

    name = "contact_log"
    description = "接触记录：谁在何时接触了什么（世界档案馆『仅接触过可见』数据源）"
    reads: set = {"clock", "contact_log", "tag", "entity"}
    writes: set = {"contact_log", "tag"}
    requires: list = []
    execution_order = 78
    priority = 5
    default_enabled = True

    def on_register(self, ctx: ModuleContext) -> None:
        ctx.state.register_type("contact_log", version=1,
                                description="接触记录：谁在何时接触了什么（追加式）")

    def on_round_end(self, ctx: ModuleContext, ai_text: str, tool_calls: list[dict]) -> None:
        if not tool_calls:
            return
        state = ctx.state
        touched: dict[str, dict] = {}          # key=entity_id（无名实体退化为 name:前缀）
        for tc in tool_calls:
            tool = str((tc or {}).get("name", ""))
            extractor = CONTACT_TOOLS.get(tool)
            if extractor is None:
                continue
            eid, ename = extractor(state, tc.get("args") or {}, tc.get("result") or {})
            if not eid and not ename:
                continue
            key = eid or ("name:" + ename)
            rec = touched.get(key)
            if rec is None:
                touched[key] = {"what_id": eid, "what": ename, "how": [tool]}
            elif tool not in rec["how"]:       # 同轮同实体多工具合并（轻记粒度）
                rec["how"].append(tool)
        if not touched:
            return

        round_now = state.get_round()          # 状态库轮次（boot ctx 轮次可能陈旧，以状态库为准）
        pc = next((e for e in state.list_entities() if e["type"] == "pc"), None)
        who = ((pc or {}).get("data", {}).get("core", {}) or {}).get("name", "未知")
        clock = state.get_data("clock", "now", {}) or {}
        when = ui_time_line(clock)   # UI 风格（深秋 · 第1天 · 上午 · 1925年）

        log = state.get_data("contact_log", "log", []) or []
        contacted = set(state.entities_with_tag(CONTACT_TAG))
        for rec in touched.values():
            log.append({"round": round_now, "time": when, "who": who,
                        "what_id": rec["what_id"], "what": rec["what"], "how": rec["how"]})
            eid = rec["what_id"]
            # 首次接触打标签（实体真实存在才打；pending/暂挂只记 log）
            if eid and eid not in contacted and state.get_entity(eid) is not None:
                state.add_tag(eid, CONTACT_TAG, source=self.name)
                contacted.add(eid)
        state.set_data("contact_log", "log", log, source=self.name)
        ctx.bus.trace(self.name, "record", f"round={round_now} 接触={len(touched)} 笔")
