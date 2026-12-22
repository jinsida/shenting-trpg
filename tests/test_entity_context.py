# -*- coding: utf-8 -*-
"""实体 1 跳上下文测试。


覆盖
----
1. 开关判读：ENTITY_CONTEXT 缺省 1 / 显式 0 / 非 1 值；
2. 老周匹配：名字/别名命中、唯一去重、最多 3 个、无匹配返回 []；
3. 只注入老周：其他 NPC 的核心/条目/位置/内容/旧话不混入；
4. 1 跳：直接条目/位置/内容/旧话（narrative_log 限 3 条），不展开 2 跳；
5. 上限与去重；
6. 无实体不注（不注入、零 trace、返回空串）；
7. 不写状态：解析/装配/注入前后状态快照一致；
8. 开关 0：不注入、零 trace；
9. 异常：只 trace warn（类型 + 原文），不炸回合；
10. 接线：fact_checker 后、P1 前唯一调用点；engine 顶层零 coc import；
    不调用 gen__read_context；不改提示词。

运行：``python -X utf8 -B tests/test_entity_context.py``
（必须 ``-B``：目标树不允许生成 ``__pycache__``/``*.pyc``。）

宪法依据
--------
· 开关法：ENTITY_CONTEXT 缺省 1，显式 0 关态零 import/零注入/零 trace；
· 分工原则：测试只验客观是否（命中/取数/注入/不写状态）；
· AI 判断权保留：无命中不猜、不建实体；
· 有序度：坏档/异常不炸；
· 完成 = 物理闭环：以 state 快照与 assembler 层内容证伪「已注/未注」。
"""
from __future__ import annotations

import ast
import json
import os
import re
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
import engine.game_loop as game_loop  # noqa: E402  被测接线

RESULTS: list[tuple[str, bool, str]] = []
ENV = game_loop.ENTITY_CONTEXT_ENV
GAME_LOOP_FILE = ROOT / "engine" / "game_loop.py"
ENTITY_CONTEXT_FILE = ROOT / "coc" / "entity_context.py"


def check(name: str, ok: bool, detail: str = "") -> None:
    RESULTS.append((name, bool(ok), detail))
    print(f"  [{'PASS' if ok else 'FAIL'}] {name}"
          + (f" | {detail}" if detail else ""))


class Switch:
    """临时改环境变量；退出时恢复原值（含未设置）。"""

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
    """老周 + 老陈 + 灯塔 + 旧怀表 的客观状态夹具（只读测试共用）。"""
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
        _entry(zhou, 2, "location", "常在码头转悠", rnd=2),
        _entry(zhou, 3, "identity", "旧事实已作废", rnd=3,
               valid_to=4, superseded_by=f"{zhou}_e4"),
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
        zhou: {"npc_id": zhou, "status": "nearby",
               "last_known_place": "码头", "last_updated_round": 2},
        chen: {"npc_id": chen, "status": "nearby",
               "last_known_place": "后院", "last_updated_round": 2},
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
        (1, "老周在码头抽烟", ["老周"]),
        (2, "老周说今晚有船", ["老周"]),
        (3, "老周去了灯塔", ["老周"]),
        (4, "老周回来了", ["老周"]),
        (5, "老陈独自离开", ["老陈"]),
        (6, "灯塔里有一张旧地图", ["灯塔"]),
    ):
        narrative_log.append_round(state, rnd, body, entity_names=ents)

    npc_pool.save_card(state, {
        "card_id": "inner_01", "depth": "ordinary",
        "inner": {"history": "老周年轻时在码头守过夜",
                  "fears": ["半夜的敲门声"], "habits": ["数铜板"],
                  "voice": "话少，尾音拖得长。", "contradiction": ""},
        "secret": None,
    })
    npc_pool.save_card(state, {
        "card_id": "inner_02", "depth": "ordinary",
        "inner": {"history": "老陈早年在当铺做过学徒",
                  "fears": [], "habits": ["按算珠"],
                  "voice": "说话慢，先清一清嗓子。", "contradiction": ""},
        "secret": None,
    })
    npc_pool.bind_pool_card(state, zhou, "inner_01")
    npc_pool.bind_pool_card(state, chen, "inner_02")

    return state, {"zhou": zhou, "chen": chen, "tower": tower,
                   "watch": watch}


def _layer_text(assembler, layer: str) -> str:
    return "\n".join(e.get("content", "") for e in assembler._layers[layer])


