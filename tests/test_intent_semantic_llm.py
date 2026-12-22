# -*- coding: utf-8 -*-
"""LLM 语义意图提案接入测试
==========================================

固定：
 1. ``engine.intent_semantic.extract_intent``：v2 prompt 结构化抽取
    intent/action(kind,verb,target)/modality/confidence；用 fork 不污染主 LLM
    缓冲；坏 JSON / 缺字段 / 异常返回空；不写 state；
 2. ``game_loop._maybe_apply_semantic_intent`` 仅 action+acquire+asserted+target
    非空时走既有 take_intent；有效已登记目标（铜牌）→ 入栏成功；
 3. 未登记目标 / 已登记但不在当前场景 → 拒绝、零状态写入（不登记新物品）；
 4. 假设 / 否定 / 回想 / 查看（observe）→ 不 acquire、零状态写入；
 5. 不新增写面（inventory 唯一）；不把“揣/塞/放进”加进 TAKE_VERBS；
 6. 开关 INTENT_SEMANTIC：显式 0 零调用/零 trace；mock 模式不发起后台 LLM。

运行：``python -X utf8 -B tests/test_intent_semantic_llm.py``
不联网（fake LLM）；不写存档/日志/__pycache__。
"""
from __future__ import annotations

import ast
import asyncio
import inspect
import json
import os
import re
import sys
import tempfile
from pathlib import Path

sys.dont_write_bytecode = True
ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from engine import intent_semantic as sem          # noqa: E402
from engine import game_loop                       # noqa: E402
from engine.state_store import StateStore          # noqa: E402
from coc.take_intent import TAKE_VERBS             # noqa: E402

RESULTS: list[tuple[str, bool, str]] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    RESULTS.append((name, bool(ok), detail))
    print(f"  [{'PASS' if ok else 'FAIL'}] {name}"
          + (f" | {detail}" if detail and not ok else ""))


def proposal_text(intent="action", kind="acquire", verb="揣进", target="铜牌",
                  modality="asserted", confidence=0.95, *, omit=()) -> str:
    obj = {
        "intent": intent,
        "action": {"kind": kind, "verb": verb, "target": target},
        "modality": modality,
        "confidence": confidence,
    }
    for key in omit:
        obj.pop(key, None)
    return json.dumps(obj, ensure_ascii=False)


class FakeLLM:
    """最小 fake：记录调用；默认 fork 返回独立子实例。"""

    def __init__(self, text: str = "", *, error: Exception | None = None,
                 fork_raises: bool = False) -> None:
        self.text = text
        self.error = error
        self.fork_raises = fork_raises
        self.calls: list[dict] = []
        self.forks: list[FakeLLM] = []
        self.parent: FakeLLM | None = None
        self.assistant_text = "主 KP 尚未生成"
        self.collected_tool_calls = [{"id": "keep-main"}]

    def fork(self):
        if self.fork_raises:
            raise RuntimeError("fork-boom")
        child = FakeLLM(self.text, error=self.error)
        child.parent = self
        self.forks.append(child)
        return child

    async def stream_chat(self, messages, tools=None, **kwargs):
        self.calls.append({"messages": messages, "tools": tools,
                           "kwargs": kwargs})
        if self.error is not None:
            raise self.error
        yield {"type": "delta", "text": self.text}


class Trace:
    def __init__(self) -> None:
        self.calls: list[tuple] = []

    def __call__(self, *args) -> None:
        self.calls.append(tuple(args))


class EnvSwitch:
    def __init__(self, value: str | None, env: str = "INTENT_SEMANTIC") -> None:
        self.value = value
        self.env = env
        self.old = None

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


# ------------------------------------------------------------
# 造状态（只走 StateStore 既有写口）
# ------------------------------------------------------------
def scene_state(*, item_name: str = "铜牌", item_scene: str = "in_scene",
                current_place: str = "旧宅门厅") -> tuple[StateStore, dict]:
    state = StateStore()
    state.register_type("clock")
    state.set_data("clock", "now",
                   {"day": 1, "slot": "夜晚", "place": current_place})
    pid = state.create_entity("place", {"core": {"name": current_place}})
    other_pid = state.create_entity("place", {"core": {"name": "别处"}})
    scene_id = pid if item_scene == "in_scene" else (
        other_pid if item_scene == "other" else item_scene)
    item_id = state.create_entity(
        "item", {"core": {"name": item_name},
                 "placement": {"scene_id": scene_id}})
    pc_id = state.create_entity(
        "pc", {"core": {"name": "林久", "possessions": []}})
    return state, {"place": pid, "other_place": other_pid,
                   "item": item_id, "pc": pc_id}


