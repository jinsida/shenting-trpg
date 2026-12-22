# -*- coding: utf-8 -*-
"""Phase 8 · static 操作协议清理 + 检定交棒协议迁控制层。

覆盖本批不变量：
1. kp_general.txt / kp_general_recheck.txt 只留身份/文风/世界物理/叙事边界/
   OOC/必要判断尺度；不再出现完整工具清单、retired tool names、
   `//骰子给你` 操作细节、检定纪律/失败信息等操作段落；
2. 检定交棒协议（标记/停笔/失败信息纪律/不得自判成败）作为控制层常驻核心
   约束，仅非 OOC 轮注入；OOC 轮控制层无交棒协议；
3. 默认标记模式注入 `//骰子给你` 协议；回检模式注入自然交棒句协议；
4. dice_offer 标记解析与 check_trigger 主动检定触发保持可用（未改逻辑）；
5. 只读入口 gen__query_state 仍在 KP 菜单（由 schema/控制层承载），
   static 不再承载完整工具清单。

运行：``python -X utf8 -B tests/test_phase8_static_cleanup.py``
"""
from __future__ import annotations

import re
import sys
import tempfile
from pathlib import Path

sys.dont_write_bytecode = True

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import config  # noqa: E402

try:
    config.TUNABLE.setdefault("observability", {})["enabled"] = False
except Exception:      # noqa: BLE001 - 关不掉也不影响判定
    pass

from config import ERROR_HINTS  # noqa: E402
from engine import game_loop  # noqa: E402
from engine.llm_client import LLMClient  # noqa: E402
from coc import check_trigger as check_trigger_mod  # noqa: E402
from coc import coc_mock  # noqa: E402
from coc import dice_offer  # noqa: E402
from coc.assembly import build_coc_engine  # noqa: E402
from coc.module_registry import MODULE_CLASSES  # noqa: E402

RESULTS: list[tuple[str, bool, str]] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    RESULTS.append((name, bool(ok), detail))
    print(f"  [{'PASS' if ok else 'FAIL'}] {name}"
          + (f" | {detail}" if detail else ""))


def _tool_names(tools) -> list[str]:
    return [str(((t or {}).get("function") or {}).get("name") or "")
            for t in tools]


# ============================================================
# 1. static 清理：只留身份/文风/世界物理/叙事边界/OOC/判断尺度
# ============================================================
REMOVED_STATIC_MARKERS = (
    "【检定纪律】",
    "【规则与铁律】",
    "【规则与检定的铁律】",
    "【工具调用】",
    "【每轮流程】",
    "【交棒铁律】",
    "【等级叙事】",
    "//骰子给你",
    "停笔",
    "失败的信息纪律",
    "你无权决定任何检定的成功或失败",
    "gen__query_state",
)

KEPT_STATIC_MARKERS = {
    "kp_general.txt": (
        "我是一位经验丰富的守秘人（KP）",
        "【世界物理】",
        "【表达】",
        "【语感示例】",
        "【实体命名】",
        "【判断尺度】",
        "【OOC 通道】",
        "玩家没声明的行为，我不替他写",
    ),
    "kp_general_recheck.txt": (
        "我是一位经验丰富的守秘人（KP）",
        "【世界物理】",
        "【身份与表达】",
        "【语感示例】",
        "【第一设计原则：只预设状态，不预设剧情】",
        "【实体命名】",
        "【一致性纪律】",
        "【判断尺度】",
        "【场外发言】",
        "【被追问系统相关问题的标准应对】",
        "玩家没声明的行为，我不替他写",
    ),
}


def test_static_prompts() -> None:
    print("-- 1. static 只留身份/文风/世界物理/叙事边界/OOC/判断尺度 --")
    for fname, kept in KEPT_STATIC_MARKERS.items():
        prompt = (ROOT / "prompts" / fname).read_text(encoding="utf-8")
        present = [m for m in REMOVED_STATIC_MARKERS if m in prompt]
        check(f"{fname} 无操作段落/标记/工具清单",
              not present, f"present={present}")
        check(f"{fname} 无任何工具名前缀（gen__/trunk__/coc__）",
              re.search(r"(?:gen|trunk|coc)__[A-Za-z0-9_]+", prompt) is None,
              "tool name prefix found")
        missing = [m for m in kept if m not in prompt]
        check(f"{fname} 保留身份/文风/世界物理/叙事边界/OOC/判断尺度",
              not missing, f"missing={missing}")


# ============================================================
# 2. 控制层常驻交棒协议（仅非 OOC）
# ============================================================
def _build_engine(tmp_saves: str):
    config.COC_DICE_RECHECK = False
    config.COC_DICE_MARKER = True
    config.COC_DICE_PAUSE = True
    config.COC_STRICT_COMMIT = False
    engine = build_coc_engine(
        llm=LLMClient(mock_backend=coc_mock.mock_stream,
                      error_hints=ERROR_HINTS),
        saves_dir=tmp_saves,
    )
    for cls in MODULE_CLASSES:
        mod = cls()
        mod.default_enabled = True
        engine.register_module(mod)
    engine.get_module("module_config_parser").load_config()
    stats = engine.rules.roll_stats()
    sid = engine.new_game({
        "name": "林远", "age": 27, "gender": "男",
        "bg": "来查访叔父死因的记者",
        "attributes": stats["attributes"],
        "skills": {**engine.rules.cfg["skills"]["defaults"],
                   "侦查": 50, "聆听": 50},
    })
    assert sid, "new_game 未返回 session id"
    return engine


