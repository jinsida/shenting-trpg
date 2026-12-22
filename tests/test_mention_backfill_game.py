# -*- coding: utf-8 -*-
"""mention 补正接主链测试。


被测接线：``engine.game_loop._maybe_apply_mention_backfill``（正常轮
fact_checker / take / drop 之后、P1 结构邻域构建之前）——开关
``MENTION_BACKFILL`` 缺省 1，显式 0 才关。

覆盖
----
1. 开关判读：缺省 1 / 显式 0 / 其他非 1 值；
2. 显式 0：不调 grounding / materialize、零写入、零 trace；
3. 开关 1：玩家引用唯一 mention → 按 mention_id 补实体
   （placement=场景、identity quote、source=backfill、mention status=resolved）；
4. ambiguous（多候选实体）→ 不补；
5. 无场景 → 不补（grounding 判 unresolved，状态零写入）；
6. 幂等：同一 mention 第二次不重复建实体、不再 materialize；
7. 失败/异常不炸：materialize 抛异常只 trace warn（类型 + 原文）；
8. 接线：helper 唯一调用点、顺序 fact_checker → ... → P1 → assemble、
   关态早退、engine 顶层零 coc import、不 import main。

运行：``python -X utf8 -B tests/test_mention_backfill_game.py``
（必须 ``-B``：目标树不允许生成 ``__pycache__``/``*.pyc``。）
只装配 helper + ``StateStore``；不跑完整回合、不联网、不写存档/日志。

宪法依据
--------
· 开关法：MENTION_BACKFILL 缺省 1；显式 0 关态零 import/零读取/零写入/零 trace；
  删除本测试与 helper 即退场。
· 分工原则：程序只做字符串/场景/登记表的客观匹配与实体落账，叙事归 AI；
  测试只验客观是否（实体有没有、placement/quote/status 对不对、trace 写没写）。
· AI 判断权保留：ambiguous / unresolved 不猜不补，测试锁定「不兜底」。
· 有序度：失败与异常只 trace 不回抛，测试锁定「不炸回合」。
· 完成 = 物理闭环：以 StateStore 实体/条目/状态与 trace 证伪「已补」。
· 剃刀原理：纯测试；不新增生产模块/配置；不跑 30、不碰 8000。
"""
from __future__ import annotations

import ast
import os
import re
import sys
from pathlib import Path

sys.dont_write_bytecode = True

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from coc import entity_model, entity_scan, fact_commit, mention_backfill, mention_grounding  # noqa: E402
import engine.game_loop as game_loop  # noqa: E402  被测接线
from engine.state_store import StateStore  # noqa: E402

RESULTS: list[tuple[str, bool, str]] = []
ENV = game_loop.MENTION_BACKFILL_ENV
GAME_LOOP_FILE = ROOT / "engine" / "game_loop.py"
# identity 条目来源按 FACT_COMMIT_ENABLED：开=fact_commit，关=backfill。
IDENTITY_SOURCE = "fact_commit" if fact_commit.enabled() else "backfill"


def check(name: str, ok: bool, detail: str = "") -> None:
    RESULTS.append((name, bool(ok), detail))
    print(f"  [{'PASS' if ok else 'FAIL'}] {name}"
          + (f" | {detail}" if detail else ""))


class Switch:
    """临时改环境变量；退出时恢复原值（含未设置）。缺省改 ``MENTION_BACKFILL``。"""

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
    """记录 trace(source, kind, content) 调用（模拟 ModuleBus.trace）。"""

    def __init__(self) -> None:
        self.calls: list[tuple[str, str, str]] = []

    def __call__(self, source: str, kind: str, content: str) -> None:
        self.calls.append((str(source), str(kind), str(content)))


class Spies:
    """替换 ground_mentions / materialize_mention 并计数；退出恢复。"""

    def __init__(self) -> None:
        self.ground_calls: list[dict] = []
        self.materialize_calls: list[dict] = []
        self._orig_ground = mention_grounding.ground_mentions
        self._orig_materialize = mention_backfill.materialize_mention

    def __enter__(self):
        orig_ground, orig_materialize = self._orig_ground, self._orig_materialize
        ground_calls, materialize_calls = self.ground_calls, self.materialize_calls

        def ground_spy(state, player_input):
            ground_calls.append({"player_input": player_input})
            return orig_ground(state, player_input)

        def materialize_spy(state, mention_id, round_no=None):
            materialize_calls.append({"mention_id": mention_id,
                                      "round_no": round_no})
            return orig_materialize(state, mention_id, round_no)

        mention_grounding.ground_mentions = ground_spy
        mention_backfill.materialize_mention = materialize_spy
        return self

    def __exit__(self, *_exc):
        mention_grounding.ground_mentions = self._orig_ground
        mention_backfill.materialize_mention = self._orig_materialize
        return False


