# -*- coding: utf-8 -*-
"""旧话原文保真测试。


覆盖
----
1. 上限常量：MAX_NARRATIVE_CHARS=1000 / MAX_ENTRY_CHARS=400 /
   MAX_BRIEF_CHARS=200（仍留上限保护）；
2. 完整旧话：老周旧话正文（含原 180 字截断点之后的原文）原样进入注入文本；
3. 只注目标实体：不混入其他实体的核心/条目/位置/内容/旧话；
4. 上限：仅在超过新上限时截断（1000/400/200 边界，含末尾“…”）；
5. 不写状态：装配与注入 helper 前后 state 快照一致。

运行：``python -X utf8 -B tests/test_entity_context_quote.py``
（必须 ``-B``：目标树不允许生成 ``__pycache__``/``*.pyc``。）

宪法依据
--------
· 分工原则：测试只验客观是否（原文在/截断只在超限/只注目标/不写）；
· AI 判断权保留：程序只摆原文，不判断/不改写；
· 有序度：仍留上限，不无限膨胀上下文；
· 完成 = 物理闭环：以注入文本与 state 快照证伪。
"""
from __future__ import annotations

import json
import os
import sys
from pathlib import Path

sys.dont_write_bytecode = True

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from coc import entity_context as ec  # noqa: E402
from coc import narrative_log  # noqa: E402
from coc import npc_pool  # noqa: E402
from engine.context_assembler import ContextAssembler  # noqa: E402
from engine.state_store import StateStore  # noqa: E402
import engine.game_loop as game_loop  # noqa: E402

RESULTS: list[tuple[str, bool, str]] = []
ENV = game_loop.ENTITY_CONTEXT_ENV

# 恰在“谁家的屋子，进出…”处截断，之后的原文从未到达 KP）。
OLD_ZHOU_QUOTE = (
    "你从走廊尽头的后门出来，石阶冰得踩脚。后院比你想象的小。靠墙的柴房"
    "被街角一盏灯照了个边，门半掩着，里面堆着的木柴轮廓黑黢黢的。老周已经"
    "走到院门口了，提着一盏马灯，灯光在他裤腿上晃。你抢先几步把这个口子"
    "封住。 他停下。灯升高了些，光照在你的脸上。他看了你一会儿，眼神在"
    "灯光外边沉下去。 “留句话。”他重复了一遍，嗓音更哑了，像是长久没说过"
    "话，“谁家的屋子，进出都是债。……我刚才在这院子里转了半圈，火让我"
    "想起了很多事。话留着也没用——木柴的味儿不一样了，这院子就不是它的"
    "院子了。” 他把灯换到左手，右手在围裙上蹭了蹭，空着，什么也没递出来。"
)


def check(name: str, ok: bool, detail: str = "") -> None:
    RESULTS.append((name, bool(ok), detail))
    print(f"  [{'PASS' if ok else 'FAIL'}] {name}"
          + (f" | {detail}" if detail else ""))


class Switch:
    def __init__(self, value: str | None, env: str = ENV) -> None:
        self.value = value
        self.env = env

    def __enter__(self):
        self.old = os.environ.get(self.env)
        if self.value is None:
            os.environ.pop(self.env, None)
        else:
            os.environ[self.env] = self.value
        return self

    def __exit__(self, *_exc):
        if self.old is None:
            os.environ.pop(self.env, None)
        else:
            os.environ[self.env] = self.old
        return False


class Trace:
    def __init__(self) -> None:
        self.calls: list[tuple[str, str, str]] = []

    def __call__(self, source: str, kind: str, content: str) -> None:
        self.calls.append((str(source), str(kind), str(content)))


def _snapshot(state) -> str:
    return json.dumps(state.snapshot(), ensure_ascii=False, sort_keys=True,
                      default=str)


def _register_types(state) -> None:
    for name in ("entity_entry", "npc_location", "extraction", "narrative_log"):
        state.register_type(name, version=1, description=name)


def _entry(eid: str, n: int, kind: str, content: str, rnd: int = 1) -> dict:
    return {"entry_id": f"{eid}_e{n}", "kind": kind, "content": content,
            "quote": "", "source": "test", "round": rnd,
            "valid_from": rnd, "valid_to": 0, "superseded_by": "",
            "story_time": {}, "source_type": ""}