def _control_text(engine) -> str:
    return "\n".join(str(e.get("content") or "")
                     for e in engine.assembler._layers.get("control", []))


def _all_system_text(engine, history=None, player_input="") -> str:
    msgs = engine.assembler.assemble(list(history or []), player_input)
    return "\n".join(str(m.get("content") or "") for m in msgs
                     if m.get("role") == "system")


def test_control_layer_protocol() -> None:
    print("-- 2. 交棒协议常驻控制层（仅非 OOC） --")
    with tempfile.TemporaryDirectory(prefix="phase8-static-") as tmp:
        engine = _build_engine(tmp)
        menu = _tool_names(engine.kp_tools())
        check("只读入口 gen__query_state 仍在 KP 菜单（schema 承载）",
              "gen__query_state" in menu, f"menu={menu}")

        # IC 轮：控制层常驻协议。
        engine.assembler.reset_round()
        engine._build_round_messages(is_ooc=False, round_no=2,
                                     player_input="我推开门。")
        ctrl = _control_text(engine)
        check("IC 控制层注入【检定交棒协议】",
              "【检定交棒协议】" in ctrl, ctrl[:120])
        for needle in ("//骰子给你", "停笔", "失败的信息纪律",
                       "你无权决定任何检定的成功或失败"):
            check(f"IC 交棒协议含「{needle}」", needle in ctrl,
                  f"missing={needle}")
        static_text = "\n".join(
            str(e.get("content") or "")
            for e in engine.assembler._layers.get("static", []))
        check("IC static 层不含交棒标记/停笔/失败信息纪律",
              all(x not in static_text
                  for x in ("//骰子给你", "停笔", "失败的信息纪律")))
        system_text = _all_system_text(engine, [], "我推开门。")
        check("assembled system 含控制层交棒协议",
              "【检定交棒协议】" in system_text
              and "//骰子给你" in system_text)

        # OOC 轮：控制层不注入交棒协议。
        engine.assembler.reset_round()
        engine._build_round_messages(is_ooc=True, round_no=3,
                                     player_input="//这个技能怎么算？")
        ooc_ctrl = _control_text(engine)
        ooc_system = _all_system_text(engine, [], "//这个技能怎么算？")
        check("OOC 控制层不注入交棒协议",
              "【检定交棒协议】" not in ooc_ctrl
              and "//骰子给你" not in ooc_ctrl,
              f"ctrl={ooc_ctrl[:120]}")
        check("OOC assembled system 无交棒标记",
              "//骰子给你" not in ooc_system
              and "【检定交棒协议】" not in ooc_system)

        # 回检模式：控制协议切换为自然交棒句，仍只在非 OOC 注入。
        prev_recheck = config.COC_DICE_RECHECK
        prev_marker = config.COC_DICE_MARKER
        try:
            config.COC_DICE_RECHECK = True
            config.COC_DICE_MARKER = False
            proto = game_loop.check_handoff_protocol(engine._dice_offer)
            check("回检模式协议为自然交棒句（不需标记/停笔）",
                  "这里得你掷一下" in proto
                  and "//骰子给你" not in proto
                  and "不需要停笔" in proto,
                  proto[:160])
            engine.assembler.reset_round()
            engine._build_round_messages(is_ooc=False, round_no=4,
                                         player_input="我推开门。")
            check("回检模式 IC 控制层含自然交棒协议",
                  "【检定交棒协议】" in _control_text(engine)
                  and "这里得你掷一下" in _control_text(engine))
            engine.assembler.reset_round()
            engine._build_round_messages(is_ooc=True, round_no=5,
                                         player_input="//问规则")
            check("回检模式 OOC 控制层仍无交棒协议",
                  "【检定交棒协议】" not in _control_text(engine))
        finally:
            config.COC_DICE_RECHECK = prev_recheck
            config.COC_DICE_MARKER = prev_marker


# ============================================================
# 3. check 实际交棒功能保留（标记解析 / 触发判断未改）
# ============================================================
def test_handoff_capability_preserved() -> None:
    print("-- 3. check 交棒功能保留 --")
    hit = dice_offer.find_marker("门板凉。\n//骰子给你 聆听 常规")
    check("dice_offer 仍识别 //骰子给你 标记",
          bool(hit) and hit.get("ooc") is True, str(hit))

    class _FakeAI:
        def __init__(self) -> None:
            self.hidden: list[dict] = []

        def inject_hidden_instruction(self, text, priority=0, **kw) -> None:
            self.hidden.append({"text": str(text), "priority": priority})

    class _FakeCtx:
        def __init__(self) -> None:
            self.ai = _FakeAI()

    module = check_trigger_mod.CheckTrigger()
    ctx = _FakeCtx()
    module.on_player_input(ctx, "我要来个检定，看看这扇门后面有什么。")
    hidden = "\n".join(i["text"] for i in ctx.ai.hidden)
    check("check_trigger 玩家主动要求掷骰仍注入交棒提示",
          "【检定触发】" in hidden and "//骰子给你" in hidden,
          hidden[:200])
    check("check_trigger 主动要求识别标记仍置位",
          module.roll_request_hit is True, "roll_request_hit=False")


def main() -> int:
    print("Phase 8 static 操作协议清理：")
    test_static_prompts()
    test_control_layer_protocol()
    test_handoff_capability_preserved()
    passed = sum(1 for _n, ok, _d in RESULTS if ok)
    total = len(RESULTS)
    print(f"\nPhase 8 static 操作协议清理 · {passed}/{total} 通过")
    if passed != total:
        for n, ok, d in RESULTS:
            if not ok:
                print(f"  FAIL: {n} | {d}")
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