def possessions_of(state: StateStore, pc_id: str) -> list[str]:
    ent = state.get_entity(pc_id) or {}
    return list(((ent.get("data") or {}).get("core") or {})
                .get("possessions") or [])


def entity_ids(state: StateStore) -> list[str]:
    return sorted(str(e.get("id")) for e in state.list_entities(only_world=False))


def run_apply(state, llm, player_input, round_no=7, trace=None):
    return asyncio.run(game_loop._maybe_apply_semantic_intent(
        state, llm, player_input, round_no, trace=trace))


# ============================================================
# 1. 解析 / fork / 坏 JSON / 异常 / 无 state 写入
# ============================================================
def test_parse_and_fork() -> None:
    print("-- 解析 / fork / 坏 JSON --")
    text = proposal_text()
    parent = FakeLLM(text)
    got = asyncio.run(sem.extract_intent(parent, "我把铜牌揣进内袋。"))
    check("v2 结构化抽取：intent/action/modality/confidence",
          got.get("intent") == "action"
          and got.get("action") == {"kind": "acquire", "verb": "揣进",
                                    "target": "铜牌"}
          and got.get("modality") == "asserted"
          and abs(float(got.get("confidence")) - 0.95) < 1e-9,
          repr(got))
    check("fork：调用落在子实例，主实例零调用",
          len(parent.calls) == 0 and len(parent.forks) == 1
          and len(parent.forks[0].calls) == 1,
          f"parent={len(parent.calls)} forks={len(parent.forks)}")
    check("fork：主 KP assistant_text / collected_tool_calls 未被污染",
          parent.assistant_text == "主 KP 尚未生成"
          and parent.collected_tool_calls == [{"id": "keep-main"}],
          repr((parent.assistant_text, parent.collected_tool_calls)))
    msgs = parent.forks[0].calls[0]["messages"]
    check("消息：玩家原文在 system，最后一条 user 不含玩家原文（不抢主剧本）",
          "我把铜牌揣进内袋。" in str(msgs[0].get("content"))
          and "我把铜牌揣进内袋。" not in str(msgs[-1].get("content")),
          repr(msgs))

    # 坏 JSON / 缺字段 / 非对象 / 越界 confidence
    check("坏 JSON 返回空", sem.parse_proposal("not json") == {})
    check("截断 JSON 返回空", sem.parse_proposal('{"intent": "action"') == {})
    check("缺 modality 返回空",
          sem.parse_proposal(proposal_text(omit=("modality",))) == {})
    check("非法 intent 返回空",
          sem.parse_proposal(proposal_text(intent="bogus")) == {})
    check("非法 modality 返回空",
          sem.parse_proposal(proposal_text(modality="guess")) == {})
    check("confidence 非法 → 0.0",
          sem.parse_proposal(proposal_text(confidence="abc"))
          .get("confidence") == 0.0)
    check("代码围栏 JSON 可解析",
          sem.parse_proposal("```json\n" + proposal_text() + "\n```")
          .get("action", {}).get("target") == "铜牌")

    # 异常 / fork 失败 → 返回空，不抛
    err = FakeLLM(error=RuntimeError("llm-boom-原文"))
    check("LLM 异常 → 返回空且不抛",
          asyncio.run(sem.extract_intent(err, "我把铜牌揣进内袋。")) == {})
    fork_err = FakeLLM(text, fork_raises=True)
    check("fork 异常 → 返回空且不抛",
          asyncio.run(sem.extract_intent(fork_err, "我把铜牌揣进内袋。")) == {})
    check("空输入 / 无 LLM → 返回空",
          asyncio.run(sem.extract_intent(FakeLLM(text), "   ")) == {}
          and asyncio.run(sem.extract_intent(None, "拿铜牌")) == {})

    # 无 state 写入：抽取前后 state 快照一致
    state, _ids = scene_state()
    before = state.snapshot()
    asyncio.run(sem.extract_intent(FakeLLM(text), "我把铜牌揣进内袋。"))
    check("抽取不写 state（快照逐项相等）", state.snapshot() == before)