def _fixture(body: str = OLD_ZHOU_QUOTE, entities=()):
    """老周 + 老陈 的客观状态夹具；旧话按真实前情形态（R1 entities=[]）。"""
    state = StateStore()
    _register_types(state)
    zhou = state.create_entity(
        "npc", {"core": {"name": "老周", "brief": "码头看守",
                         "aliases": ["周师傅"]}}, source="test")
    chen = state.create_entity(
        "npc", {"core": {"name": "老陈", "brief": "账房先生"}}, source="test")
    state.set_data("entity_entry", zhou, {"entries": [
        _entry(zhou, 1, "identity", "老周是码头看守", rnd=1),
    ]}, source="test")
    state.set_data("entity_entry", chen, {"entries": [
        _entry(chen, 1, "identity", "老陈在账房管账", rnd=1),
    ]}, source="test")
    state.set_data("npc_location", "locations", {
        zhou: {"npc_id": zhou, "status": "unknown",
               "last_known_place": "去向不明", "last_updated_round": 2},
    }, source="test")
    state.set_data("extraction", "contents", {
        "c1": {"content_id": "c1", "entity_id": zhou, "entity_name": "老周",
               "content_type": "clue", "content_data": "密码是灯塔",
               "discovered_round": 2},
    }, source="test")
    narrative_log.append_round(state, 1, body, entity_names=list(entities))
    npc_pool.save_card(state, {
        "card_id": "inner_01", "depth": "ordinary",
        "inner": {"history": "码头守夜人", "fears": [], "habits": [],
                  "voice": "少言。", "contradiction": ""},
        "secret": None,
    })
    npc_pool.save_card(state, {
        "card_id": "inner_02", "depth": "ordinary",
        "inner": {"history": "账房学徒出身", "fears": [], "habits": [],
                  "voice": "语慢。", "contradiction": ""},
        "secret": None,
    })
    npc_pool.bind_pool_card(state, zhou, "inner_01")
    npc_pool.bind_pool_card(state, chen, "inner_02")
    return state, {"zhou": zhou, "chen": chen}


def test_limits() -> None:
    print("-- 上限常量 --")
    check("MAX_NARRATIVE_CHARS = 1000", ec.MAX_NARRATIVE_CHARS == 1000,
          str(ec.MAX_NARRATIVE_CHARS))
    check("MAX_ENTRY_CHARS = 400", ec.MAX_ENTRY_CHARS == 400,
          str(ec.MAX_ENTRY_CHARS))
    check("MAX_BRIEF_CHARS = 200", ec.MAX_BRIEF_CHARS == 200,
          str(ec.MAX_BRIEF_CHARS))
    check("上限保护仍在（>0 且有限）",
          all(0 < v < 10 ** 6 for v in (ec.MAX_NARRATIVE_CHARS,
                                        ec.MAX_ENTRY_CHARS,
                                        ec.MAX_BRIEF_CHARS)))


def test_full_quote() -> None:
    print("-- 完整旧话 --")
    check("老周旧话原文 > 旧上限 180（夹具有效）",
          len(OLD_ZHOU_QUOTE) > 180 and len(OLD_ZHOU_QUOTE) < 1000,
          f"len={len(OLD_ZHOU_QUOTE)}")
    state, ids = _fixture()
    text = ec.assemble_entity_context(state, [ids["zhou"]])
    check("注入含旧话（叙事段原文）", OLD_ZHOU_QUOTE in text,
          f"injected_len={len(text)}")
    check("注入旧话正文 = 状态原文（逐字、无截断）",
          OLD_ZHOU_QUOTE in text,
          f"injected_len={len(text)} orig_len={len(OLD_ZHOU_QUOTE)}")
    check("旧 180 字截断点之后的原文进入注入文本",
          "进出都是债" in text and "木柴的味儿不一样了" in text
          and "这院子就不是它的院子了" in text, text[-60:])
    check("完整旧话不含截断省略号尾",
          not text.rstrip().endswith("…"), text[-10:])

    # 真实前情形态：entities=[]，靠正文子串命中老周
    state2, ids2 = _fixture(entities=())
    text2 = ec.assemble_entity_context(state2, [ids2["zhou"]])
    check("entities=[] 时正文命中老周仍注入完整原文",
          OLD_ZHOU_QUOTE in text2, "")


def test_only_target() -> None:
    print("-- 只注目标 --")
    state, ids = _fixture()
    text = ec.assemble_entity_context(state, [ids["zhou"]])
    check("只含老周实体人设（无数据块符号）",
          "■" not in text and text.startswith("老周，码头看守，也叫周师傅。"),
          repr(text[:60]))
    check("其他实体核心/条目/位置/内容/旧话不混入",
          all(x not in text for x in ("老陈", "账房", "老陈在账房管账")),
          text)
    state3, ids3 = _fixture()
    narrative_log.append_round(
        state3, 2, "老陈独自离开", entity_names=["老陈"])
    text3 = ec.assemble_entity_context(state3, [ids3["zhou"]])
    check("旧话只取直接提及老周的那条（老陈旧话不入）",
          "老陈独自离开" not in text3 and OLD_ZHOU_QUOTE in text3, "")


