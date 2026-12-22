# -*- coding: utf-8 -*-
"""符号表接入实体解析测试。


覆盖
----
1. ``entity_symbols.resolve_ids``：translate_in → 占位符 → ID；只唯一命中；
   未知/同名同类/同名跨类/坏档返回 []；只读；
2. ``entity_context.resolve_player_entities``：旧精确/别名/多字解析后追加
   符号表解析；``找林``→npc、``树林``→place、``树林里「林」``两者都合理；
   同名跨类不猜；多字/别名不变；去重、最多 3；符号表异常不影响旧路径；
3. 只读：解析前后 state 快照一致；不恢复 ``_SINGLE_CHAR_*``。

运行：``python -X utf8 -B tests/test_entity_symbols_integration.py``
（必须 ``-B``：目标树不允许生成 ``__pycache__``/``*.pyc``。）

宪法依据
--------
· 分工原则：程序只做「显示名 ↔ 内部 ID」的客观字面映射，不判断语义；
· AI 判断权保留：同名/跨类同名只保留原文，不猜指代；
· 有序度：空输入/坏档/符号表异常不炸，旧路径结果保留；
· 剃刀原理：只接一个只读解析入口，不改提示词/门控/LLM 输入输出；
· 完成 = 物理闭环：以解析结果与 state 快照证伪。
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

sys.dont_write_bytecode = True

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from coc import entity_context as ec  # noqa: E402
from coc import entity_symbols as es  # noqa: E402
from engine.state_store import StateStore  # noqa: E402

RESULTS: list[tuple[str, bool, str]] = []
EC_FILE = ROOT / "coc" / "entity_context.py"


def check(name: str, ok: bool, detail: str = "") -> None:
    RESULTS.append((name, bool(ok), detail))
    print(f"  [{'PASS' if ok else 'FAIL'}] {name}"
          + (f" | {detail}" if detail and not ok else ""))


def _snapshot(state) -> str:
    return json.dumps(state.snapshot(), ensure_ascii=False, sort_keys=True,
                      default=str)


def _fixture():
    """npc 林 + place 树林 + item 黄铜钥匙 + npc 老周(别名周师傅)。"""
    state = StateStore()
    lin = state.create_entity(
        "npc", {"core": {"name": "林", "brief": "账册上的姓"}}, source="test")
    woods = state.create_entity(
        "place", {"core": {"name": "树林"}}, source="test")
    key = state.create_entity(
        "item", {"core": {"name": "黄铜钥匙"}}, source="test")
    zhou = state.create_entity(
        "npc", {"core": {"name": "老周", "aliases": ["周师傅"]}},
        source="test")
    return state, {"lin": lin, "woods": woods, "key": key, "zhou": zhou}


# ============================================================
# 1. resolve_ids：translate_in → 占位符 → ID
# ============================================================
def test_resolve_ids() -> None:
    print("-- resolve_ids：唯一命中 → ID --")
    state, ids = _fixture()
    check("找林 → npc 林",
          es.resolve_ids("找林", state) == [ids["lin"]],
          str(es.resolve_ids("找林", state)))
    check("树林 → place 树林",
          es.resolve_ids("树林", state) == [ids["woods"]],
          str(es.resolve_ids("树林", state)))
    check("树林里「林」 → 树林 + 林（长名优先、单字仍命中）",
          es.resolve_ids("树林里「林」", state)
          == [ids["woods"], ids["lin"]],
          str(es.resolve_ids("树林里「林」", state)))
    check("林走进树林 → 林 + 树林",
          es.resolve_ids("林走进树林", state)
          == [ids["lin"], ids["woods"]],
          str(es.resolve_ids("林走进树林", state)))
    check("重复提及同一实体去重",
          es.resolve_ids("林和林", state) == [ids["lin"]],
          str(es.resolve_ids("林和林", state)))
    check("未知名字 → []",
          es.resolve_ids("四处看看周围", state) == [],
          str(es.resolve_ids("四处看看周围", state)))
    check("空/非字符串 → []",
          es.resolve_ids("", state) == []
          and es.resolve_ids(None, state) == []
          and es.resolve_ids(123, state) == [],
          "bad input not []")

    print("-- resolve_ids：同名不猜 --")
    s2 = StateStore()
    n = s2.create_entity("npc", {"core": {"name": "阿青"}}, source="test")
    p = s2.create_entity("place", {"core": {"name": "阿青"}}, source="test")
    check("同名跨类：不猜、返回 []",
          es.resolve_ids("阿青", s2) == []
          and es.resolve_ids("找阿青", s2) == [],
          str(es.resolve_ids("找阿青", s2)))
    check("同名跨类：两个实体仍各自在索引（只是不解析）",
          es.name_index(s2).get(("npc", "阿青")) == [n]
          and es.name_index(s2).get(("place", "阿青")) == [p],
          str(es.name_index(s2)))
    s3 = StateStore()
    a = s3.create_entity("npc", {"core": {"name": "张三"}}, source="test")
    b = s3.create_entity("npc", {"core": {"name": "张三"}}, source="test")
    check("同名同类多实体：不猜、返回 []",
          es.resolve_ids("找张三", s3) == [],
          str(es.resolve_ids("找张三", s3)))
    check("同名同类夹具存在", a != b, f"{a}/{b}")

    print("-- resolve_ids：坏档只读 --")
    class Boom:
        def list_entities(self, only_world=False):
            raise RuntimeError("坏档")

    check("坏 state → []（不抛异常）",
          es.resolve_ids("林", Boom()) == []
          and es.resolve_ids("林", None) == []
          and es.resolve_ids("林", object()) == [],
          "bad state not []")
    check("无实体 state → []",
          es.resolve_ids("林", StateStore()) == [], "")


# ============================================================
# 2. entity_context.resolve_player_entities 接线
# ============================================================
def test_integration() -> None:
    print("-- 接入：旧路径后追加符号表 --")
    state, ids = _fixture()
    check("找林 → npc 林",
          ec.resolve_player_entities(state, "找林") == [ids["lin"]],
          str(ec.resolve_player_entities(state, "找林")))
    check("树林 → place 树林",
          ec.resolve_player_entities(state, "树林") == [ids["woods"]],
          str(ec.resolve_player_entities(state, "树林")))
    check("树林里「林」 → 树林 + 林",
          ec.resolve_player_entities(state, "树林里「林」")
          == [ids["woods"], ids["lin"]],
          str(ec.resolve_player_entities(state, "树林里「林」")))
    both = ec.resolve_player_entities(state, "林和黄铜钥匙在树林")
    check("多实体命中：林 + 黄铜钥匙 + 树林（去重）",
          len(both) == 3
          and set(both) == {ids["lin"], ids["key"], ids["woods"]},
          str(both))

    print("-- 多字/别名不变 --")
    check("精确名：老周在哪 → 老周",
          ec.resolve_player_entities(state, "老周在哪") == [ids["zhou"]],
          str(ec.resolve_player_entities(state, "老周在哪")))
    check("别名：周师傅在哪 → 老周",
          ec.resolve_player_entities(state, "周师傅在哪") == [ids["zhou"]],
          str(ec.resolve_player_entities(state, "周师傅在哪")))
    check("多字物品：黄铜钥匙 → 黄铜钥匙",
          ec.resolve_player_entities(state, "黄铜钥匙")
          == [ids["key"]],
          str(ec.resolve_player_entities(state, "黄铜钥匙")))
    check("无匹配 → []",
          ec.resolve_player_entities(state, "四处看看周围") == [],
          str(ec.resolve_player_entities(state, "四处看看周围")))
    check("空输入 → []",
          ec.resolve_player_entities(state, "") == [], "")

    print("-- 找林真实切片场景：去后院找林 --")
    s4 = StateStore()
    lin4 = s4.create_entity("npc", {"core": {"name": "林"}}, source="test")
    yard = s4.create_entity("place", {"core": {"name": "后院"}}, source="test")
    got4 = ec.resolve_player_entities(s4, "去后院找林")
    check("去后院找林 → 后院 + 林",
          len(got4) == 2 and set(got4) == {yard, lin4}, str(got4))

    print("-- 同名跨类不猜（旧路径不命中时交给符号表） --")
    s5 = StateStore()
    s5.create_entity("npc", {"core": {"name": "林"}}, source="test")
    s5.create_entity("place", {"core": {"name": "林"}}, source="test")
    check("跨类同名单字：找林 → []（不猜）",
          ec.resolve_player_entities(s5, "找林") == [],
          str(ec.resolve_player_entities(s5, "找林")))

    print("-- 去重、最多 3 --")
    s6 = StateStore()
    for name in ("甲", "乙", "丙", "丁"):
        s6.create_entity("npc", {"core": {"name": name}}, source="test")
    hit6 = ec.resolve_player_entities(s6, "甲乙丙丁")
    check("4 个命中只取 3 个",
          len(hit6) == 3 and len(set(hit6)) == 3, str(hit6))
    check("重复提及同一实体 → 唯一",
          len(ec.resolve_player_entities(state, "林和林")) == 1,
          str(ec.resolve_player_entities(state, "林和林")))

    print("-- 符号表异常不影响旧路径 --")
    original = es.resolve_ids

    def boom(*_args, **_kwargs):
        raise RuntimeError("symbol-boom-原文")

    es.resolve_ids = boom
    try:
        got_exc_name = ec.resolve_player_entities(state, "老周在哪")
        got_exc_alias = ec.resolve_player_entities(state, "周师傅在哪")
        got_exc_sub = ec.resolve_player_entities(state, "黄铜钥匙")
    finally:
        es.resolve_ids = original
    check("符号表抛异常：精确/别名/多字旧路径结果不变",
          got_exc_name == [ids["zhou"]]
          and got_exc_alias == [ids["zhou"]]
          and got_exc_sub == [ids["key"]],
          f"name={got_exc_name} alias={got_exc_alias} sub={got_exc_sub}")

    print("-- 坏档 --")
    class BoomState:
        def list_entities(self, only_world=False):
            raise RuntimeError("坏档")

    check("坏 state：旧路径与符号表都降级 []",
          ec.resolve_player_entities(BoomState(), "找林") == []
          and ec.resolve_player_entities(None, "找林") == [],
          "bad state not []")


# ============================================================
# 3. 只读 + 不恢复 _SINGLE_CHAR_*
# ============================================================
def test_readonly_and_no_prefix() -> None:
    print("-- 只读 + 不恢复 _SINGLE_CHAR_* --")
    state, ids = _fixture()
    before = _snapshot(state)
    es.resolve_ids("找林", state)
    es.resolve_ids("树林里「林」", state)
    ec.resolve_player_entities(state, "找林")
    ec.resolve_player_entities(state, "树林里「林」")
    ec.resolve_player_entities(state, "老周在哪")
    check("调用前后 state 快照一致（不写状态）",
          _snapshot(state) == before, "state mutated")
    check("resolve_ids 只返回 state 中已存在的实体 id",
          set(es.resolve_ids("林和树林", state))
          <= {ids["lin"], ids["woods"]}, "")

    src = EC_FILE.read_text(encoding="utf-8")
    check("entity_context 未恢复任何 _SINGLE_CHAR_* 前缀/引号/姓",
          "_SINGLE_CHAR" not in src, "found _SINGLE_CHAR")
    check("entity_context 只读（无 set_data/update_entity/create_entity）",
          "set_data(" not in src and "update_entity(" not in src
          and "create_entity(" not in src, "")


def main() -> int:
    print("符号表接入实体解析：")
    test_resolve_ids()
    test_integration()
    test_readonly_and_no_prefix()

    passed = sum(1 for _, ok, _ in RESULTS if ok)
    total = len(RESULTS)
    print(f"结果：{passed}/{total} 通过")
    return 0 if passed == total else 1


if __name__ == "__main__":
    sys.exit(main())
