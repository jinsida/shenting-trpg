# -*- coding: utf-8 -*-
"""实体命名提示词纪律测试。

  1. kp_general.txt / kp_general_recheck.txt 的【实体命名】含用户新三条：
     自然短名 / 不用属性堆叠指代实体 / 不硬造复合名；
  2. kp_general.txt OOC 只保留“本通道不修改、不承诺任何世界事实。”，
     旧句“不进入 history”“不进入后台 AI”不出现；
  3. entity_scan.SCAN_SYSTEM 含 canonical 自然短名、描述性指代不提升
     preferred_name、描述性短语不硬作实体名；
  4. gen__register_entity 的 name/brief 说明含自然短名与描述分离；
  5. 程序不加字符串过滤：描述性短语原样解析、preferred_name 仍由 AI 标注。

运行：``python -X utf8 -B tests/test_prompt_entity_naming.py``

边界（不做）：不改程序命名；不加黑名单/字符串过滤；不强制改历史名字；
不改 fact/adjudication；不跑 50；不打包；不碰 8000。
"""
from __future__ import annotations

import json
import sys
from pathlib import Path
from types import SimpleNamespace

sys.dont_write_bytecode = True

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import config  # noqa: E402

# 观测埋点默认写 <tree>/logs/observability；测试只允许内存产物。
try:
    config.TUNABLE.setdefault("observability", {})["enabled"] = False
except Exception:      # noqa: BLE001 - 关不掉也不影响判定
    pass

from coc import entity_scan  # noqa: E402
from coc.structured_extraction import StructuredExtraction  # noqa: E402
from engine.state_store import StateStore  # noqa: E402

RESULTS: list[tuple[str, bool, str]] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    RESULTS.append((name, bool(ok), detail))
    print(f"  [{'PASS' if ok else 'FAIL'}] {name}"
          + (f" | {detail}" if detail else ""))


class _FakeAI:
    """只提供 register_tool；按名字收集 schema。"""

    def __init__(self) -> None:
        self.tools: dict[str, dict] = {}

    def register_tool(self, **kwargs) -> None:
        self.tools[kwargs["name"]] = kwargs


class _FakeBus:
    def trace(self, *_args, **_kwargs) -> None:
        pass


NAMING_LINES = (
    "命名具名实体（线索名等）时，名字用口语会说的自然短名：手电、骨头、土路。",
    "指代一个实体时，用正确的名称，不能用颜色、质地、形状、状态等属性堆叠去指代实体。",
    "不要硬造复合名，用准确、干净的名称叙述实体。",
)
OLD_OOC_LINES = ("不进入 history", "不进入后台 AI")


def _prompt_has_naming(text: str) -> bool:
    return "【实体命名】" in text and all(line in text for line in NAMING_LINES)


def _entity_naming_block(text: str) -> str:
    marker = "【实体命名】"
    if marker not in text:
        return ""
    return text.split(marker, 1)[1].split("\n\n", 1)[0].strip()


def main() -> int:
    print("实体命名提示词纪律：")

    # ---- 1. 两 prompt：实体命名新三条 + OOC 收口 ----
    general = (ROOT / "prompts" / "kp_general.txt").read_text(encoding="utf-8")
    recheck = (ROOT / "prompts" / "kp_general_recheck.txt").read_text(
        encoding="utf-8")
    for fname, prompt in (("kp_general.txt", general),
                          ("kp_general_recheck.txt", recheck)):
        check(f"{fname} 含实体命名新三条",
              _prompt_has_naming(prompt),
              "缺【实体命名】/自然短名/禁止属性堆叠/不硬造复合名 之一")
    check("kp_general_recheck 实体命名与 kp_general 一致",
          _entity_naming_block(recheck) == _entity_naming_block(general),
          "两份【实体命名】区块不一致")
    check("kp_general/kp_general_recheck OOC 旧句为 0",
          all(line not in general and line not in recheck
              for line in OLD_OOC_LINES),
          "仍出现 不进入 history / 不进入后台 AI")
    check("kp_general OOC 保留“本通道不修改、不承诺任何世界事实。”",
          "本通道不修改、不承诺任何世界事实。" in general,
          "OOC 新句缺失")

    # ---- 2. entity_scan SCAN_SYSTEM：canonical/描述/preferred_name ----
    scan = entity_scan.SCAN_SYSTEM
    check("SCAN_SYSTEM 含 canonical 只取自然短名",
          "canonical" in scan and "自然短名" in scan,
          "缺 canonical 自然短名规则")
    check("SCAN_SYSTEM 含描述性指代不提升 preferred_name",
          "preferred_name" in scan
          and "描述性指代不填 true" in scan
          and "保持 false" in scan,
          "缺 描述性指代 preferred_name 约束")
    check("SCAN_SYSTEM 含描述性短语不硬作实体名",
          "虫蜕状褐色小段" in scan
          and "不硬造复合名" in scan
          and "不当作具名实体" in scan,
          "缺 描述性短语不硬作实体名 规则")

    # 程序不加字符串过滤：描述性短语原样归一/解析，preferred_name 仍由 AI 标注。
    desc = "虫蜕状褐色小段"
    check("描述性短语不被程序过滤（normalize_mention 原样返回）",
          entity_scan.normalize_mention(desc) == desc,
          repr(entity_scan.normalize_mention(desc)))
    raw = json.dumps({"mentions": [
        {"text": desc, "kind": "item", "alias_of": "",
         "preferred_name": True},
    ]}, ensure_ascii=False)
    parsed, err = entity_scan.parse_mentions(raw)
    check("描述性短语不被程序丢弃（parse_mentions 保留 text/preferred_name）",
          not err and len(parsed) == 1
          and parsed[0].get("text") == desc
          and parsed[0].get("preferred_name") is True,
          f"err={err!r} parsed={parsed!r}")

    # ---- 3. gen__register_entity：name=自然短名，brief=描述 ----
    state = StateStore()
    ai = _FakeAI()
    ctx = SimpleNamespace(state=state, ai=ai, bus=_FakeBus())
    StructuredExtraction().on_register(ctx)
    tool = ai.tools.get("gen__register_entity") or {}
    props = ((tool.get("parameters") or {}).get("properties") or {})
    name_desc = str((props.get("name") or {}).get("description") or "")
    brief_desc = str((props.get("brief") or {}).get("description") or "")
    tool_desc = str(tool.get("description") or "")

    check("register_entity 工具说明含 name=自然短名 / 描述放 brief",
          "自然短名" in tool_desc and "brief" in tool_desc,
          tool_desc)
    check("register_entity.name 含自然短名且拒收堆叠描述",
          "自然短名" in name_desc
          and "虫蜕状褐色小段" in name_desc
          and "不是名字" in name_desc
          and "硬造复合名" in name_desc,
          name_desc)
    check("register_entity.brief 承载描述、不放进 name",
          "描述" in brief_desc and "不放进 name" in brief_desc,
          brief_desc)

    passed = sum(1 for _n, ok, _d in RESULTS if ok)
    total = len(RESULTS)
    print(f"\n实体命名提示词纪律 · {passed}/{total} 通过")
    if passed != total:
        for n, ok, d in RESULTS:
            if not ok:
                print(f"  FAIL: {n} | {d}")
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