# ============================================================
# 1. 开关判读
# ============================================================
def test_switch() -> None:
    print("-- 开关判读 --")
    with Switch(None):
        check("缺省未设置 → 开（1）",
              game_loop.entity_context_enabled() is True)
    with Switch("1"):
        check("显式 1 → 开", game_loop.entity_context_enabled() is True)
    with Switch("0"):
        check("显式 0 → 关", game_loop.entity_context_enabled() is False)
    with Switch("true"):
        check("非 1 值 → 关（只认 1）",
              game_loop.entity_context_enabled() is False)
    with Switch(""):
        check("空值 → 关（只认 1）",
              game_loop.entity_context_enabled() is False)
    check("开关 env 名 = ENTITY_CONTEXT", ENV == "ENTITY_CONTEXT", ENV)


# ============================================================
# 2. 老周匹配
# ============================================================
def test_resolve() -> None:
    print("-- 老周匹配 --")
    state, ids = _fixture()
    zhou = ids["zhou"]
    check("名字命中：老周在哪 → 老周",
          ec.resolve_player_entities(state, "老周在哪") == [zhou],
          str(ec.resolve_player_entities(state, "老周在哪")))
    check("别名命中：周师傅在哪 → 老周",
          ec.resolve_player_entities(state, "周师傅在哪") == [zhou],
          str(ec.resolve_player_entities(state, "周师傅在哪")))
    both = ec.resolve_player_entities(state, "老周和老陈在码头")
    check("多实体命中：老周 + 老陈，去重保序",
          len(both) == 2 and set(both) == {ids["zhou"], ids["chen"]},
          str(both))
    check("重复提及同一实体 → 唯一",
          ec.resolve_player_entities(state, "老周看老周") == [zhou],
          str(ec.resolve_player_entities(state, "老周看老周")))
    check("无匹配 → []",
          ec.resolve_player_entities(state, "四处看看周围") == [],
          str(ec.resolve_player_entities(state, "四处看看周围")))
    check("空输入 → []", ec.resolve_player_entities(state, "") == [])

    # 最多 3 个
    s2 = StateStore()
    _register_types(s2)
    names = ["甲一", "乙二", "丙三", "丁四"]
    for name in names:
        s2.create_entity("npc", {"core": {"name": name}}, source="test")
    hit = ec.resolve_player_entities(s2, "甲一遇见乙二和丙三还有丁四")
    check("最多 3 个（4 个命中只取 3 个）",
          len(hit) == 3 and len(set(hit)) == 3, str(hit))


