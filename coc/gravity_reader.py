"""
引力源读取器：给「没主线感 / 世界没回声」一个方向出口（旁路只读）
==========================================================================================
性质：主干旁路只读组件——按构造类型（gravity_type）分流读取对应链的状态接口，
合成一行「方向描述」注入静态层。核心纪律（四不做四要做）：
  不做：不预设具体事件 / 不描述玩家该怎么做 / 不描述因果 / 不告诉 AI「必须推进」；
  要做：给方向感 / 让 AI 知道「世界在动」/ 给主动制造摩擦的依据 / 具体怎么发生 AI 判断。
四条生成规则（方向模板逐字，只给方向不给内容）：
  outline 大纲-主线：读线索链（clue 板）最新线索 → 「方向：XXX 指向下一处」（不给节点）
  time    时间导向：读时间流时钟 → 「方向：距离某件事发生还有 N 时段」（不给是什么事）
  goal    目标导向：读 core_goal（开局由剧情构想落库）→ 「方向：目标在 X，玩家尚未靠近」（不说怎么达成）
  hybrid  混合：多条并行 → 最多 2 条（不描述关系）
通信墙：只经 StateStore 公开接口读（线索板/时钟/core_goal——与 undercurrent 读 clue 同款先例），
不改四条链本身；gravity_type 开局定死游戏中不可改（gravity_source.type 单一事实来源）。
"""
from __future__ import annotations

from config import TUNABLE  # noqa: E402

VALID_TYPES = ("outline", "time", "goal", "hybrid")


def _dir_outline(state) -> tuple[str, str] | None:
    """大纲-主线：线索板最新登记线索 → 方向：XXX 指向下一处（只给方向不给节点）。"""
    board = state.get_data("clue", "board", {}) or {}
    if not board:
        return None
    latest = list(board.values())[-1]          # dict 保序：最后登记 = 最新线索
    name = str(latest.get("name") or "").strip()
    if not name:
        return None
    return f"方向：{name} 指向下一处", "clue_board"


def _dir_time(state) -> tuple[str, str] | None:
    """时间导向：时钟到今天剩余时段 → 方向：距离某件事发生还有 N 时段（不给是什么事）。
    无时钟数据（time_flow 禁用/旧档异常）→ None（数据不足不硬编，不虚构方向）。"""
    now = state.get_data("clock", "now", None) or {}
    if not now.get("slot"):
        return None
    slots = TUNABLE["time_flow"]["slots"]
    idx = slots.index(now["slot"]) if now["slot"] in slots else 0
    n = max(1, len(slots) - idx)
    return f"方向：距离某件事发生还有 {n} 时段", "clock"


def _dir_goal(state) -> tuple[str, str] | None:
    """目标导向：core_goal（剧情构想升格）→ 方向：目标在 X，玩家尚未靠近（不说怎么达成）。"""
    cg = state.get_data("world_foundation", "core_goal", None) or {}
    desc = str(cg.get("desc") or "").strip()
    if not desc:
        return None
    cap = int(TUNABLE["gravity_reader"]["goal_desc_chars"])
    short = desc[:cap] + ("…" if len(desc) > cap else "")
    return f"方向：目标在「{short}」，玩家尚未靠近", "core_goal"


_BUILDERS = {"outline": _dir_outline, "time": _dir_time, "goal": _dir_goal}


def read_gravity(module_config: dict, state) -> dict:
    """按构造类型分流读链，合成方向描述。

    module_config: 地基 module_config 投影（预留链配置位，当前透传不消费）；
    state: StateStore（唯一读取通道；旧档无 gravity_source 时默认 hybrid——不报错）。
    返回 gravity_source 结构 {type, direction, source_module, updated_round}；
    direction 为空 = 本轮无可用方向（数据不足不硬编，调用方不注入引力段）。
    """
    src = state.get_data("world_foundation", "gravity_source", None) or {}
    gtype = src.get("type") if src.get("type") in VALID_TYPES else "hybrid"
    max_dirs = int(TUNABLE["gravity_reader"]["hybrid_max_dirs"]) if gtype == "hybrid" else 1
    lines: list[str] = []
    mods: list[str] = []
    for key in ("outline", "time", "goal"):
        if gtype not in (key, "hybrid"):
            continue
        got = _BUILDERS[key](state)
        if got:
            lines.append(got[0])
            mods.append(got[1])
        if len(lines) >= max_dirs:
            break
    return {"type": gtype, "direction": "；".join(lines),
            "source_module": "+".join(mods), "updated_round": state.get_round()}