# ============================================================
# 2. 有效目标（已登记铜牌，玩家“揣进”）→ 经 take_intent 成功
# ============================================================
def test_valid_target_acquires() -> None:
    print("-- 有效目标：已登记且在当前场景 --")
    for verb in ("揣进", "塞进", "放进"):
        state, ids = scene_state(item_name="铜牌")
        before_ids = entity_ids(state)
        llm = FakeLLM(proposal_text(verb=verb, target="铜牌"))
        trace = Trace()
        res = run_apply(state, llm, "我把铜牌揣进外套内袋。", 7, trace)
        check(f"有效目标（{verb}）：applied=True / PC 物品栏含铜牌",
              res.get("applied") is True
              and possessions_of(state, ids["pc"]) == [ids["item"]],
              f"res={res!r} poss={possessions_of(state, ids['pc'])}")
        check(f"有效目标（{verb}）：不登记新物品（实体集合不变）",
              entity_ids(state) == before_ids,
              f"{before_ids} -> {entity_ids(state)}")
        check(f"有效目标（{verb}）：trace 有 intent_semantic + event_id",
              any(t[1] == "intent_semantic" and "event_id=" in str(t[2])
                  and "target=铜牌" in str(t[2]) for t in trace.calls),
              str(trace.calls))
        check(f"有效目标（{verb}）：TAKE_VERBS 未被扩表",
              verb not in TAKE_VERBS and "揣" not in TAKE_VERBS
              and "塞进" not in TAKE_VERBS and "放进" not in TAKE_VERBS,
              str(TAKE_VERBS))


# ============================================================
# 3. 未登记目标 / 不在场景 → 零状态变化
# ============================================================
def test_unregistered_target_zero_write() -> None:
    print("-- 未登记目标 / 不在场景 --")
    # 3a. 完全未登记
    state, _ids = scene_state(item_name="铜牌")
    before = state.snapshot()
    before_ids = entity_ids(state)
    llm = FakeLLM(proposal_text(target="银钥匙"))
    trace = Trace()
    res = run_apply(state, llm, "我把银钥匙揣进外套内袋。", 7, trace)
    check("未登记目标：拒绝、零状态写入",
          res.get("applied") is not True and state.snapshot() == before,
          f"res={res!r}")
    check("未登记目标：不登记新物品（实体集合不变）",
          entity_ids(state) == before_ids, str(entity_ids(state)))
    check("未登记目标：拒绝原因 item_not_in_scene 留 trace",
          any(t[1] == "intent_semantic" and "item_not_in_scene" in str(t[2])
              for t in trace.calls), str(trace.calls))

    # 3b. 场景里有已登记铜牌，但 LLM target 是未登记的银钥匙：
    #     不得拿玩家全文/其他物品兜底换目标
    state2, _ids2 = scene_state(item_name="铜牌")
    before2 = state2.snapshot()
    res2 = run_apply(state2, FakeLLM(proposal_text(target="银钥匙")),
                     "我把银钥匙和铜牌一起揣进内袋。", 7)
    check("未登记 target + 全文含已登记铜牌：仍拒绝、零写入",
          res2.get("applied") is not True and state2.snapshot() == before2,
          f"res={res2!r}")

    # 3c. 已登记但不在当前场景
    state3, ids3 = scene_state(item_name="铜牌", item_scene="other")
    before3 = state3.snapshot()
    res3 = run_apply(state3, FakeLLM(proposal_text(target="铜牌")),
                     "我把铜牌揣进外套内袋。", 7)
    check("已登记但不在当前场景：拒绝、零写入",
          res3.get("applied") is not True and state3.snapshot() == before3
          and possessions_of(state3, ids3["pc"]) == [],
          f"res={res3!r}")