# ============================================================
# 3./4. 只注入老周 + 1 跳 + 上限
# ============================================================
def test_assemble() -> None:
    print("-- 装配：只注老周 / 1 跳 / 上限 --")
    state, ids = _fixture()
    zhou = ids["zhou"]
    text = ec.assemble_entity_context(state, [zhou])
    check("装配文本非空，以叙事人设呈现老周（身份/别名）",
          isinstance(text, str) and text.startswith("老周，码头看守，也叫周师傅。" ),
          text[:200])
    check("含实体直接条目（active）",
          "老周是码头看守" in text and "常在码头转悠" in text, text)
    check("superseded/失效条目不入",
          "旧事实已作废" not in text, text)
    check("含 NPC 位置记录（自然语言：在附近 + 地点）",
          "在附近" in text and "码头" in text and "nearby" not in text
          and "最后已知地点：" not in text, text)
    check("含直接关联内容（密码是灯塔）",
          "密码是灯塔" in text, text)
    check("旧话限 3 条：保留最近 3 条（第2/3/4轮）",
          all(x in text for x in ("老周说今晚有船", "老周去了灯塔",
                                  "老周回来了"))
          and "老周在码头抽烟" not in text, text)
    check("只注老周：其他 NPC 核心/条目/位置/内容/旧话不混入",
          all(x not in text for x in ("老陈", "账房", "后院",
                                      "账本藏在阁楼", "老陈独自离开")),
          text)
    check("1 跳不 2 跳：灯塔条目/旧话不展开",
          "灯塔看守是盲人" not in text and "旧地图" not in text, text)
    check("未选中的旧怀表不入",
          "旧怀表" not in text and "停在三点" not in text, text)

    text_chen = ec.assemble_entity_context(state, [ids["chen"]])
    check("选老陈时只含老陈、不含老周",
          "老陈" in text_chen and "老周" not in text_chen
          and "账本藏在阁楼" in text_chen, text_chen[:200])

    # 去重 / 上限：条目/内容总数 ≤ 8，旧话 ≤ 3
    s2 = StateStore()
    _register_types(s2)
    eid = s2.create_entity("npc", {"core": {"name": "钱五"}}, source="test")
    npc_pool.save_card(s2, {
        "card_id": "inner_wu", "depth": "ordinary",
        "inner": {"history": "渡口的老船工", "fears": [], "habits": [],
                  "voice": "少言。", "contradiction": ""},
        "secret": None,
    })
    npc_pool.bind_pool_card(s2, eid, "inner_wu")
    rows = [_entry(eid, i, "event", f"条目内容{i}", rnd=i)
            for i in range(1, 13)]
    rows.append(_entry(eid, 12, "event", "条目内容12", rnd=12))  # 重复内容
    s2.set_data("entity_entry", eid, {"entries": rows}, source="test")
    contents = {}
    for i in range(1, 13):
        contents[f"k{i}"] = {
            "content_id": f"k{i}", "entity_id": eid, "entity_name": "钱五",
            "content_type": "clue", "content_data": f"内容数据{i}",
            "discovered_round": i}
    s2.set_data("extraction", "contents", contents, source="test")
    for i in range(1, 9):
        narrative_log.append_round(s2, i, f"钱五旧话{i}", entity_names=["钱五"])
    big = ec.assemble_entity_context(s2, [eid])
    entry_hits = big.count("条目内容")
    content_hits = big.count("内容数据")
    narrative_hits = big.count("钱五旧话")
    check("上限：条目/内容各 ≤ 每实体上限、旧话 ≤ 3",
          entry_hits <= ec.MAX_ENTRIES_PER_ENTITY
          and content_hits <= ec.MAX_CONTENTS_PER_ENTITY
          and 0 < narrative_hits <= ec.MAX_NARRATIVE,
          f"entries={entry_hits} contents={content_hits} old={narrative_hits}")
    check("去重：重复条目内容只出现 1 次",
          big.count("条目内容12") == 1, str(big.count("条目内容12")))
    check("无实体 id / 坏 id → 空文本",
          ec.assemble_entity_context(state, []) == ""
          and ec.assemble_entity_context(state, ["npc_999"]) == "",
          repr(ec.assemble_entity_context(state, ["npc_999"])))


# ============================================================
# 5. 注入主链 helper：默认开 / 无实体 / 开关 0 / 不写状态 / 异常
# ============================================================
def test_helper() -> None:
    print("-- 注入 helper --")
    state, ids = _fixture()
    zhou = ids["zhou"]
    before = _snapshot(state)

    assembler = ContextAssembler()
    trace = Trace()
    with Switch(None):
        out = game_loop._maybe_inject_entity_context(
            state, "老周在哪", 3, assembler=assembler, trace=trace)
    layer = _layer_text(assembler, "state")
    check("缺省 1：命中老周 → 注入 state 层（KP hidden/context）",
          "老周" in out and "老周是码头看守" in layer,
          f"out={out[:80]!r} layer={layer[:120]!r}")
    check("注入文本只含老周，不含老陈",
          "老陈" not in layer and "账本藏在阁楼" not in layer, layer)
    check("注入 trace：kind=entity_context（含轮次/实体 id）",
          any(src == "engine" and kind == "entity_context"
              and f"round=3" in txt and zhou in txt
              for src, kind, txt in trace.calls), str(trace.calls))
    check("不写状态：解析+装配+注入前后快照一致",
          _snapshot(state) == before, "state mutated")

    # 无实体不注
    assembler2 = ContextAssembler()
    trace2 = Trace()
    with Switch(None):
        out2 = game_loop._maybe_inject_entity_context(
            state, "随便看看周围", 4, assembler=assembler2, trace=trace2)
    check("无实体：返回空、不注入、零 trace",
          out2 == "" and _layer_text(assembler2, "state") == ""
          and trace2.calls == [],
          f"out={out2!r} trace={trace2.calls}")

    # 开关 0 不注
    assembler3 = ContextAssembler()
    trace3 = Trace()
    with Switch("0"):
        out3 = game_loop._maybe_inject_entity_context(
            state, "老周在哪", 5, assembler=assembler3, trace=trace3)
    check("开关 0：不注入、返回空、零 trace",
          out3 == "" and _layer_text(assembler3, "state") == ""
          and trace3.calls == [],
          f"out={out3!r} trace={trace3.calls}")
    check("开关 0：状态零写入",
          _snapshot(state) == before, "state mutated")

    # 异常：只 trace warn（类型 + 原文）
    trace4 = Trace()
    original = ec.resolve_player_entities

    def boom(*_args, **_kwargs):
        raise RuntimeError("entity-boom-原文")

    ec.resolve_player_entities = boom
    raised = None
    try:
        with Switch("1"):
            out4 = game_loop._maybe_inject_entity_context(
                state, "老周在哪", 6, assembler=ContextAssembler(),
                trace=trace4)
    except BaseException as exc:        # noqa: BLE001 - 不得有异常逃出
        raised = exc
        out4 = None
    finally:
        ec.resolve_player_entities = original
    check("异常：helper 不向上抛、返回空、零注入",
          raised is None and out4 == "", f"raised={raised!r} out={out4!r}")
    check("异常：trace 一条 warn（含类型 + 原文）",
          len(trace4.calls) == 1 and trace4.calls[0][1] == "warn"
          and "RuntimeError" in trace4.calls[0][2]
          and "entity-boom-原文" in trace4.calls[0][2],
          str(trace4.calls))
    check("异常：状态未被半写", _snapshot(state) == before, "state mutated")


