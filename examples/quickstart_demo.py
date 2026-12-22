# -*- coding: utf-8 -*-
"""10 分钟一键试玩（CLI）——不需要 API Key。

做什么：
  · 预建角色「林远」（27 岁，记者；属性/技能固定，不随机）；
  · 载入 scenarios/short_demo.json（灰港灯塔短模组）；
  · 用 Mock 叙事后端跑开场 + 3 个玩家回合，逐轮打印叙事与检定结果。

运行（Windows）：
    start_demo.bat
或：
    python -B examples/quickstart_demo.py

设计边界：
  · 只调用引擎公开接口（build_coc_engine / new_game / process_round / gateway）；
  · 不改引擎、规则、UI 或默认值；演示进程内固定 ENGINE_MOCK=1；
  · 存档写入临时目录，退出即清理；观测落盘在演示进程内关闭（不污染源码树）。

「预建角色 + 载入 short_demo + Mock 跑 3 轮 + 打印每轮叙事/检定」。
"""
from __future__ import annotations

import asyncio
import os
import sys
import tempfile
from pathlib import Path

# ---- 固定 Mock：必须在 import config / engine 之前设置（config 在导入期读环境） ----
os.environ["ENGINE_MOCK"] = "1"

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

# ---- 让中文在 Windows 控制台/重定向下都按 UTF-8 输出（只影响本进程） ----
for _stream in (sys.stdout, sys.stderr):
    try:
        _stream.reconfigure(encoding="utf-8", errors="replace")  # type: ignore[attr-defined]
    except Exception:
        pass

from config import ERROR_HINTS  # noqa: E402
from engine.llm_client import LLMClient  # noqa: E402
from coc import coc_mock  # noqa: E402
from coc.assembly import build_coc_engine  # noqa: E402
from coc.module_registry import MODULE_CLASSES  # noqa: E402

SCENARIO_PATH = ROOT / "scenarios" / "short_demo.json"

# ---- 预建角色：固定属性 / 技能（不是掷骰结果） ----
# 属性口径同 rules/coc.json（STR/CON/SIZ/DEX/APP/INT/POW/EDU/LUK，15–90）。
ATTRIBUTES = {
    "STR": 45, "CON": 50, "SIZ": 55, "DEX": 60, "APP": 55,
    "INT": 70, "POW": 50, "EDU": 75, "LUK": 50,
}

# 在规则默认技能表上固定加点（不随机分配）。
SKILL_ADDS = {
    "侦查": 50, "图书馆使用": 50, "心理学": 50, "聆听": 50, "说服": 40,
}

ROUNDS = [
    ("我推开虚掩的门，仔细调查灯塔值班室。", "侦查"),
    ("我屏住呼吸，试试运气，摸向灯室的开关。", "幸运"),
    ("我用力掰开楼梯下那只锈死的铁柜。", "力量"),
]


def build_character(engine) -> dict:
    """固定角色卡输入（属性/技能不掷骰）。"""
    defaults = engine.rules.cfg["skills"]["defaults"]
    skills = {**defaults, **SKILL_ADDS}
    return {
        "name": "林远",
        "age": 27,
        "gender": "男",
        "bg": "《灰港信使报》记者；叔父在灯塔停用后失踪，他带着一封迟到十一天的信来到灰港。",
        "attributes": dict(ATTRIBUTES),
        "skills": skills,
        "occupation_skills": ["侦查", "图书馆使用", "心理学", "聆听"],
        "possessions": ["手电筒", "笔记本", "钢笔"],
        "traits": ["追问到底", "对海腥味敏感"],
    }


def pc_core(engine) -> dict:
    for ent in engine.state.list_entities():
        if ent.get("type") == "pc":
            return ent["data"].get("core", {})
    return {}


def render_state(engine) -> str:
    core = pc_core(engine)
    return "HP %s/%s｜SAN %s/%s｜状态 %s" % (
        core.get("hp"), core.get("hp_max"),
        core.get("san"), core.get("san_max"), core.get("status"))