def _mention(text, *, kind="item", importance="ambient"):
    return {"text": text, "kind": kind, "alias_of": "",
            "importance": importance, "parent_text": "", "slot": "",
            "identity_slot": "", "slot_evidence": ""}


def _place(state: StateStore, name: str, round_no: int = 0) -> str:
    eid = state.create_entity("place", {"core": {"name": name}},
                              source="seed", round_no=round_no)
    entity_scan.set_scene_active(state, eid, round_no)
    return eid


def _item(state: StateStore, name: str, scene_id: str) -> str:
    eid = state.create_entity("item", {"core": {"name": name}},
                              source="seed", round_no=0)
    entity_model.set_placement(state, eid, scene_id=scene_id,
                               importance="minor")
    return eid


def _scan_ambient_mention(state: StateStore, text: str, *, round_no: int = 1,
                          narrative: str = "") -> None:
    """走真实 apply_mentions 入口产 mention_log：ambient 无父 → 不建实体只留 log。"""
    entity_scan.apply_mentions(
        state, [_mention(text, kind="item", importance="ambient")],
        entity_scan.known_entities(state), round_no=round_no,
        narrative_text=narrative or f"桌上放着一只{text}。")


def _log_at(state: StateStore, index: int) -> dict:
    log = entity_scan.get_mention_log(state)
    return log[index] if 0 <= index < len(log) else {}


def _identities(state: StateStore, eid: str) -> list[dict]:
    if not eid:
        return []
    return [r for r in entity_model.list_entries(state, eid)
            if r.get("kind") == "identity"]


