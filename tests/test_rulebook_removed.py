# -*- coding: utf-8 -*-
"""删除规则书注入测试
=========================================


覆盖
----
1. ``engine/game_loop.py`` 不再注入 ``coc_rules.txt``（静态层注入调用已删）；
2. 运行时 ``prompts/coc_rules.txt`` 已移除（回滚点保留副本）；
3. IC 轮 KP prompt 静态层不再含规则书标记（【COC 规则专属规则】）；
4. 其余关键提示仍在：kp_general 身份/世界物理/判断尺度/语感示例、玩家角色卡；
5. 组装后的 system 消息同样不含规则书、仍含 kp_general。

运行：``python -X utf8 -B tests/test_rulebook_removed.py``
（必须 ``-B``：目标树不允许生成 ``__pycache__``/``*.pyc``。）

宪法依据
--------
· 剃刀原理：规则书注入成本确定、收益不定，用户裁定删除，由 LLM 先验替代。
· 分工原则：只删静态注入，不改 HP/SAN/MP/物品路径与叙事分工。
· 开关法：删除本测试即退场；不新增生产开关/配置/模块。
· 完成 = 物理闭环：以真实构建的 KP prompt 内容证伪，不信任单端调用。
· 范围纪律：只测提示词注入面；不实现 SAN 疯狂/先攻、不改其他提示词。
"""
from __future__ import annotations

import sys
import tempfile
from pathlib import Path

sys.dont_write_bytecode = True

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from config import ERROR_HINTS  # noqa: E402
from engine.llm_client import LLMClient  # noqa: E402
from coc import coc_mock  # noqa: E402
from coc.assembly import build_coc_engine  # noqa: E402

RESULTS: list[tuple[str, bool, str]] = []
GAME_LOOP_FILE = ROOT / "engine" / "game_loop.py"
RULES_PROMPT = ROOT / "prompts" / "coc_rules.txt"
RULEBOOK_MARKER = "【COC 规则专属规则】"
KP_MARKERS = ("我是一位经验丰富的守秘人（KP）", "【世界物理】",
              "【判断尺度】", "【语感示例】")


def check(name: str, ok: bool, detail: str = "") -> None:
    RESULTS.append((name, bool(ok), detail))
    if ok:
        print(f"  [PASS] {name}")
    else:
        print(f"  [FAIL] {name}" + (f" | {detail}" if detail else ""))


def _build_messages() -> tuple[str, str]:
    """临时目录起引擎、建局，返回 (静态层注入快照文本, assemble 后 system 文本)。"""
    with tempfile.TemporaryDirectory(prefix="rulebook-removed-",
                                     ignore_cleanup_errors=True) as tmp:
        engine = build_coc_engine(
            llm=LLMClient(mock_backend=coc_mock.mock_stream,
                          error_hints=ERROR_HINTS),
            saves_dir=tmp,
        )
        stats = engine.rules.roll_stats()
        sid = engine.new_game({
            "name": "林远", "age": 27, "gender": "男",
            "bg": "来查访叔父死因的记者",
            "attributes": stats["attributes"],
            "skills": {**engine.rules.cfg["skills"]["defaults"],
                       "侦查": 50, "聆听": 50},
        })
        assert sid, "new_game 未返回 session id"
        rows = engine._build_round_messages(is_ooc=False, round_no=1,
                                            player_input="")
        static_text = "\n".join(
            str(r.get("content") or "") for r in rows)
        messages = engine.assembler.assemble([], "")
        system_text = "\n".join(
            str(m.get("content") or "") for m in messages
            if m.get("role") == "system")
        return static_text, system_text


def main() -> int:
    print("删除规则书注入：")

    source = GAME_LOOP_FILE.read_text(encoding="utf-8")
    check("game_loop.py 不再有 coc_rules.txt 的 load_prompt 注入调用",
          'load_prompt("coc_rules.txt")' not in source
          and "load_prompt('coc_rules.txt')" not in source,
          "仍发现 load_prompt coc_rules.txt 调用")
    check("prompts/coc_rules.txt 已从运行时移除（回滚点保留副本）",
          not RULES_PROMPT.exists(),
          f"仍存在：{RULES_PROMPT.name}")

    static_text, system_text = _build_messages()
    prompt_text = static_text + "\n" + system_text

    check(f"KP prompt 不含规则书标记（{RULEBOOK_MARKER}）",
          RULEBOOK_MARKER not in prompt_text,
          f"static_len={len(static_text)} system_len={len(system_text)}")
    check("规则书其他章节标题未回流入 prompt",
          "一、基本检定" not in prompt_text
          and "四、战斗速记" not in prompt_text,
          "发现规则书章节标题")
    for marker in KP_MARKERS:
        check(f"kp_general 关键提示仍在：{marker}",
              marker in prompt_text and marker in system_text,
              "marker 缺失")
    check("玩家角色卡仍在 KP prompt",
          "【玩家角色卡】" in static_text,
          "未注入玩家角色卡")

    passed = sum(1 for _, ok, _ in RESULTS if ok)
    total = len(RESULTS)
    print(f"结果：{passed}/{total} 通过")
    return 0 if passed == total else 1


if __name__ == "__main__":
    sys.exit(main())
