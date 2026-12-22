# -*- coding: utf-8 -*-
"""实体符号表层测试。


覆盖
----
1. build_table：按类别+名字建索引、占位符 NPC1/ITEM2/PLACE3 稳定顺序；
2. name_index：``(kind, normalized name) -> [ids]``，空白/引号归一；
3. 同名同类多实体：索引列候选、build_table candidates、translate_in 不猜；
4. 单字名可用（不靠动作前缀）；林(npc) 与 树林(place) 长名优先不冲突；
5. translate_in 只翻译唯一命中；translate_out 回译；来回一致；
6. translate_out 不误吃 NPC10 之类更长 token / 未知占位符原样；
7. 只读：调用前后 state 快照一致；空/坏输入不抛异常；
8. 稳定：重复 build_table 一致；后加实体不改旧占位符。

运行：``python -X utf8 -B tests/test_entity_symbols.py``
（必须 ``-B``：目标树不允许生成 ``__pycache__``/``*.pyc``。）

宪法依据
--------
· 分工原则：只验显示名 ↔ 内部 ID 的客观字面映射；
· AI 判断权保留：重名只给候选，不猜指代；
· 有序度：空输入/坏档原样返回，不抛异常；
· 剃刀原理：只验新增只读表层的最小契约，不接调用方；
· 完成 = 物理闭环：以 state 快照与往返翻译结果证伪。
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

sys.dont_write_bytecode = True

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from coc import entity_symbols as es  # noqa: E402
from engine.state_store import StateStore  # noqa: E402

RESULTS: list[tuple[str, bool, str]] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    RESULTS.append((name, bool(ok), detail))
    print(f"  [{'PASS' if ok else 'FAIL'}] {name}"
          + (f" | {detail}" if detail and not ok else ""))


def _snapshot(state) -> str:
    return json.dumps(state.snapshot(), ensure_ascii=False, sort_keys=True,
                      default=str)


def _fixture():
    """pc + NPC 林 + ITEM 黄铜钥匙 + PLACE 树林（按登记序）。"""
    state = StateStore()
    pc = state.create_entity("pc", {"core": {"name": "调查员"}}, source="test")
    lin = state.create_entity(
        "npc", {"core": {"name": "林", "brief": "账册上的姓"}}, source="test")
    key = state.create_entity(
        "item", {"core": {"name": "黄铜钥匙"}}, source="test")
    woods = state.create_entity(
        "place", {"core": {"name": "树林"}}, source="test")
    return state, {"pc": pc, "lin": lin, "key": key, "woods": woods}


def test_build_table() -> None:
    print("-- build_table：索引 + 稳定占位符 --")
    state, ids = _fixture()
    table = es.build_table(state)
    by_id = table["id_to_placeholder"]
    check("占位符按登记序全局编号：林=NPC1",
          by_id.get(ids["lin"]) == "NPC1", str(by_id))
    check("占位符：黄铜钥匙=ITEM2",
          by_id.get(ids["key"]) == "ITEM2", str(by_id))
    check("占位符：树林=PLACE3",
          by_id.get(ids["woods"]) == "PLACE3", str(by_id))
    check("pc 不进符号表",
          ids["pc"] not in by_id and ids["pc"] not in table["entries"],
          str(list(table["entries"])))
    check("placeholder_to_id 反向一致",
          table["placeholder_to_id"].get("NPC1") == ids["lin"]
          and table["placeholder_to_id"].get("ITEM2") == ids["key"]
          and table["placeholder_to_id"].get("PLACE3") == ids["woods"],
          str(table["placeholder_to_id"]))
    entry = table["entries"].get(ids["lin"]) or {}
    check("entry 字段齐：id/kind/name/normalized/placeholder",
          entry.get("id") == ids["lin"] and entry.get("kind") == "npc"
          and entry.get("name") == "林" and entry.get("normalized") == "林"
          and entry.get("placeholder") == "NPC1", str(entry))

    print("-- build_table：再构建一致 + 追加不改旧号 --")
    check("重复 build_table 结果一致",
          es.build_table(state) == table, "not stable")
    more = state.create_entity("item", {"core": {"name": "煤油灯"}},
                               source="test")
    table2 = es.build_table(state)
    check("后加实体取下一个号：煤油灯=ITEM4",
          table2["id_to_placeholder"].get(more) == "ITEM4",
          str(table2["id_to_placeholder"]))
    check("追加后旧占位符不变",
          all(table2["id_to_placeholder"].get(eid) == ph
              for eid, ph in by_id.items()),
          str(table2["id_to_placeholder"]))


def test_name_index() -> None:
    print("-- name_index：类别+归一名字 -> ids --")
    state, ids = _fixture()
    idx = es.name_index(state)
    check("NPC 林索引", idx.get(("npc", "林")) == [ids["lin"]], str(idx))
    check("ITEM 黄铜钥匙索引",
          idx.get(("item", "黄铜钥匙")) == [ids["key"]], str(idx))
    check("PLACE 树林索引",
          idx.get(("place", "树林")) == [ids["woods"]], str(idx))
    check("不同类别不同键",
          ("npc", "树林") not in idx and ("place", "林") not in idx,
          str(list(idx)))

    spaced = state.create_entity(
        "npc", {"core": {"name": "「老 周」"}}, source="test")
    idx2 = es.name_index(state)
    check("名字归一：去空白+剥引号 -> 老周",
          idx2.get(("npc", "老周")) == [spaced], str(idx2))


def test_same_name_candidates() -> None:
    print("-- 同名同类多实体：候选、不猜 --")
    state = StateStore()
    a = state.create_entity("npc", {"core": {"name": "张三"}}, source="test")
    b = state.create_entity("npc", {"core": {"name": "张三"}}, source="test")
    idx = es.name_index(state)
    check("同类重名索引列全部候选",
          idx.get(("npc", "张三")) == [a, b], str(idx))
    table = es.build_table(state)
    check("candidates 记录重名候选",
          table["candidates"].get(("npc", "张三")) == [a, b],
          str(table["candidates"]))
    check("重名实体仍各有独立占位符",
          table["id_to_placeholder"] == {a: "NPC1", b: "NPC2"},
          str(table["id_to_placeholder"]))
    text = "张三走了过来"
    check("translate_in 对重名不猜、保留原文",
          es.translate_in(text, state) == text,
          es.translate_in(text, state))
    check("translate_out 两个占位符都可回译",
          es.translate_out("NPC1和NPC2", state) == "张三和张三",
          es.translate_out("NPC1和NPC2", state))

    print("-- 跨类重名：同样不猜 --")
    s2 = StateStore()
    n = s2.create_entity("npc", {"core": {"name": "阿青"}}, source="test")
    p = s2.create_entity("place", {"core": {"name": "阿青"}}, source="test")
    idx2 = es.name_index(s2)
    check("跨类同名按类别分键，各自唯一",
          idx2.get(("npc", "阿青")) == [n]
          and idx2.get(("place", "阿青")) == [p], str(idx2))
    check("translate_in 对跨类同名也不猜",
          es.translate_in("阿青", s2) == "阿青", es.translate_in("阿青", s2))


def test_single_char_and_overlap() -> None:
    print("-- 单字名可用 + 林 / 树林 不冲突 --")
    state, ids = _fixture()
    check("裸单字无需动作前缀：林走了进来",
          es.translate_in("林走了进来", state) == "NPC1走了进来",
          es.translate_in("林走了进来", state))
    check("长名优先：树林不被拆成 树+林",
          es.translate_in("树林", state) == "PLACE3",
          es.translate_in("树林", state))
    got = es.translate_in("林走进树林", state)
    check("同句：NPC1 + PLACE3",
          got == "NPC1走进PLACE3", got)
    text = "林走进了树林"
    back = es.translate_out(es.translate_in(text, state), state)
    check("单字/长名来回翻译一致", back == text, back)
    check("translate_out 回译：NPC1和ITEM2",
          es.translate_out("NPC1和ITEM2在PLACE3", state)
          == "林和黄铜钥匙在树林",
          es.translate_out("NPC1和ITEM2在PLACE3", state))


def test_unique_only_and_tokens() -> None:
    print("-- 只翻唯一命中 + token 边界 --")
    state = StateStore()
    n1 = state.create_entity("npc", {"core": {"name": "老周"}}, source="test")
    n2 = state.create_entity("npc", {"core": {"name": "老周"}}, source="test")
    check("唯一命中才替换（重名留原文）",
          es.translate_in("老周和老周", state) == "老周和老周",
          es.translate_in("老周和老周", state))
    check("未登记名字原样保留",
          es.translate_in("林远在码头", state) == "林远在码头",
          es.translate_in("林远在码头", state))
    check("重复的单个实体名全部替换",
          es.translate_in("林和林", _fixture()[0]) == "NPC1和NPC1",
          es.translate_in("林和林", _fixture()[0]))

    state2, ids = _fixture()
    check("translate_out 不把 NPC10 吃成 NPC1",
          es.translate_out("NPC10", state2) == "NPC10",
          es.translate_out("NPC10", state2))
    check("translate_out 未知占位符原样",
          es.translate_out("FOO9 / NPC9", state2) == "FOO9 / NPC9",
          es.translate_out("FOO9 / NPC9", state2))
    check("translate_out 边界：前接字母也不误换",
          es.translate_out("XNPC1", state2) == "XNPC1",
          es.translate_out("XNPC1", state2))
    check("n1/n2 夹具存在", n1 != n2, f"{n1}/{n2}")


def test_readonly_and_bad_input() -> None:
    print("-- 只读 + 坏输入 --")
    state, ids = _fixture()
    before = _snapshot(state)
    es.build_table(state)
    es.name_index(state)
    es.translate_in("林走进树林", state)
    es.translate_out("NPC1和ITEM2和PLACE3", state)
    check("调用前后 state 快照一致（不写状态）",
          _snapshot(state) == before, "state mutated")

    check("空文本原样", es.translate_in("", state) == ""
          and es.translate_out("", state) == "", "")
    check("非字符串原样", es.translate_in(None, state) is None
          and es.translate_out(None, state) is None, "")

    class Boom:
        def list_entities(self, only_world=False):
            raise RuntimeError("坏档")

    check("坏 state：build_table 空表 / 翻译原样",
          es.build_table(Boom())["entries"] == {}
          and es.translate_in("林", Boom()) == "林"
          and es.translate_out("NPC1", Boom()) == "NPC1",
          "bad state not handled")
    check("无 list_entities 的 state 也降级为空",
          es.build_table(None)["entries"] == {}
          and es.name_index(object()) == {}, "")
    check("无实体 state：翻译原样",
          es.translate_in("林", StateStore()) == "林"
          and es.translate_out("NPC1", StateStore()) == "NPC1", "")
    check("占位符只读：表中的 id 均来自 state",
          set(es.build_table(state)["id_to_placeholder"])
          == {ids["lin"], ids["key"], ids["woods"]},
          str(es.build_table(state)["id_to_placeholder"]))


def main() -> int:
    print("实体符号表层：")
    test_build_table()
    test_name_index()
    test_same_name_candidates()
    test_single_char_and_overlap()
    test_unique_only_and_tokens()
    test_readonly_and_bad_input()

    passed = sum(1 for _, ok, _ in RESULTS if ok)
    total = len(RESULTS)
    print(f"结果：{passed}/{total} 通过")
    return 0 if passed == total else 1


if __name__ == "__main__":
    sys.exit(main())