# ============================================================
# 4. 假设 / 否定 / 回想 / 查看 → 不 acquire
# ============================================================
def test_non_acquire_modalities() -> None:
    print("-- 假设 / 否定 / 回想 / 查看 --")
    variants = (
        ("假设", proposal_text(modality="hypothetical")),
        ("否定", proposal_text(modality="negated")),
        ("回想", proposal_text(intent="claim", kind="other", verb="记得",
                               target="铜牌", modality="asserted")),
        ("查看", proposal_text(kind="observe", verb="照", target="铜牌")),
        ("内心", proposal_text(modality="thought")),
        ("空目标", proposal_text(target="")),
        ("丢弃", proposal_text(kind="drop", verb="丢", target="铜牌")),
    )
    for label, text in variants:
        state, ids = scene_state(item_name="铜牌")
        before = state.snapshot()
        trace = Trace()
        res = run_apply(state, FakeLLM(text), "我看了看铜牌。", 7, trace)
        check(f"{label}：不 acquire、零状态写入",
              res.get("applied") is not True
              and state.snapshot() == before
              and possessions_of(state, ids["pc"]) == [],
              f"res={res!r} poss={possessions_of(state, ids['pc'])}")


# ============================================================
# 5. 失败 / 异常只 trace，不阻断；开关 INTENT_SEMANTIC
# ============================================================
def test_failure_and_switch() -> None:
    print("-- 失败 / 异常 / 开关 --")
    state, _ids = scene_state()
    before = state.snapshot()
    trace = Trace()
    res = run_apply(state, FakeLLM("这不是 JSON"), "我把铜牌揣进内袋。",
                    7, trace)
    check("坏 JSON：返回空、零写入、trace 有 skip",
          res == {} and state.snapshot() == before
          and any(t[1] == "intent_semantic" and "reason=empty" in str(t[2])
                  for t in trace.calls),
          f"res={res!r} trace={trace.calls}")

    # 抽取函数本身抛异常（人为注入）→ 只 trace、不抛、零写入
    orig_extract = sem.extract_intent

    async def _boom(*_a, **_k):
        raise RuntimeError("extract-boom-原文")

    sem.extract_intent = _boom
    try:
        trace2 = Trace()
        res2 = run_apply(state, FakeLLM(""), "我把铜牌揣进内袋。", 8, trace2)
    finally:
        sem.extract_intent = orig_extract
    check("抽取异常：只 trace failed、不抛、零写入",
          res2 == {} and state.snapshot() == before
          and any(t[1] == "intent_semantic" and "failed" in str(t[2])
                  and "RuntimeError" in str(t[2]) for t in trace2.calls),
          f"res={res2!r} trace={trace2.calls}")

    # 开关显式 0：零调用、零 trace
    llm3 = FakeLLM(proposal_text(target="铜牌"))
    trace3 = Trace()
    with EnvSwitch("0"):
        res3 = run_apply(state, llm3, "我把铜牌揣进内袋。", 9, trace3)
    check("开关 0：零调用、零 trace、零写入",
          res3 == {} and llm3.calls == [] and llm3.forks == []
          and trace3.calls == [] and state.snapshot() == before,
          f"calls={llm3.calls} trace={trace3.calls}")

    # 触发条件：正则无 attempt + 真实模式；mock / 开关关不触发
    with EnvSwitch(None):
        old_mock = game_loop.mock_enabled
        try:
            game_loop.mock_enabled = lambda: False
            check("触发：正则无 attempt（narrative）→ True",
                  game_loop._semantic_intent_trigger(
                      {"modes": ["narrative"], "items": []}) is True)
            check("触发：正则含 attempt → False",
                  game_loop._semantic_intent_trigger(
                      {"modes": ["attempt"], "items": []}) is False)
            game_loop.mock_enabled = lambda: True
            check("触发：mock 模式不发起后台语义调用 → False",
                  game_loop._semantic_intent_trigger(
                      {"modes": ["narrative"], "items": []}) is False)
        finally:
            game_loop.mock_enabled = old_mock
        with EnvSwitch("0"):
            game_loop.mock_enabled = lambda: False
            try:
                check("触发：INTENT_SEMANTIC=0 → False",
                      game_loop._semantic_intent_trigger(
                          {"modes": ["narrative"], "items": []}) is False)
            finally:
                game_loop.mock_enabled = old_mock


