# -*- coding: utf-8 -*-
"""实体叙事人设测试。


覆盖
----
1. 注入为叙事人设：身份/状态/位置/物品/旧事/旧话自然语言整合；
2. 无数据标签：不输出 [event]/[identity]/[location] 等标签、字段名、条目块；
3. 只目标实体：其他 NPC / 关联实体的核心/条目/位置/内容/旧话不混入；
4. 不新增事实：只拼接已登记记录，不编造；冲突以当前状态/active 为准；
5. 不写状态：装配与注入 helper 前后 state 快照一致；
6. 上限保留：旧话限 3 条、条目/内容仍受上限保护。

运行：``python -X utf8 -B tests/test_entity_persona.py``
（必须 ``-B``：目标树不允许生成 ``__pycache__``/``*.pyc``。）

宪法依据
--------
· 分工原则：程序只把已登记客观记录连成叙事人设，不新增事实、不判断剧情；
· AI 判断权保留：只摆出记录，不替 AI 判断相关性；
· 盲 AI 原则：KP 只看到叙事化人设，不看到数据标签/字段名/检索过程；
· 有序度：仍保留实体/条目/内容/旧话上限，坏档/无实体返回空；
· 完成 = 物理闭环：以注入层文本、无标签断言与 state 快照证伪。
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

# 数据层不应出现在 KP 面前的标记/字段名（约定 §一.1）
DATA_TAGS = (
    "[event]", "[identity]", "[location]", "[possession]", "[relation]",
    "[alias]", "■", "条目：", "位置：", "内容：", "概要：", "【实体上下文】",
    "【直接提及的旧话】", "（第", "unknown", "nearby", "npc",
)

OLD_QUOTE = (
    "你从走廊尽头的后门出来，石阶冰得踩脚。老周已经走到院门口了，"
    "提着一盏马灯，灯光在他裤腿上晃。“留句话。”他重复了一遍，"
    "嗓音更哑了，像是长久没说过话，“谁家的屋子，进出都是债。”"
)

CARD_ZHOU = {
    "card_id": "inner_01", "depth": "ordinary",
    "inner": {
        "history": "老周年轻时在码头守过夜",
        "fears": ["半夜的敲门声"],
        "habits": ["数铜板"],
        "voice": "话少，尾音拖得长。问到钱就绕开。",
        "contradiction": "嘴上说不在乎，手指一直绞着衣角",
    },
    "secret": {"content": "保险柜密码是三七二十一", "visibility": "hook",
               "hints": ["袖口有洗不掉的药味"], "stages": [],
               "reveal_state": ""},
}
CARD_CHEN = {
    "card_id": "inner_02", "depth": "ordinary",
    "inner": {
        "history": "老陈早年在当铺做过学徒",
        "fears": ["账目对不上"],
        "habits": ["按算珠"],
        "voice": "说话慢，先清一清嗓子。",
        "contradiction": "嘴上说不管闲事，账本却记得最细",
    },
    "secret": {"content": "不可见的陈氏底细", "visibility": "never",
               "hints": [], "stages": [], "reveal_state": ""},
}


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


def _entry(eid: str, n: int, kind: str, content: str, rnd: int = 1,
           valid_to: int = 0, superseded_by: str = "") -> dict:
    return {"entry_id": f"{eid}_e{n}", "kind": kind, "content": content,
            "quote": "", "source": "test", "round": rnd,
            "valid_from": rnd, "valid_to": valid_to,
            "superseded_by": superseded_by, "story_time": {},
            "source_type": ""}


def _fixture():
    """老周 + 老陈 + 灯塔 + 旧怀表；老周带 active/失效条目、位置、内容、旧话。"""
    state = StateStore()
    _register_types(state)
    zhou = state.create_entity(
        "npc", {"core": {"name": "老周", "brief": "码头看守",
                         "aliases": ["周师傅"]}}, source="test")
    chen = state.create_entity(
        "npc", {"core": {"name": "老陈", "brief": "账房先生"}}, source="test")
    tower = state.create_entity(
        "place", {"core": {"name": "灯塔", "brief": "海边灯塔"}}, source="test")
    watch = state.create_entity(
        "item", {"core": {"name": "旧怀表", "brief": "停在三点"}}, source="test")

    state.set_data("entity_entry", zhou, {"entries": [
        _entry(zhou, 1, "identity", "老周是码头看守", rnd=1),
        _entry(zhou, 2, "location", "老周在码头转悠", rnd=2),
        _entry(zhou, 3, "possession", "老周提着一盏马灯", rnd=3),
        _entry(zhou, 4, "event",
               "老周把马灯搁在地上，提起木柴挪了挪，然后走出院门。", rnd=4),
        _entry(zhou, 5, "identity", "老周曾是账房先生", rnd=1,
               valid_to=5, superseded_by=f"{zhou}_e1"),
    ]}, source="test")
    state.set_data("entity_entry", chen, {"entries": [
        _entry(chen, 1, "identity", "老陈在账房管账", rnd=1),
    ]}, source="test")
    state.set_data("entity_entry", tower, {"entries": [
        _entry(tower, 1, "identity", "灯塔看守是盲人", rnd=1),
    ]}, source="test")
    state.set_data("entity_entry", watch, {"entries": [
        _entry(watch, 1, "identity", "旧怀表停在三点", rnd=1),
    ]}, source="test")

    state.set_data("npc_location", "locations", {
        zhou: {"npc_id": zhou, "status": "unknown",
               "last_known_place": "去向不明", "last_updated_round": 5},
        chen: {"npc_id": chen, "status": "nearby",
               "last_known_place": "后院", "last_updated_round": 5},
    }, source="test")

    state.set_data("extraction", "contents", {
        "c1": {"content_id": "c1", "entity_id": zhou, "entity_name": "老周",
               "content_type": "clue", "content_data": "密码是灯塔",
               "discovered_round": 2},
        "c2": {"content_id": "c2", "entity_id": chen, "entity_name": "老陈",
               "content_type": "clue", "content_data": "账本藏在阁楼",
               "discovered_round": 3},
    }, source="test")

    for rnd, body, ents in (
        (1, OLD_QUOTE, []),
        (2, "老周说今晚有船", ["老周"]),
        (3, "老周去了灯塔", ["老周"]),
        (5, "老陈独自离开", ["老陈"]),
        (6, "灯塔里有一张旧地图", ["灯塔"]),
    ):
        narrative_log.append_round(state, rnd, body, entity_names=ents)

    npc_pool.save_card(state, CARD_ZHOU)
    npc_pool.save_card(state, CARD_CHEN)
    npc_pool.bind_pool_card(state, zhou, "inner_01")
    npc_pool.bind_pool_card(state, chen, "inner_02")

    return state, {"zhou": zhou, "chen": chen, "tower": tower,
                   "watch": watch}


def _layer_text(assembler, layer: str) -> str:
    return "\n".join(e.get("content", "") for e in assembler._layers[layer])


# ============================================================
# 1. 叙事人设 + 无数据标签
# ============================================================
def test_persona_and_no_tags() -> None:
    print("-- 叙事人设 / 无数据标签 --")
    state, ids = _fixture()
    text = ec.assemble_entity_context(state, [ids["zhou"]])

    check("人设非空且以老周身份叙述",
          isinstance(text, str) and text.startswith("老周，码头看守，也叫周师傅。"),
          repr(text[:80]))
    check("身份/别名自然语言整合",
          "码头看守" in text and "周师傅" in text, text[:120])
    check("状态/位置自然语言整合（当前状态优先）",
          "下落不明" in text and "去向不明" in text,
          text[:200])
    check("物品/旧事条目整合",
          all(x in text for x in ("老周是码头看守", "老周在码头转悠",
                                  "老周提着一盏马灯",
                                  "老周把马灯搁在地上，提起木柴挪了挪，然后走出院门。")),
          text[:300])
    check("直接内容整合（密码是灯塔）", "密码是灯塔" in text, text)
    check("旧话原文整合（含完整旧话）", OLD_QUOTE in text, text[-120:])

    hits = [tag for tag in DATA_TAGS if tag in text]
    check("无数据标签/字段名/条目块标记", hits == [], f"hits={hits}")
    check("无轮次标签/无 [kind] 行",
          "- [" not in text and "（第" not in text, text[:200])


# ============================================================
# 2. 只目标实体 / 不展开 2 跳
# ============================================================
def test_only_target() -> None:
    print("-- 只目标实体 --")
    state, ids = _fixture()
    text = ec.assemble_entity_context(state, [ids["zhou"]])
    check("其他 NPC 的核心/条目/位置/内容/旧话不混入",
          all(x not in text for x in ("老陈", "账房", "账房先生", "后院",
                                      "老陈在账房管账", "账本藏在阁楼",
                                      "老陈独自离开")),
          text)
    check("1 跳不 2 跳：关联实体灯塔/旧怀表条目不展开",
          all(x not in text for x in ("灯塔看守是盲人", "旧地图",
                                      "旧怀表", "停在三点")),
          text)
    text_chen = ec.assemble_entity_context(state, [ids["chen"]])
    check("选老陈时只含老陈、不含老周",
          "老陈" in text_chen and "老周" not in text_chen
          and "账本藏在阁楼" in text_chen,
          text_chen[:200])


# ============================================================
# 3. 不新增事实 / 冲突以当前状态为准
# ============================================================
def test_no_new_facts_and_conflict() -> None:
    print("-- 不新增事实 / 当前状态 --")
    state, ids = _fixture()
    text = ec.assemble_entity_context(state, [ids["zhou"]])
    check("失效/被取代条目不入（老周曾是账房先生）",
          "账房" not in text and "曾是" not in text, text)
    check("当前状态在文本中（unknown → 下落不明）",
          "下落不明" in text and "unknown" not in text, text[:160])

    # 去掉全部已登记事实与固定连接词后不应再有剩余内容
    source_chunks = [
        "码头看守", "周师傅", "老周是码头看守", "老周在码头转悠",
        "老周提着一盏马灯",
        "老周把马灯搁在地上，提起木柴挪了挪，然后走出院门",
        "密码是灯塔", OLD_QUOTE, "老周说今晚有船", "老周去了灯塔",
        "下落不明", "去向不明",
    ]
    residual = text.replace(npc_pool.play_brief(state, ids["zhou"]), "")
    for chunk in sorted(source_chunks, key=len, reverse=True):
        residual = residual.replace(chunk, "")
    for glue in ("老周", "也叫", "现在", "最后已知地点是", "（PC已知）",
                 "，", "。", "\n"):
        residual = residual.replace(glue, "")
    check("不新增事实：仅由已登记内容 + 固定连接词组成",
          residual.strip() == "", f"residual={residual!r}")


# ============================================================
# 4. 不写状态 / 注入助手 / 上限
# ============================================================
def test_no_write_and_helper() -> None:
    print("-- 不写状态 / 注入 / 上限 --")
    state, ids = _fixture()
    zhou = ids["zhou"]
    before = _snapshot(state)
    _ = ec.assemble_entity_context(state, [zhou])
    check("装配前后 state 快照一致", _snapshot(state) == before,
          "state mutated")

    assembler = ContextAssembler()
    trace = Trace()
    with Switch(None):
        out = game_loop._maybe_inject_entity_context(
            state, "老周在哪", 3, assembler=assembler, trace=trace)
    layer = _layer_text(assembler, "state")
    check("KP 收到的是叙事人设（state 注入层）",
          out != "" and "码头看守" in layer and "下落不明" in layer
          and OLD_QUOTE in layer, layer[:160])
    hits = [tag for tag in DATA_TAGS if tag in layer]
    check("注入层无数据标签/字段名", hits == [], f"hits={hits}")
    check("注入只含老周，不含老陈",
          "老陈" not in layer and "账房" not in layer, layer)
    check("注入 helper 前后 state 快照一致",
          _snapshot(state) == before, "state mutated")

    # 上限：再加一条旧话，仍只保留最近 3 条（R2/R3/R7，最早的旧话不入）
    narrative_log.append_round(state, 7, "老周回来了", entity_names=["老周"])
    limited = ec.assemble_entity_context(state, [zhou])
    check("旧话限 3 条：保留最近 3 条，最早的旧话不入",
          all(x in limited for x in ("老周说今晚有船", "老周去了灯塔",
                                     "老周回来了"))
          and OLD_QUOTE not in limited,
          limited[-160:])


def main() -> int:
    print("实体叙事人设：")
    test_persona_and_no_tags()
    test_only_target()
    test_no_new_facts_and_conflict()
    test_no_write_and_helper()

    passed = sum(1 for _, ok, _ in RESULTS if ok)
    total = len(RESULTS)
    print(f"结果：{passed}/{total} 通过")
    return 0 if passed == total else 1


if __name__ == "__main__":
    sys.exit(main())