# ============================================================
# 6. 接线与分层
# ============================================================
def _imported_top_modules(path: Path) -> set[str]:
    tree = ast.parse(path.read_text(encoding="utf-8"))
    names: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            names.update(alias.name.split(".")[0] for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            names.add(node.module.split(".")[0])
    return names


def test_wiring() -> None:
    print("-- 接线 --")
    src = GAME_LOOP_FILE.read_text(encoding="utf-8")
    call = "_maybe_inject_entity_context(\n"
    fact = src.find("self.fact_checker.check(")
    call_idx = src.find(call)
    p1 = src.find("from engine.neighborhood import build_neighborhood")
    assemble = src.find("messages = self.assembler.assemble(history, _llm_input)")
    check("源码含 helper 调用（唯一一处调用点）", src.count(call) == 1,
          f"count={src.count(call)}")
    check("调用位置在 fact_checker 之后、P1 与 assembler.assemble 之前",
          -1 < fact < call_idx < p1 < assemble,
          f"fact={fact} call={call_idx} p1={p1} assemble={assemble}")
    check("开关缺省 1（只认 1）+ 关态早退",
          'os.environ.get(ENTITY_CONTEXT_ENV, "1")' in src
          and "def entity_context_enabled()" in src
          and "if not entity_context_enabled():" in src, "")
    check("注入走 assembler.inject('state', ..., priority=6)",
          'assembler.inject("state", text, priority=6, source="trunk")' in src,
          "")
    top_coc = re.findall(r"^(?:from|import)\s+coc\b", src, flags=re.M)
    helper_def = src.find("def _maybe_inject_entity_context(")
    local_import = src.find("from coc.entity_context import")
    check("engine/game_loop.py 顶层零 coc import（局部 import 在 helper 内）",
          top_coc == [] and -1 < helper_def < local_import,
          f"top={top_coc} def={helper_def} local={local_import}")
    ec_src = ENTITY_CONTEXT_FILE.read_text(encoding="utf-8")
    check("entity_context 不调用 read_context（game_loop 仅退役菜单表字面量）",
          'gateway.execute("gen__read_context"' not in src
          and src.count('"gen__read_context"') == 1
          and "read_context" not in ec_src, "")
    check("entity_context 不写状态（无 set_data/update_entity 等）",
          "set_data(" not in ec_src and "update_entity(" not in ec_src
          and "create_entity(" not in ec_src, "")
    test_imports = _imported_top_modules(Path(__file__).resolve())
    check("测试源码不 import main", "main" not in test_imports,
          f"test={sorted(test_imports)}")


def main() -> int:
    print("实体 1 跳上下文：")
    test_switch()
    test_resolve()
    test_assemble()
    test_helper()
    test_wiring()

    passed = sum(1 for _, ok, _ in RESULTS if ok)
    total = len(RESULTS)
    print(f"结果：{passed}/{total} 通过")
    return 0 if passed == total else 1


if __name__ == "__main__":
    sys.exit(main())