# ============================================================
# 5b. 整轮接线：非 mock 条件下 LLM 提案 → take_intent
# ============================================================
def test_full_round_semantic_acquire_e2e() -> None:
    print("-- 整轮接线：非 mock 条件 --")
    import config
    obs = config.TUNABLE.setdefault("observability", {})
    old_obs = obs.get("enabled")
    obs["enabled"] = False
    from config import ERROR_HINTS
    import engine.llm_client as _llm
    from engine.llm_client import LLMClient
    from coc import inventory
    from coc import take_intent as take_mod
    from coc.assembly import build_coc_engine
    from coc.module_registry import MODULE_CLASSES

    old_engine_mock = getattr(_llm, "ENGINE_MOCK", None)
    _llm.ENGINE_MOCK = "1"

    async def backend(client, messages):
        joined = "\n".join(str(m.get("content") or "") for m in messages)
        if "语义意图抽取器" in joined:
            text = proposal_text(target="铜牌")
        else:
            text = "你把它揣进了内袋。"
        async for ev in client.emit(text):
            yield ev

    async def _run():
        with tempfile.TemporaryDirectory(prefix="intent-semantic-e2e-",
                                         ignore_cleanup_errors=True) as tmp:
            engine = build_coc_engine(
                llm=LLMClient(mock_backend=backend, error_hints=ERROR_HINTS),
                saves_dir=tmp)
            for cls in MODULE_CLASSES:
                mod = cls()
                mod.default_enabled = True
                engine.register_module(mod)
            engine.get_module("module_config_parser").load_config()
            stats = engine.rules.roll_stats()
            sid = engine.new_game({
                "name": "林远", "age": 27, "gender": "男",
                "bg": "来查访叔父死因的记者",
                "attributes": stats["attributes"],
                "skills": {**engine.rules.cfg["skills"]["defaults"],
                           "侦查": 50},
            })
            engine.state.create_entity(
                "place", {"core": {"name": "旧宅门厅"}},
                source="test_fixture")
            engine.state.register_type("clock")
            now = dict(engine.state.get_data("clock", "now", {}) or {})
            now["place"] = "旧宅门厅"
            engine.state.set_data("clock", "now", now)
            scene_id, scene_name = take_mod._current_scene(engine.state)
            item_id = engine.state.create_entity(
                "item", {"core": {"name": "铜牌"},
                         "placement": {"scene_id": scene_id or scene_name}},
                source="test_fixture")
            sess = engine.sessions.load(sid)
            engine.sessions.save(
                sid, state_snapshot=engine.state.snapshot(),
                history=sess.get("history") or [],
                switches=sess.get("switches") or {},
                meta=sess.get("meta") or {},
                display=sess.get("display") or [])
            before_items = sorted(
                str(e.get("id")) for e in engine.state.list_entities(
                    only_world=False) if e.get("type") == "item")
            old_mock = game_loop.mock_enabled
            game_loop.mock_enabled = lambda: False
            try:
                events = []
                async for ev in engine.process_round(
                        sid, "我把铜牌揣进内袋。"):
                    events.append(ev)
            finally:
                game_loop.mock_enabled = old_mock
            pc = next((e for e in engine.state.list_entities()
                       if e.get("type") == "pc"), None)
            owned = bool(pc) and item_id in inventory.ids(pc)
            kinds = [e.get("type") for e in events]
            trace = next((e.get("trace") or [] for e in events
                          if e.get("type") == "round_end"), [])
            after_items = sorted(
                str(e.get("id")) for e in engine.state.list_entities(
                    only_world=False) if e.get("type") == "item")
            return owned, kinds, trace, before_items, after_items

    try:
        owned, kinds, trace, before_items, after_items = asyncio.run(_run())
    finally:
        if old_engine_mock is not None:
            _llm.ENGINE_MOCK = old_engine_mock
        if old_obs is None:
            obs.pop("enabled", None)
        else:
            obs["enabled"] = old_obs
    check("整轮：LLM 提案（揣进/铜牌）经 take_intent 入栏",
          owned is True, f"owned={owned} kinds={kinds}")
    check("整轮：round_end trace 有 intent_semantic + event_id",
          any(t.get("event") == "intent_semantic"
              and "event_id=" in str(t.get("detail") or "")
              for t in trace),
          str([t for t in trace if t.get("event") == "intent_semantic"]))
    check("整轮：正常收尾（done、无 error）",
          "done" in kinds and "error" not in kinds, str(kinds))
    check("整轮：不登记新物品（item 实体集合不变）",
          before_items == after_items,
          f"{before_items} -> {after_items}")