async def run_round(engine, sid: str, label: str, player_input: str,
                    expected_skill: str, engine_input: str | None = None) -> bool:
    """跑一轮：打印本轮检定与叙事。返回 False 表示引擎报错。"""
    narrative: list[str] = []
    checks: list[dict] = []
    error = ""

    async for ev in engine.process_round(sid, engine_input or player_input):
        etype = ev.get("type")
        if etype == "delta":
            narrative.append(str(ev.get("text") or ""))
        elif etype == "replace":
            # 输出守卫可能整段替换/清空本轮文本；按最终到屏文本为准。
            text = str(ev.get("text") or "")
            narrative = [text] if text else []
        elif etype == "tool":
            if ev.get("name") == "coc__check":
                result = ev.get("result") or {}
                if isinstance(result, dict) and "success_level" in result:
                    checks.append(result)
        elif etype == "error":
            error = str(ev.get("message") or "未知错误")

    print("")
    print("── %s ──" % label)
    print("玩家：%s" % player_input)

    if checks:
        for c in checks:
            kind = c.get("skill_type") or "技能"
            print("检定：%s（%s %s）｜d100 = %s → %s" % (
                c.get("skill"), kind, c.get("skill_value"),
                c.get("roll"), c.get("success_level")))
    else:
        print("检定：（本轮无检定）")

    text = "".join(narrative).strip()
    print("叙事：")
    print(text if text else "（本轮没有可显示的叙事）")
    print("状态：%s" % render_state(engine))

    if expected_skill and checks:
        got = checks[0].get("skill")
        if got != expected_skill:
            print("提示：Mock 本轮检定对象为「%s」（预期「%s」）；以引擎实际结果为准。" % (
                got, expected_skill))

    if error:
        print("错误：%s" % error)
        return False
    return True


async def main() -> int:
    print("=" * 66)
    print("深庭 · COC 一键试玩（Mock，不需要 API Key）")
    print("=" * 66)

    # 演示进程内关闭观测落盘：不在源码树里留 logs/observability 产物。
    # 只改本进程的 TUNABLE 副本，不改引擎默认值。
    try:
        import config
        config.TUNABLE["observability"]["enabled"] = False
    except Exception:
        pass

    if not SCENARIO_PATH.is_file():
        print("找不到短模组：%s" % SCENARIO_PATH)
        return 1

    with tempfile.TemporaryDirectory(prefix="shenting-demo-") as saves_dir:
        engine = build_coc_engine(
            llm=LLMClient(mock_backend=coc_mock.mock_stream,
                          error_hints=ERROR_HINTS),
            saves_dir=saves_dir,
        )
        for cls in MODULE_CLASSES:
            mod = cls()
            mod.default_enabled = True
            engine.register_module(mod)

        n_modules = len(engine.bus.all_modules())
        print("模块：%d" % n_modules)
        if n_modules != 26:
            print("提示：本次装配模块数为 %d（发布版预期 26）；继续试玩。" % n_modules)

        parser = engine.get_module("module_config_parser")
        parser.load_config(str(SCENARIO_PATH))
        cfg = parser.get_base_config()
        print("")
        print("短模组：%s" % cfg.get("name", ""))
        print("基调：%s｜年代：%s｜地点：%s" % (
            cfg.get("tone", ""), cfg.get("era", ""), cfg.get("region", "")))
        print("世界：%s" % cfg.get("world_setting", ""))

        character = build_character(engine)
        sid = engine.new_game(character)
        core = pc_core(engine)
        print("")
        print("角色：林远（27，男，记者）")
        print("属性：%s" % " ".join("%s=%s" % (k, v) for k, v in ATTRIBUTES.items()))
        print("技能：%s" % "、".join("%s %s" % (k, v) for k, v in SKILL_ADDS.items()))
        print("状态：HP %s/%s｜SAN %s/%s" % (
            core.get("hp"), core.get("hp_max"), core.get("san"), core.get("san_max")))
        print("会话：%s" % sid)

        ok = True
        # 开场：__START__ 只负责给场景，不计入 3 个玩家回合。
        ok = await run_round(engine, sid, "开场（__START__）", "（引擎开场）", "",
                             engine_input="__START__") and ok

        for i, (player_input, skill) in enumerate(ROUNDS, 1):
            label = "第 %d 轮" % i
            ok = await run_round(engine, sid, label, player_input, skill) and ok

    print("")
    if ok:
        print("试玩完成：开场 + 3 轮全部跑通（Mock）。")
        print("下一步：docs/DEMO.md；想接真实模型就设 DEEPSEEK_API_KEY 后运行 python main.py。")
        return 0
    print("试玩中断：有回合返回错误，详见上方输出。")
    return 1


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
