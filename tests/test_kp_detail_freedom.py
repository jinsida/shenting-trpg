# -*- coding: utf-8 -*-
"""KP 细节自由测试。

  1. `kp_general.txt` 与 `kp_general_recheck.txt` 都含同一段【细节自由】，
     且只出现一次；
  2. 位置：general 在【世界物理】之后、【表达】之前；
     recheck 在【世界物理】之后、【身份与表达】之前；
  3. 保留“不违背已经发生的事实”，不把玩家 claim 拔高为事实；
  4. 新增段无工具清单/检定操作/退役工具名；
  5. 旧 static 清理不变量不退化（操作段落/标记/工具名仍被清掉，
     记忆自述/因果句/关键身份段仍在），只读化后新段仍在。

运行：``python -X utf8 -B tests/test_kp_detail_freedom.py``
"""
from __future__ import annotations

import re
import sys
from pathlib import Path

sys.dont_write_bytecode = True

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

DETAIL_HEADER = "【细节自由】"
DETAIL_BLOCK = (
    "【细节自由】\n"
    "玩家探究更深的细节时，我可以合理、通顺地补充尚未出现的内容，"
    "不因现有记录里没有就拒绝展开。\n"
    "补充内容必须像本来就在这个世界里，保持前后一致，"
    "不违背已经发生的事实。"
)
FACT_CLAUSE = "不违背已经发生的事实"
SECOND_LINE = (
    "补充内容必须像本来就在这个世界里，保持前后一致，"
    "不违背已经发生的事实。"
)

SELF_NARRATION = (
    "我的记忆有限，于是我会把过去的记录记在角色卡等册子上，"
    "需要调用时我会先去查找，明确未曾发生过的事件，物品我才会去创造。"
)
CAUSAL_SENTENCE = (
    "已登记的状态发生变化时，必须有原因和逻辑（A导致B）；"
    "不能无因跳变，也不能改写已发生的事。"
)

# 旧 static 清理测试（test_phase8_static_cleanup.py）的锚，不能被新段带回。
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

# 新增段本身不得引入工具/检定/系统内部/玩家 claim 为事实。
DETAIL_FORBIDDEN = (
    "工具",
    "检定",
    "骰子",
    "//",
    "gen__",
    "trunk__",
    "coc__",
    "claim",
    "系统",
    "登记",
)
CLAIM_FACT_PHRASES = (
    "玩家说的就是事实",
    "玩家的话视为事实",
    "玩家 claim 即事实",
    "把玩家的话当事实",
)

# 文件 → (世界物理后的下一段, 仍须保留的关键锚)
PROMPTS = {
    "kp_general.txt": (
        "【表达】",
        (
            "我是一位经验丰富的守秘人（KP）",
            "【世界物理】",
            "【表达】",
            "【语感示例】",
            "【实体命名】",
            "【判断尺度】",
            "【OOC 通道】",
            "玩家没声明的行为，我不替他写",
            "本通道不修改、不承诺任何世界事实。",
        ),
    ),
    "kp_general_recheck.txt": (
        "【身份与表达】",
        (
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
    ),
}

RESULTS: list[tuple[str, bool, str]] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    RESULTS.append((name, bool(ok), detail))
    if ok:
        print(f"  [PASS] {name}")
    else:
        print(f"  [FAIL] {name}" + (f" | {detail}" if detail else ""))


def _detail_section(text: str) -> str:
    """截取新增段正文（标题行到下一个空行/下一段标题之前）。"""
    start = text.find(DETAIL_HEADER)
    if start < 0:
        return ""
    rest = text[start:]
    lines = rest.splitlines()
    body: list[str] = []
    for i, line in enumerate(lines):
        if i > 0 and not line.strip():
            break
        body.append(line)
    return "\n".join(body)


def main() -> int:
    print("KP 细节自由：")
    texts: dict[str, str] = {}
    for name, (next_header, kept) in PROMPTS.items():
        text = (ROOT / "prompts" / name).read_text(encoding="utf-8")
        texts[name] = text

        check(f"{name} 含【细节自由】段",
              DETAIL_HEADER in text, "detail header missing")
        check(f"{name} 细节自由段逐字一致",
              DETAIL_BLOCK in text, "detail block mismatch")
        check(f"{name} 细节自由段只出现一次",
              text.count(DETAIL_HEADER) == 1
              and text.count(DETAIL_BLOCK) == 1,
              f"count={text.count(DETAIL_HEADER)}")
        check(f"{name} 保留「{FACT_CLAUSE}」",
              FACT_CLAUSE in text and SECOND_LINE in text,
              "fact clause missing")

        section = _detail_section(text)
        bad = [w for w in DETAIL_FORBIDDEN if w in section]
        check(f"{name} 新增段无工具/检定/系统内部/claim 词",
              not bad, f"found={bad}")
        bad_claim = [p for p in CLAIM_FACT_PHRASES if p in text]
        check(f"{name} 不把玩家话拔高为事实",
              not bad_claim, f"found={bad_claim}")

        # 位置：紧接【世界物理】段末（因果句之后）、下一段之前。
        i_world = text.find("【世界物理】")
        i_detail = text.find(DETAIL_HEADER)
        i_next = text.find(next_header)
        check(f"{name} 细节自由在【世界物理】之后",
              i_world >= 0 and i_detail > i_world,
              f"world={i_world} detail={i_detail}")
        check(f"{name} 细节自由在{next_header}之前",
              i_next >= 0 and 0 < i_detail < i_next,
              f"detail={i_detail} next={i_next}")
        check(f"{name} 细节自由紧随世界物理因果句（不破坏原段）",
              (CAUSAL_SENTENCE + "\n\n" + DETAIL_BLOCK) in text,
              "placement not after world-physics block")

        # 旧 static 清理不变量不退化。
        present = [m for m in REMOVED_STATIC_MARKERS if m in text]
        check(f"{name} 仍无操作段落/标记/工具清单",
              not present, f"present={present}")
        check(f"{name} 仍无任何工具名前缀（gen__/trunk__/coc__）",
              re.search(r"(?:gen|trunk|coc)__[A-Za-z0-9_]+", text) is None,
              "tool name prefix found")
        missing = [m for m in kept if m not in text]
        check(f"{name} 既有身份/文风/世界物理/判断尺度/OOC 锚仍在",
              not missing, f"missing={missing}")
        check(f"{name} 记忆自述与因果句仍相邻",
              (SELF_NARRATION + "\n" + CAUSAL_SENTENCE) in text,
              "self narration / causal adjacency broken")

    # 只读化是运行时生效路径之一：新段与原锚仍在。
    from coc.assembly import kp_readonly_prompt  # noqa: E402
    for name, text in texts.items():
        ro_text, _stats = kp_readonly_prompt(text)
        check(f"{name} 只读化后细节自由段仍在",
              DETAIL_BLOCK in ro_text,
              "detail block lost in readonly prompt")
        check(f"{name} 只读化后「{FACT_CLAUSE}」仍在",
              FACT_CLAUSE in ro_text,
              "fact clause lost in readonly prompt")
        check(f"{name} 只读化后仍无工具名前缀",
              re.search(r"(?:gen|trunk|coc)__[A-Za-z0-9_]+", ro_text) is None,
              "tool name prefix in readonly prompt")

    passed = sum(1 for _n, ok, _d in RESULTS if ok)
    total = len(RESULTS)
    print(f"结果：{passed}/{total} 通过")
    if passed != total:
        for n, ok, d in RESULTS:
            if not ok:
                print(f"  FAIL: {n} | {d}")
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