# ============================================================
# 6. 写面 / 接线静态检查
# ============================================================
def _called_names(source: str) -> set[str]:
    tree = ast.parse(source)
    names: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Call):
            fn = node.func
            if isinstance(fn, ast.Name):
                names.add(fn.id)
            elif isinstance(fn, ast.Attribute):
                names.add(fn.attr)
    return names


def test_wiring_and_write_surface() -> None:
    print("-- 写面 / 接线 --")
    sem_src = (ROOT / "engine" / "intent_semantic.py").read_text(encoding="utf-8")
    sem_tree = ast.parse(sem_src)
    imports = set()
    for node in ast.walk(sem_tree):
        if isinstance(node, ast.Import):
            imports.update(a.name.split(".")[0] for a in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            imports.add(node.module.split(".")[0])
    check("intent_semantic：只读（无 StateStore/coc/写模块 import）",
          imports <= {"__future__", "json", "math", "engine"},
          str(imports))
    sem_calls = _called_names(sem_src)
    check("intent_semantic：无状态/登记/物品栏写调用",
          not ({"set_data", "create_entity", "update_entity", "register_type",
                "ensure_owned", "append_event", "apply_event"} & sem_calls),
          str(sorted(sem_calls)))

    loop_src = (ROOT / "engine" / "game_loop.py").read_text(encoding="utf-8")
    check("game_loop：语义提案 helper 调用点唯一且受触发条件保护",
          loop_src.count("await _maybe_apply_semantic_intent(\n") == 1
          and "if _semantic_intent_trigger(_route_result):" in loop_src,
          f"count={loop_src.count('await _maybe_apply_semantic_intent(')}")
    check("game_loop：engine/ 顶层零 coc import（语义模块局部 import）",
          not re.findall(r"^(?:from|import)\s+coc\b", loop_src, flags=re.M)
          and "from engine.intent_semantic import extract_intent" in loop_src)
    helper_src = inspect.getsource(
        game_loop._maybe_apply_semantic_intent)
    helper_calls = _called_names(helper_src)
    check("game_loop：语义落地只经 take_intent.handle_take，不新增写口",
          "handle_take" in helper_calls
          and not ({"set_data", "create_entity", "update_entity",
                    "register_type", "ensure_owned", "apply_event"}
                   & helper_calls),
          str(sorted(helper_calls)))
    helper_tree = ast.parse(helper_src)
    helper_imports: set[str] = set()
    for node in ast.walk(helper_tree):
        if isinstance(node, ast.ImportFrom) and node.module:
            helper_imports.add(node.module)
        elif isinstance(node, ast.Import):
            helper_imports.update(a.name for a in node.names)
    check("game_loop：语义路径只 import extract_intent 与 take_intent",
          helper_imports == {"engine.intent_semantic", "coc.take_intent"},
          str(sorted(helper_imports)))
    check("语义路径传 text=\"\"（不拿玩家全文换目标）",
          'text=""' in helper_src)


def main() -> int:
    test_parse_and_fork()
    test_valid_target_acquires()
    test_unregistered_target_zero_write()
    test_non_acquire_modalities()
    test_failure_and_switch()
    test_full_round_semantic_acquire_e2e()
    test_wiring_and_write_surface()
    passed = sum(1 for _n, ok, _d in RESULTS if ok)
    total = len(RESULTS)
    print(f"结果：{passed}/{total} 通过")
    return 0 if passed == total else 1


if __name__ == "__main__":
    raise SystemExit(main())