def test_clip_boundaries() -> None:
    print("-- 上限边界 --")
    # 旧话：恰好 1000 不截断；1001 截断为 999 + “…”（总长 1000）。
    # narrative_log 落库上限 800，故直接写一条超长记录模拟旧档，验本模块上限。
    state, ids = _fixture()
    body_1000 = "老周" + "甲" * 998
    state.set_data("narrative_log", "1", {
        "round": 1, "body": body_1000, "entities": ["老周"],
        "chars": len(body_1000)}, source="test")
    text = ec.assemble_entity_context(state, [ids["zhou"]])
    check("旧话恰好 1000 字：完整、无截断",
          body_1000 in text and not text.rstrip().endswith("…"),
          f"len={len(text)}")

    body_1001 = "老周" + "乙" * 999
    state2, ids2 = _fixture()
    state2.set_data("narrative_log", "1", {
        "round": 1, "body": body_1001, "entities": ["老周"],
        "chars": len(body_1001)}, source="test")
    text2 = ec.assemble_entity_context(state2, [ids2["zhou"]])
    clipped = body_1001[:999] + "…"
    check("旧话 1001 字：截断为 1000（999+…）",
          clipped in text2 and body_1001 not in text2,
          f"len={len(text2)} tail={text2[-3:]}")

    # 条目 400 边界
    s3 = StateStore()
    _register_types(s3)
    eid = s3.create_entity("npc", {"core": {"name": "钱五"}}, source="test")
    npc_pool.save_card(s3, {
        "card_id": "inner_wu", "depth": "ordinary",
        "inner": {"history": "渡口船工", "fears": [], "habits": [],
                  "voice": "少言。", "contradiction": ""},
        "secret": None,
    })
    npc_pool.bind_pool_card(s3, eid, "inner_wu")
    s3.set_data("entity_entry", eid, {"entries": [
        _entry(eid, 1, "event", "丙" * 400, rnd=1),
        _entry(eid, 2, "event", "丁" * 401, rnd=2),
    ]}, source="test")
    big = ec.assemble_entity_context(s3, [eid])
    check("条目 400 字完整、401 字截断为 400（399+…）",
          "丙" * 400 in big and "丁" * 399 + "…" in big
          and "丁" * 400 not in big,
          f"len={len(big)}")

    # 简述 200 边界
    s4 = StateStore()
    _register_types(s4)
    long_brief = "戊" * 401
    e4 = s4.create_entity("npc", {"core": {"name": "孙六",
                                           "brief": long_brief}}, source="test")
    npc_pool.save_card(s4, {
        "card_id": "inner_sun", "depth": "ordinary",
        "inner": {"history": "夜班守门人", "fears": [], "habits": [],
                  "voice": "少言。", "contradiction": ""},
        "secret": None,
    })
    npc_pool.bind_pool_card(s4, e4, "inner_sun")
    b4 = ec.assemble_entity_context(s4, [e4])
    check("简述 401 字：截断为 200（199+…）",
          "戊" * 199 + "…" in b4 and "戊" * 200 not in b4,
          f"len={len(b4)}")


def test_no_write() -> None:
    print("-- 不写状态 --")
    state, ids = _fixture()
    before = _snapshot(state)
    _ = ec.assemble_entity_context(state, [ids["zhou"]])
    check("装配前后 state 快照一致", _snapshot(state) == before,
          "state mutated")

    assembler = ContextAssembler()
    trace = Trace()
    with Switch(None):
        out = game_loop._maybe_inject_entity_context(
            state, "老周走之前说了什么？", 3, assembler=assembler,
            trace=trace)
    layer = "\n".join(e.get("content", "")
                      for e in assembler._layers["state"])
    check("helper 缺省开：完整旧话进入 state 注入层",
          OLD_ZHOU_QUOTE in out and OLD_ZHOU_QUOTE in layer,
          f"out_len={len(out)} layer_len={len(layer)}")
    check("注入 helper 前后 state 快照一致",
          _snapshot(state) == before, "state mutated")


def main() -> int:
    print("旧话原文保真：")
    test_limits()
    test_full_quote()
    test_only_target()
    test_clip_boundaries()
    test_no_write()

    passed = sum(1 for _, ok, _ in RESULTS if ok)
    total = len(RESULTS)
    print(f"结果：{passed}/{total} 通过")
    return 0 if passed == total else 1


if __name__ == "__main__":
    sys.exit(main())