def _imported_top_modules(path: Path) -> set[str]:
    tree = ast.parse(path.read_text(encoding="utf-8"))
    names: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            names.update(alias.name.split(".")[0] for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            names.add(node.module.split(".")[0])
    return names


# ============================================================
# 1. 开关判读
# ============================================================
def test_switch() -> None:
    print("-- 开关判读 --")
    with Switch(None):
        check("缺省未设置 → 开（1）",
              game_loop.mention_backfill_enabled() is True)
    with Switch("1"):
        check("显式 1 → 开", game_loop.mention_backfill_enabled() is True)
    with Switch("0"):
        check("显式 0 → 关", game_loop.mention_backfill_enabled() is False)
    with Switch("true"):
        check("非 1 值 → 关（只认 1）",
              game_loop.mention_backfill_enabled() is False)
    with Switch(""):
        check("空值 → 关（只认 1）",
              game_loop.mention_backfill_enabled() is False)
    check("开关 env 名 = MENTION_BACKFILL（约定）", ENV == "MENTION_BACKFILL", ENV)


# ============================================================
# 2. 显式 0：不触发、零写入、零 trace
# ============================================================
def test_off_no_trigger() -> None:
    print("-- 显式 0：不触发 --")
    state = StateStore()
    _place(state, "老码头", 0)
    _scan_ambient_mention(state, "旧怀表", round_no=2)
    before = state.snapshot()
    trace = Trace()
    for value, label in (("0", "显式 0"), ("true", "非 1"), ("", "空值")):
        trace = Trace()
        with Spies() as spies:
            with Switch(value):
                result = game_loop._maybe_apply_mention_backfill(
                    state, "我想看看那只旧怀表。", 3, trace=trace)
        check(f"{label}：helper 返回 []", result == [], str(result))
        check(f"{label}：grounding 零调用", spies.ground_calls == [],
              str(spies.ground_calls))
        check(f"{label}：materialize 零调用", spies.materialize_calls == [],
              str(spies.materialize_calls))
        check(f"{label}：零 trace", trace.calls == [], str(trace.calls))
        check(f"{label}：状态零写入", state.snapshot() == before)
    check("开关 0：无实体被建（mention 仍 open）",
          _log_at(state, 0).get("status") == "open"
          and not any(e.get("type") == "item"
                      for e in state.list_entities(only_world=False)),
          str(state.list_entities(only_world=False)))


# ============================================================
# 3. 开关 1：玩家引用唯一 mention → 补实体
# ============================================================
def test_on_materializes() -> None:
    print("-- 开关 1：引用 mention → 补实体 --")
    state = StateStore()
    scene = _place(state, "老码头", 0)
    quote = "桌上放着一只旧怀表。"
    _scan_ambient_mention(state, "旧怀表", round_no=2, narrative=quote)
    check("fixture：mention_log 1 条、status=open、无 item 实体",
          len(entity_scan.get_mention_log(state)) == 1
          and _log_at(state, 0).get("status") == "open"
          and not any(e.get("type") == "item"
                      for e in state.list_entities(only_world=False)),
          str(entity_scan.get_mention_log(state)))

    text = "我想看看那只旧怀表。"
    grounded = mention_grounding.ground_mentions(state, text)
    row = grounded[0] if grounded else {}
    check("grounding：唯一 mention 无实体 → status=resolvable_missing + mention_id",
          len(grounded) == 1 and row.get("status") == "resolvable_missing"
          and row.get("mention_id") == 0
          and row.get("candidates") == [],
          f"grounded={grounded!r}")

    trace = Trace()
    with Spies() as spies:
        with Switch("1"):
            result = game_loop._maybe_apply_mention_backfill(
                state, text, 5, trace=trace)
    eid = result[0].get("entity_id") if result else ""
    ent = state.get_entity(eid) if eid else None
    placement = entity_model.get_placement(state, eid) if eid else {}
    identity = _identities(state, eid)
    row_log = _log_at(state, 0)
    check("开关 1：grounding 调 1 次（player_input 原样）",
          len(spies.ground_calls) == 1
          and spies.ground_calls[0].get("player_input") == text,
          str(spies.ground_calls))
    check("开关 1：按 mention_id 调 materialize 1 次",
          len(spies.materialize_calls) == 1
          and spies.materialize_calls[0].get("mention_id") == 0,
          str(spies.materialize_calls))
    check("开关 1：返回结果 ok / entity_id",
          len(result) == 1 and result[0].get("ok") is True
          and bool(eid) and result[0].get("reason") == "created",
          str(result))
    check("开关 1：补出 item 实体（core.name=旧怀表）",
          isinstance(ent, dict) and ent.get("type") == "item"
          and ((ent.get("data") or {}).get("core") or {}).get("name") == "旧怀表",
          str(ent))
    check("开关 1：placement 落当前场景",
          placement.get("scene_id") == scene, str(placement))
    check("开关 1：identity quote=mention.quote / source=按开关(fact_commit/backfill)",
          len(identity) == 1
          and bool(row_log.get("quote"))
          and str(row_log.get("quote")) in quote
          and identity[0].get("quote") == row_log.get("quote")
          and identity[0].get("source") == IDENTITY_SOURCE,
          f"identity={identity!r} quote={row_log.get('quote')!r}")
    check("开关 1：mention status=resolved + entity_id 写回",
          row_log.get("status") == "resolved"
          and row_log.get("entity_id") == eid, str(row_log))
    check("开关 1：trace 一条 mention_backfill（含 entity_id/mention_id）",
          any(src == "engine" and kind == "mention_backfill"
              and eid in txt and "mention_id=0" in txt
              for src, kind, txt in trace.calls),
          str(trace.calls))


# ============================================================
# 4. ambiguous：多候选实体 → 不补
# ============================================================
def test_ambiguous_not_materialized() -> None:
    print("-- ambiguous：不补 --")
    state = StateStore()
    scene = _place(state, "书房", 0)
    e1 = _item(state, "抽屉", scene)
    e2 = _item(state, "抽屉", scene)
    entity_scan.apply_mentions(
        state, [_mention("抽屉", kind="item", importance="minor")],
        entity_scan.known_entities(state), round_no=1,
        narrative_text="写字台下有个抽屉。")
    before = state.snapshot()
    n_before = len(state.list_entities(only_world=False))
    text = "抽屉里有什么"
    grounded = mention_grounding.ground_mentions(state, text)
    row = grounded[0] if grounded else {}
    check("grounding：多候选 → ambiguous（候选=两个同名实体）",
          len(grounded) == 1 and row.get("status") == "ambiguous"
          and set(row.get("candidates") or []) == {e1, e2},
          f"grounded={grounded!r} e1={e1} e2={e2}")
    trace = Trace()
    with Spies() as spies:
        with Switch("1"):
            result = game_loop._maybe_apply_mention_backfill(
                state, text, 4, trace=trace)
    check("ambiguous：不调 materialize、返回 []",
          spies.materialize_calls == [] and result == [],
          f"calls={spies.materialize_calls} result={result}")
    check("ambiguous：零 trace", trace.calls == [], str(trace.calls))
    check("ambiguous：不建实体、状态零写入",
          len(state.list_entities(only_world=False)) == n_before
          and state.snapshot() == before
          and _log_at(state, 0).get("status") == "open",
          f"n={len(state.list_entities(only_world=False))} row={_log_at(state, 0)!r}")


# ============================================================
# 5. 无场景 → 不补
# ============================================================
def test_no_scene_not_materialized() -> None:
    print("-- 无场景：不补 --")
    state = StateStore()
    _scan_ambient_mention(state, "旧怀表", round_no=1,
                          narrative="桌上放着一只旧怀表。")
    before = state.snapshot()
    text = "我想看看那只旧怀表。"
    grounded = mention_grounding.ground_mentions(state, text)
    row = grounded[0] if grounded else {}
    check("grounding：无场景（scene 空）→ unresolved（不可补）",
          len(grounded) == 1 and row.get("status") == "unresolved"
          and row.get("candidates") == []
          and _log_at(state, 0).get("scene") == "",
          f"grounded={grounded!r} log={_log_at(state, 0)!r}")
    trace = Trace()
    with Spies() as spies:
        with Switch("1"):
            result = game_loop._maybe_apply_mention_backfill(
                state, text, 2, trace=trace)
    check("无场景：不调 materialize、返回 []",
          spies.materialize_calls == [] and result == [],
          f"calls={spies.materialize_calls} result={result}")
    check("无场景：零 trace", trace.calls == [], str(trace.calls))
    check("无场景：不建实体、状态零写入",
          not any(e.get("type") == "item"
                  for e in state.list_entities(only_world=False))
          and state.snapshot() == before
          and _log_at(state, 0).get("status") == "open",
          str(state.list_entities(only_world=False)))


# ============================================================
# 6. 幂等：同一 mention 不重复补
# ============================================================
def test_idempotent() -> None:
    print("-- 幂等：不重复补 --")
    state = StateStore()
    scene = _place(state, "老码头", 0)
    _scan_ambient_mention(state, "旧怀表", round_no=2)
    text = "我想看看那只旧怀表。"
    with Switch("1"):
        first = game_loop._maybe_apply_mention_backfill(
            state, text, 3, trace=Trace())
    eid = first[0].get("entity_id") if first else ""
    n_after_first = len(state.list_entities(only_world=False))
    row_first = _log_at(state, 0)
    snapshot_first = state.snapshot()
    trace2 = Trace()
    with Spies() as spies:
        with Switch("1"):
            second = game_loop._maybe_apply_mention_backfill(
                state, text, 4, trace=trace2)
    check("幂等：第一次补出实体", bool(eid) and n_after_first == 2,
          f"first={first!r} n={n_after_first}")
    check("幂等：第二次 grounding 候选已命中 → resolved，不调 materialize",
          second == [] and spies.materialize_calls == [],
          f"second={second!r} calls={spies.materialize_calls}")
    check("幂等：不新增实体、mention 条目不再变、零 trace",
          len(state.list_entities(only_world=False)) == n_after_first
          and _log_at(state, 0) == row_first
          and state.snapshot() == snapshot_first
          and trace2.calls == [],
          f"n={len(state.list_entities(only_world=False))} "
          f"row={_log_at(state, 0)!r} trace={trace2.calls}")
    check("幂等：identity 仍只有 1 条",
          len(_identities(state, eid)) == 1,
          str(_identities(state, eid)))


# ============================================================
# 7. 失败/异常不炸
# ============================================================
def test_exception_not_fatal() -> None:
    print("-- 异常：不炸 --")
    state = StateStore()
    _place(state, "老码头", 0)
    _scan_ambient_mention(state, "旧怀表", round_no=2)
    before = state.snapshot()
    trace = Trace()
    original = mention_backfill.materialize_mention
    raised = None

    def boom(*_args, **_kwargs):
        raise RuntimeError("backfill-boom-原文")

    mention_backfill.materialize_mention = boom
    try:
        with Switch("1"):
            result = game_loop._maybe_apply_mention_backfill(
                state, "我想看看那只旧怀表。", 6, trace=trace)
    except BaseException as exc:        # noqa: BLE001 - 测试判据：不得有异常逃出
        raised = exc
        result = None
    finally:
        mention_backfill.materialize_mention = original

    check("materialize 抛异常：helper 不向上抛",
          raised is None and isinstance(result, list)
          and len(result) == 1 and result[0].get("ok") is False,
          f"raised={type(raised).__name__ if raised else None} result={result!r}")
    check("materialize 抛异常：trace 一条 warn（含类型 + 原文）",
          len(trace.calls) == 1 and trace.calls[0][0] == "engine"
          and trace.calls[0][1] == "warn"
          and "RuntimeError" in trace.calls[0][2]
          and "backfill-boom-原文" in trace.calls[0][2],
          str(trace.calls))
    check("materialize 抛异常：状态未被半写",
          state.snapshot() == before
          and _log_at(state, 0).get("status") == "open"
          and not any(e.get("type") == "item"
                      for e in state.list_entities(only_world=False)),
          str(state.list_entities(only_world=False)))

    # grounding 抛异常也不炸
    trace2 = Trace()
    original_g = mention_grounding.ground_mentions
    raised_g = None

    def boom_g(*_args, **_kwargs):
        raise ValueError("grounding-boom-原文")

    mention_grounding.ground_mentions = boom_g
    try:
        with Switch("1"):
            result_g = game_loop._maybe_apply_mention_backfill(
                state, "旧怀表", 7, trace=trace2)
    except BaseException as exc:        # noqa: BLE001
        raised_g = exc
        result_g = None
    finally:
        mention_grounding.ground_mentions = original_g
    check("grounding 抛异常：helper 不向上抛、返回 []",
          raised_g is None and result_g == [],
          f"raised={type(raised_g).__name__ if raised_g else None} result={result_g!r}")
    check("grounding 抛异常：trace 一条 warn（含类型 + 原文）",
          len(trace2.calls) == 1
          and "ValueError" in trace2.calls[0][2]
          and "grounding-boom-原文" in trace2.calls[0][2],
          str(trace2.calls))


# ============================================================
# 8. 接线与分层
# ============================================================
def test_wiring() -> None:
    print("-- 接线 --")
    src = GAME_LOOP_FILE.read_text(encoding="utf-8")
    call = "_maybe_apply_mention_backfill(\n"
    fact = src.find("self.fact_checker.check(")
    call_idx = src.find(call)
    p1 = src.find("from engine.neighborhood import build_neighborhood")
    assemble = src.find("messages = self.assembler.assemble(history, _llm_input)")
    check("源码含 helper 调用（唯一一处调用点）", src.count(call) == 1,
          f"count={src.count(call)}")
    check("调用位置在 fact_checker 之后、P1 构建与 assembler.assemble 之前",
          -1 < fact < call_idx < p1 < assemble,
          f"fact={fact} call={call_idx} p1={p1} assemble={assemble}")
    check("开关缺省 1（只认 1）+ 关态早退",
          'os.environ.get(MENTION_BACKFILL_ENV, "1")' in src
          and "def mention_backfill_enabled()" in src
          and "if not mention_backfill_enabled():" in src,
          "")
    top_coc = re.findall(r"^(?:from|import)\s+coc\b", src, flags=re.M)
    helper_def = src.find("def _maybe_apply_mention_backfill(")
    local_import = src.find("from coc.mention_grounding import")
    check("engine/game_loop.py 顶层零 coc import（局部 import 在 helper 内）",
          top_coc == [] and -1 < helper_def < local_import,
          f"top={top_coc} def={helper_def} local={local_import}")
    check("不 import main（运行期 + 接线源码）",
          "main" not in sys.modules
          and "import main" not in src,
          str([m for m in sys.modules if m == "main"]))
    test_imports = _imported_top_modules(Path(__file__).resolve())
    check("测试源码不 import main",
          "main" not in test_imports, f"test={sorted(test_imports)}")


def main() -> int:
    print("mention 补正接主链：")
    test_switch()
    test_off_no_trigger()
    test_on_materializes()
    test_ambiguous_not_materialized()
    test_no_scene_not_materialized()
    test_idempotent()
    test_exception_not_fatal()
    test_wiring()

    passed = sum(1 for _, ok, _ in RESULTS if ok)
    total = len(RESULTS)
    print(f"结果：{passed}/{total} 通过")
    return 0 if passed == total else 1


if __name__ == "__main__":
    sys.exit(main())
