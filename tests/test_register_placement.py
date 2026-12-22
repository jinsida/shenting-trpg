# -*- coding: utf-8 -*-
"""统一出现事件测试（约定 2026-12-12）。

覆盖：
  1. 有当前场景 + 登记 world NPC → ``data.placement.scene_id`` 有值，
     ``npc_location`` = present，``last_known_place`` = 场景名（两张投影同一次写）；
  2. 无当前场景（无 place / 未登记地名 / 对不上 place 实体）→ placement 空，
     ``npc_location`` = **unknown**（不冒充 present）；旧档「无记录=默认 present」不适用；
  3. 已有坐标 → 不覆盖（同名确认 / 补写入口幂等；只补空）；
  4. placement 写失败 → 无 present（事务回滚后显式 unknown），placement 仍空；
  5. 同名确认、待确认转正、正式登记三处只经 ``_record_appearance`` 一个入口；
  6. 不变量：任何 NPC 都不出现「present + 空坐标」组合；
  7. item / place / unknown / 场外氛围 NPC 按现有语义不写坐标、不写位置账本。

运行：``python -X utf8 -B tests/test_register_placement.py``
只读既有模块行为，不依赖伴侣实现、不写目标树（observability 关、saves 落临时目录）。
"""
from __future__ import annotations

import asyncio
import sys
import tempfile
import types
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import config  # noqa: E402

# 观测埋点默认写 <tree>/logs/observability；测试只允许临时目录产物。
try:
    config.TUNABLE.setdefault("observability", {})["enabled"] = False
except Exception:      # noqa: BLE001 - 关不掉也不影响判定（只多落日志）
    pass

from engine.llm_client import LLMClient  # noqa: E402
from coc import coc_mock, content_sampling  # noqa: E402
from coc import entity_model  # noqa: E402
from coc.assembly import build_coc_engine  # noqa: E402
from coc.module_registry import MODULE_CLASSES  # noqa: E402
from coc.structured_extraction import normalize_etype  # noqa: E402

RESULTS: list[tuple[str, bool, str]] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    RESULTS.append((name, bool(ok), detail))
    if ok:
        print(f"  [PASS] {name}")
    else:
        print(f"  [FAIL] {name}" + (f" | {detail}" if detail else ""))


# ---------------------------------------------------------------- 夹具
def _clear_seed_scene(engine) -> None:
    """清掉 new_game seed 的初始 place/clock.place/scene.active。

 旧测试前提是新局无场景；seed 初始化后只在准备阶段
    还原这一前提，不改产品行为与任何断言。
    """
    for ent in list(engine.state.list_entities(only_world=False)):
        if ent.get("type") == "place":
            engine.state.delete_entity(ent["id"])
    if "clock" in engine.state.list_types():
        now = dict(engine.state.get_data("clock", "now", {}) or {})
        if "place" in now:
            now.pop("place", None)
            engine.state.set_data("clock", "now", now, source="test")
    if "scene" in engine.state.list_types():
        engine.state.clear_data("scene", source="test")


def _build_engine(tmp: str):
    engine = build_coc_engine(
        llm=LLMClient(mock_backend=coc_mock.mock_stream,
                      error_hints=config.ERROR_HINTS,
                      sample_hooks=(content_sampling.log_content_sample,)),
        saves_dir=tmp,
    )
    for cls in MODULE_CLASSES:
        mod = cls()
        mod.default_enabled = True
        engine.register_module(mod)
    engine.get_module("module_config_parser").load_config()
    stats = engine.rules.roll_stats()
    engine.new_game({
        "name": "林远", "age": 27, "gender": "男",
        "bg": "来查访旧案的记者",
        "attributes": stats["attributes"],
        "skills": {**engine.rules.cfg["skills"]["defaults"],
                   "侦查": 50, "聆听": 50, "图书馆使用": 50},
    })
    _clear_seed_scene(engine)
    return engine


def _make_place(engine, name: str, brief: str = "测试地点") -> str:
    return engine.state.create_entity(
        "place", {"core": {"name": name, "brief": brief}}, source="test")


def _set_clock_place(engine, place: str) -> None:
    now = dict(engine.state.get_data("clock", "now", {}) or {})
    now["place"] = place
    engine.state.set_data("clock", "now", now, source="test")


def _seed_temp(engine, text: str) -> None:
    """临时记忆已有该名称 → register_entity 走「软性提取升级」合法来源。"""
    temp = list(engine.state.get_data("extraction", "temp", []) or [])
    temp.append({"id": f"temp_{len(temp) + 1}", "round": 0,
                 "kind": "note_temp", "text": text})
    engine.state.set_data("extraction", "temp", temp, source="test")


def _spy_loc_write(engine):
    mod = engine.get_module("structured_extraction")
    calls: list[tuple] = []
    orig = mod._loc_write

    def wrapped(ctx, npc_id, status, place=""):
        calls.append((npc_id, status, place))
        return orig(ctx, npc_id, status, place)

    mod._loc_write = wrapped
    return mod, calls


async def _register(engine, name: str, etype: str, scope: str = "world") -> dict:
    return await engine.gateway.execute("gen__register_entity", {
        "name": name, "etype": etype, "brief": f"{name}（测试）", "scope": scope})


def _placement(engine, eid: str) -> dict:
    return entity_model.get_placement(engine.state, eid)


def _loc(engine, eid: str) -> dict:
    return ((engine.state.get_data("npc_location", "locations", {}) or {}).get(eid) or {})


def _seed_pending(engine, name: str, etype: str = "npc", refs: int = 2) -> None:
    """直接种一条待确认实体（引用已达标）→ 供 ``_try_upgrade`` 直测转正路径。"""
    temp = list(engine.state.get_data("extraction", "temp", []) or [])
    temp.append({"id": f"temp_{len(temp) + 1}", "round": 0,
                 "kind": "pending_entity", "name": name, "etype": etype,
                 "brief": f"{name}（待确认）", "status": "pending", "refs": refs})
    engine.state.set_data("extraction", "temp", temp, source="test")


def _upgrade(engine, name: str) -> dict | None:
    """直调转正入口（on_round_end 内同一函数），返回转正后的实体。"""
    mod = engine.get_module("structured_extraction")
    ctx_stub = types.SimpleNamespace(state=engine.state, bus=engine.bus)
    mod._try_upgrade(ctx_stub, name)
    return engine.state.find_entity_by_name(name)


def _ctx_stub(engine):
    return types.SimpleNamespace(state=engine.state, bus=engine.bus)


def _fail_set_placement(entity_model_mod):
    """临时把 set_placement 换成必抛；返回 restore 函数。"""
    orig = entity_model_mod.set_placement

    def boom(state, entity_id, **kw):
        raise RuntimeError("mock placement failure")

    entity_model_mod.set_placement = boom

    def restore():
        entity_model_mod.set_placement = orig

    return restore


# ---------------------------------------------------------------- 用例
async def case_npc_with_scene(tmp: str) -> None:
    engine = _build_engine(tmp)
    place_id = _make_place(engine, "六号房")
    _set_clock_place(engine, "六号房")
    _seed_temp(engine, "老板娘")
    mod, loc_calls = _spy_loc_write(engine)

    set_calls: list[dict] = []
    orig_set = entity_model.set_placement

    def set_spy(state, entity_id, **kw):
        set_calls.append({"entity_id": entity_id, **kw})
        return orig_set(state, entity_id, **kw)

    entity_model.set_placement = set_spy
    try:
        res = await _register(engine, "老板娘", "npc")
    finally:
        entity_model.set_placement = orig_set

    check("当前场景 + 登记 NPC → 登记成功", res.get("status") == "registered", str(res)[:200])
    npc_id = res.get("entity_id", "")
    pl = _placement(engine, npc_id)
    rec = _loc(engine, npc_id)
    check("当前场景 + 登记 NPC → placement.scene_id 有值", pl.get("scene_id") == place_id,
          f"scene_id={pl.get('scene_id')!r} place={place_id!r}")
    check("placement.coord 同步为 scene 段", pl.get("coord") == place_id, str(pl))
    check("placement.identity_key = coord#entity_id",
          pl.get("identity_key") == f"{place_id}#{npc_id}", str(pl.get("identity_key")))
    check("npc_location = present（同一次出现事件）", rec.get("status") == "present", str(rec))
    check("npc_location.last_known_place = 场景名", rec.get("last_known_place") == "六号房",
          str(rec))
    check("present + 坐标非空（不是 present + 空坐标组合）",
          rec.get("status") == "present" and bool(pl.get("scene_id")), f"{rec} {pl}")
    check("_loc_write 恰好被调用一次", len(loc_calls) == 1, str(loc_calls))
    check("_loc_write 的调用方仍是登记路径（present + 场景名）",
          bool(loc_calls) and loc_calls[0][1] == "present"
          and loc_calls[0][2] == "六号房", str(loc_calls))
    check("坐标只经 entity_model.set_placement（唯一写点调用 1 次）",
          len(set_calls) == 1, str(set_calls))
    check("set_placement 只写 scene_id（不写 parent/importance）",
          bool(set_calls) and set_calls[0].get("scene_id") == place_id
          and set_calls[0].get("parent_id") is None, str(set_calls))
    check("登记自身未被坐标写拖红（工具无 error）", "error" not in res, str(res)[:160])


async def case_scene_only_npc(tmp: str) -> None:
    engine = _build_engine(tmp)
    _make_place(engine, "六号房")
    _set_clock_place(engine, "六号房")
    _seed_temp(engine, "路人")
    mod, loc_calls = _spy_loc_write(engine)
    res = await _register(engine, "路人", "npc", scope="scene")
    npc_id = res.get("entity_id", "")
    pl = _placement(engine, npc_id)
    check("场外氛围 NPC（scope=scene）→ 不写坐标", pl.get("scene_id") == "", str(pl))
    check("场外氛围 NPC → 不进位置账本（_loc_write 0 次）", len(loc_calls) == 0, str(loc_calls))
    check("场外氛围 NPC → 无位置记录", _loc(engine, npc_id) == {}, str(_loc(engine, npc_id)))


async def case_no_scene(tmp: str) -> None:
    engine = _build_engine(tmp)
    for name in ("船夫", "邮差", "更夫"):
        _seed_temp(engine, name)
    mod, loc_calls = _spy_loc_write(engine)

    # ① clock 无 place
    check("无当前场景：解析为「」", mod._current_scene_place_id(_ctx_stub(engine)) == "",
          repr(mod._current_scene_place_id(_ctx_stub(engine))))
    res = await _register(engine, "船夫", "npc")
    eid = res.get("entity_id", "")
    check("无当前场景（clock 无 place）→ 不写坐标",
          res.get("status") == "registered" and _placement(engine, eid).get("scene_id") == "",
          str(res)[:160] + str(_placement(engine, eid)))
    check("无当前场景 → npc_location = unknown（不是 present）",
          _loc(engine, eid).get("status") == "unknown", str(_loc(engine, eid)))

    # ② place 名未登记
    _set_clock_place(engine, "未登记的街口")
    check("未登记地名：解析为「」", mod._current_scene_place_id(_ctx_stub(engine)) == "",
          repr(mod._current_scene_place_id(_ctx_stub(engine))))
    res2 = await _register(engine, "邮差", "npc")
    eid2 = res2.get("entity_id", "")
    check("当前场景解析不到 place 实体 → 不写坐标（不猜）",
          _placement(engine, eid2).get("scene_id") == "",
          str(_placement(engine, eid2)))
    check("当前场景解析不到 place 实体 → unknown",
          _loc(engine, eid2).get("status") == "unknown", str(_loc(engine, eid2)))

    # ③ clock.now.place 指向非 place 实体
    npc = engine.state.create_entity("npc", {"core": {"name": "阿七"}}, source="test")
    _set_clock_place(engine, "阿七")
    check("clock.now.place 命中既有 npc 实体 → 解析为「」（只认 place）",
          engine.state.get_entity(npc) is not None
          and mod._current_scene_place_id(_ctx_stub(engine)) == "",
          repr(mod._current_scene_place_id(_ctx_stub(engine))))
    res3 = await _register(engine, "更夫", "npc")
    eid3 = res3.get("entity_id", "")
    check("clock.now.place 指向非 place 实体 → 不写坐标",
          _placement(engine, eid3).get("scene_id") == "",
          str(_placement(engine, eid3)))
    check("clock.now.place 指向非 place 实体 → unknown",
          _loc(engine, eid3).get("status") == "unknown", str(_loc(engine, eid3)))
    check("无场景登记全部只写 unknown（不冒充 present）",
          len(loc_calls) == 3 and all(c[1] == "unknown" and c[2] == "" for c in loc_calls),
          str(loc_calls))


async def case_no_overwrite(tmp: str) -> None:
    engine = _build_engine(tmp)
    p1 = _make_place(engine, "六号房")
    p2 = _make_place(engine, "码头")
    _set_clock_place(engine, "六号房")
    _seed_temp(engine, "老周")
    _seed_temp(engine, "阿福")
    res = await _register(engine, "老周", "npc")
    npc_id = res.get("entity_id", "")
    check("[前置] 老周登记即六号房", _placement(engine, npc_id).get("scene_id") == p1,
          str(_placement(engine, npc_id)))

    # 场景变化后再「同名确认」：已有坐标不覆盖
    _set_clock_place(engine, "码头")
    res_again = await _register(engine, "老周", "npc")
    check("同名确认路径不重写坐标（已有坐标不覆盖）",
          res_again.get("status") == "confirmed_existing"
          and _placement(engine, npc_id).get("scene_id") == p1,
          f"status={res_again.get('status')} placement={_placement(engine, npc_id)}")
    check("同名确认（已有坐标）→ npc_location 仍 present",
          _loc(engine, npc_id).get("status") == "present", str(_loc(engine, npc_id)))

    # 补坐标入口幂等：已有坐标的实体再走一次出现事件 → 坐标不动
    mod = engine.get_module("structured_extraction")
    mod._record_appearance(_ctx_stub(engine), npc_id)
    check("出现事件幂等：已有坐标不被覆盖",
          _placement(engine, npc_id).get("scene_id") == p1, str(_placement(engine, npc_id)))
    check("出现事件幂等：仍 present + 坐标非空",
          _loc(engine, npc_id).get("status") == "present"
          and bool(_placement(engine, npc_id).get("scene_id")),
          f"{_loc(engine, npc_id)} {_placement(engine, npc_id)}")

    # 新登记实体按「当前」场景取坐标（证明 scene_id 来自 clock.now.place）
    res_new = await _register(engine, "阿福", "npc")
    check("新登记 NPC 取当前场景（码头）",
          _placement(engine, res_new.get("entity_id", "")).get("scene_id") == p2,
          str(_placement(engine, res_new.get("entity_id", ""))))


async def case_confirm_fill(tmp: str) -> None:
    """同名确认 + 坐标空 + 有当前场景 → 补写当前场景坐标（账本 present + 场景名）。"""
    engine = _build_engine(tmp)
    place_id = _make_place(engine, "六号房")
    _set_clock_place(engine, "未登记的街口")   # 首登记时无可用场景 → 坐标空
    _seed_temp(engine, "门房")
    res_first = await _register(engine, "门房", "npc")
    npc_id = res_first.get("entity_id", "")
    check("[同名确认前置] 无场景登记成功且坐标为空",
          res_first.get("status") == "registered"
          and _placement(engine, npc_id).get("scene_id") == "",
          f"status={res_first.get('status')} placement={_placement(engine, npc_id)}")
    check("[同名确认前置] 无场景登记后 npc_location = unknown",
          _loc(engine, npc_id).get("status") == "unknown", str(_loc(engine, npc_id)))

    _set_clock_place(engine, "六号房")
    mod, loc_calls = _spy_loc_write(engine)
    set_calls: list[dict] = []
    orig_set = entity_model.set_placement

    def set_spy(state, entity_id, **kw):
        set_calls.append({"entity_id": entity_id, **kw})
        return orig_set(state, entity_id, **kw)

    entity_model.set_placement = set_spy
    try:
        res = await _register(engine, "门房", "npc")
    finally:
        entity_model.set_placement = orig_set

    check("同名确认 → status=confirmed_existing",
          res.get("status") == "confirmed_existing", str(res)[:200])
    check("同名确认 + 坐标空 → placement.scene_id = 当前场景",
          _placement(engine, npc_id).get("scene_id") == place_id,
          f"scene_id={_placement(engine, npc_id).get('scene_id')!r} place={place_id!r}")
    check("同名确认补坐标只经 entity_model.set_placement 一次",
          len(set_calls) == 1 and set_calls[0].get("scene_id") == place_id,
          str(set_calls))
    check("同名确认 → present + 场景名（两张投影同一次写）",
          _loc(engine, npc_id).get("status") == "present"
          and _loc(engine, npc_id).get("last_known_place") == "六号房",
          str(_loc(engine, npc_id)))
    check("同名确认账本仍只 _loc_write 一次（present + 场景名）",
          len(loc_calls) == 1 and loc_calls[0][1] == "present"
          and loc_calls[0][2] == "六号房", str(loc_calls))


async def case_confirm_no_overwrite(tmp: str) -> None:
    """同名确认 + 已有坐标 → 不覆盖（set_placement 0 次）。"""
    engine = _build_engine(tmp)
    p1 = _make_place(engine, "六号房")
    p2 = _make_place(engine, "码头")
    _set_clock_place(engine, "六号房")
    _seed_temp(engine, "老周")
    res = await _register(engine, "老周", "npc")
    npc_id = res.get("entity_id", "")
    check("[同名确认不覆盖前置] 老周登记即六号房",
          _placement(engine, npc_id).get("scene_id") == p1,
          str(_placement(engine, npc_id)))

    _set_clock_place(engine, "码头")
    set_calls: list[dict] = []
    orig_set = entity_model.set_placement

    def set_spy(state, entity_id, **kw):
        set_calls.append({"entity_id": entity_id, **kw})
        return orig_set(state, entity_id, **kw)

    entity_model.set_placement = set_spy
    try:
        res_again = await _register(engine, "老周", "npc")
    finally:
        entity_model.set_placement = orig_set

    check("同名确认（已有坐标）→ status=confirmed_existing",
          res_again.get("status") == "confirmed_existing", str(res_again)[:200])
    check("同名确认已有坐标 → 不被当前场景覆盖",
          _placement(engine, npc_id).get("scene_id") == p1,
          f"placement={_placement(engine, npc_id)} p1={p1!r}")
    check("同名确认已有坐标 → set_placement 0 次",
          len(set_calls) == 0, str(set_calls))
    check("同名确认已有坐标 → 仍 present + 坐标非空（不出现 present+空坐标）",
          _loc(engine, npc_id).get("status") == "present"
          and _placement(engine, npc_id).get("scene_id") == p1,
          f"{_loc(engine, npc_id)} {_placement(engine, npc_id)}")


async def case_confirm_no_scene(tmp: str) -> None:
    """同名确认 + 无当前场景 → 不写坐标，账本 unknown（不冒充 present）。"""
    engine = _build_engine(tmp)
    _seed_temp(engine, "更夫")
    res = await _register(engine, "更夫", "npc")     # clock 无 place
    npc_id = res.get("entity_id", "")
    check("[同名确认无场景前置] 登记成功且坐标为空",
          res.get("status") == "registered"
          and _placement(engine, npc_id).get("scene_id") == "",
          f"status={res.get('status')} placement={_placement(engine, npc_id)}")

    mod, loc_calls = _spy_loc_write(engine)
    set_calls: list[dict] = []
    orig_set = entity_model.set_placement

    def set_spy(state, entity_id, **kw):
        set_calls.append({"entity_id": entity_id, **kw})
        return orig_set(state, entity_id, **kw)

    entity_model.set_placement = set_spy
    try:
        res_again = await _register(engine, "更夫", "npc")
    finally:
        entity_model.set_placement = orig_set

    check("同名确认（无场景）→ status=confirmed_existing",
          res_again.get("status") == "confirmed_existing", str(res_again)[:200])
    check("同名确认无当前场景 → 不写坐标",
          _placement(engine, npc_id).get("scene_id") == "",
          str(_placement(engine, npc_id)))
    check("同名确认无当前场景 → set_placement 0 次",
          len(set_calls) == 0, str(set_calls))
    check("同名确认无场景 → 账本写 unknown（不是 present）",
          len(loc_calls) == 1 and loc_calls[0][1] == "unknown"
          and loc_calls[0][2] == "", str(loc_calls))
    check("同名确认无场景 → npc_location = unknown 且坐标空",
          _loc(engine, npc_id).get("status") == "unknown"
          and _placement(engine, npc_id).get("scene_id") == "",
          f"{_loc(engine, npc_id)} {_placement(engine, npc_id)}")


async def case_other_types(tmp: str) -> None:
    engine = _build_engine(tmp)
    _make_place(engine, "码头")
    _set_clock_place(engine, "码头")
    for name in ("手电筒", "仓库"):
        _seed_temp(engine, name)
    res_item = await _register(engine, "手电筒", "item")
    res_place = await _register(engine, "仓库", "place")
    res_unk = await _register(engine, "黑影", "unknown")
    for label, res in (("item", res_item), ("place", res_place), ("unknown", res_unk)):
        eid = res.get("entity_id", "")
        pl = _placement(engine, eid)
        check(f"{label} 登记不写场景坐标（按现有语义不猜）",
              pl.get("scene_id") == "", f"type={label} placement={pl} status={res.get('status')}")
        check(f"{label} 登记不写位置账本", _loc(engine, eid) == {},
              f"type={label} loc={_loc(engine, eid)}")


async def case_person_alias(tmp: str) -> None:
    """etype=person 别名（约定 2026-12-13）：

    tool schema 放行 person → handler 归一 npc → 世界 NPC 登记 + 出现事件。
    其余非法 type 仍 unknown（handler 口径）、schema 仍拒（形状口径）。
    """
    engine = _build_engine(tmp)
    place_id = _make_place(engine, "六号房")
    _set_clock_place(engine, "六号房")
    _seed_temp(engine, "老板娘")

    spec = next((t for t in engine.gateway.list_tools()
                 if t.get("name") == "gen__register_entity"), {})
    enum = (((spec.get("parameters") or {}).get("properties") or {})
            .get("etype", {}).get("enum") or [])
    check("schema etype.enum 含 person", "person" in enum, str(enum))

    mod = engine.get_module("structured_extraction")
    appearances: list[str] = []
    orig_appear = mod._record_appearance

    def appear_spy(ctx, ent_id):
        appearances.append(ent_id)
        return orig_appear(ctx, ent_id)

    traces: list[tuple] = []
    orig_trace = engine.bus.trace

    def trace_spy(*args, **kwargs):
        traces.append(tuple(args))
        return orig_trace(*args, **kwargs)

    mod._record_appearance = appear_spy
    engine.bus.trace = trace_spy
    try:
        res = await _register(engine, "老板娘", "person")
    finally:
        mod._record_appearance = orig_appear
        engine.bus.trace = orig_trace

    eid = str(res.get("entity_id") or "")
    ent = engine.state.get_entity(eid) if eid else None
    pl = _placement(engine, eid)
    rec = _loc(engine, eid)
    check("person 通过 schema（无参数校验错）",
          "参数校验失败" not in str(res) and "error" not in res, str(res)[:200])
    check("person 登记成功（status=registered）",
          res.get("status") == "registered" and res.get("registered") is True,
          str(res)[:200])
    check("person → 实体 type=npc（id 前缀 npc_）",
          isinstance(ent, dict) and ent.get("type") == "npc" and eid.startswith("npc_"),
          str(ent)[:160])
    check("person + world → 走出现事件（_record_appearance 恰好一次）",
          appearances == [eid], str(appearances))
    check("person + world → placement.scene_id 有值",
          pl.get("scene_id") == place_id,
          f"scene_id={pl.get('scene_id')!r} place={place_id!r}")
    check("person + world → npc_location=present（场景名）",
          rec.get("status") == "present" and rec.get("last_known_place") == "六号房",
          str(rec))
    check("person → 事件 detail 用归一 type（npc/world）",
          any(ev.get("action") == "实体登记"
              and str(ev.get("detail", "")).startswith("npc/")
              for ev in engine.state.get_events(limit=40)),
          str([(ev.get("action"), ev.get("detail"))
               for ev in engine.state.get_events(limit=40)])[:400])
    check("person → trace 用归一 type（npc/world）",
          any(len(t) >= 3 and t[0] == "structured_extraction"
              and t[1] == "register_entity" and "（npc/world）" in str(t[2])
              for t in traces),
          str(traces)[:400])
    check("person → 归一后走 npc 分支抽性格种子",
          isinstance(ent, dict) and "personality_seed" in (ent.get("data") or {}),
          str((ent or {}).get("data"))[:200])


async def case_person_scene(tmp: str) -> None:
    """person + scope=scene → 场外氛围 NPC（不写坐标、不进位置账本）。"""
    engine = _build_engine(tmp)
    _make_place(engine, "六号房")
    _set_clock_place(engine, "六号房")
    _seed_temp(engine, "路人")
    mod, loc_calls = _spy_loc_write(engine)
    res = await _register(engine, "路人", "person", scope="scene")
    eid = str(res.get("entity_id") or "")
    ent = engine.state.get_entity(eid)
    check("person/scope=scene → 登记为 npc 且 scene_only",
          isinstance(ent, dict) and ent.get("type") == "npc"
          and bool(ent.get("scene_only")), str(ent)[:160])
    check("person/scope=scene → 不写坐标",
          _placement(engine, eid).get("scene_id") == "",
          str(_placement(engine, eid)))
    check("person/scope=scene → 不进位置账本（_loc_write 0 次）",
          len(loc_calls) == 0, str(loc_calls))


async def case_etype_other_unchanged(tmp: str) -> None:
    """其他 etype 行为不变：归一函数口径 + schema 仍拒非白名单值。"""
    check("归一：person → npc", normalize_etype("person") == "npc",
          normalize_etype("person"))
    check("归一：npc/item/place/unknown 不变",
          [normalize_etype(x) for x in ("npc", "item", "place", "unknown")]
          == ["npc", "item", "place", "unknown"], "")
    check("归一：其他非法 → unknown",
          normalize_etype("monster") == "unknown"
          and normalize_etype("Person") == "unknown", "")
    check("归一：非字符串 → unknown",
          normalize_etype(None) == "unknown" and normalize_etype(3) == "unknown", "")

    engine = _build_engine(tmp)
    _seed_temp(engine, "黑影")
    res = await _register(engine, "黑影", "monster")
    check("monster 仍被 schema 拒绝（不进 handler）",
          "参数校验失败" in str(res.get("error", "")), str(res)[:200])
    check("被 schema 拒绝时不建实体",
          engine.state.find_entity_by_name("黑影") is None,
          str(engine.state.find_entity_by_name("黑影"))[:160])


async def case_placement_failure(tmp: str) -> None:
    """placement 写失败：事务回滚 → 不出现 present；显式 unknown。"""
    engine = _build_engine(tmp)
    _make_place(engine, "六号房")
    _set_clock_place(engine, "六号房")
    _seed_temp(engine, "守门人")
    _seed_pending(engine, "学徒", "npc", refs=2)
    mod, loc_calls = _spy_loc_write(engine)

    restore = _fail_set_placement(entity_model)
    try:
        res = await _register(engine, "守门人", "npc")
        ent = _upgrade(engine, "学徒")
    finally:
        restore()

    eid = res.get("entity_id", "")
    check("placement 失败 → 登记本身仍成功", res.get("status") == "registered", str(res)[:200])
    check("placement 失败 → placement 仍空",
          _placement(engine, eid).get("scene_id") == "", str(_placement(engine, eid)))
    check("placement 失败 → 无 present（显式 unknown）",
          _loc(engine, eid).get("status") == "unknown", str(_loc(engine, eid)))
    check("placement 失败 → 无 present + 空坐标组合",
          not (_loc(engine, eid).get("status") == "present"
               and not _placement(engine, eid).get("scene_id")),
          f"{_loc(engine, eid)} {_placement(engine, eid)}")
    check("placement 失败 → 回滚后不半写（账本无 present 记录）",
          all(c[1] != "present" for c in loc_calls), str(loc_calls))

    up_id = (ent or {}).get("id", "")
    check("转正 + placement 失败 → 实体已创建", ent is not None, str(ent)[:160])
    check("转正 + placement 失败 → 不写 present",
          _loc(engine, up_id).get("status") == "unknown"
          and _placement(engine, up_id).get("scene_id") == "",
          f"{_loc(engine, up_id)} {_placement(engine, up_id)}")


async def case_loc_write_failure_rolls_back_placement(tmp: str) -> None:
    """第二写（npc_location）失败：事务回滚第一写（placement），不半写。

    直接证明「两写同一事务」：placement 先落、账本写失败 → placement 必须被回滚；
    回滚后显式补写 unknown（不给「present + 空坐标」留口）。
    """
    engine = _build_engine(tmp)
    _make_place(engine, "六号房")
    _set_clock_place(engine, "六号房")
    _seed_temp(engine, "见证人")

    mod = engine.get_module("structured_extraction")
    orig_loc = mod._loc_write
    calls = {"n": 0}

    def flaky_loc_write(ctx, npc_id, status, place=""):
        calls["n"] += 1
        if calls["n"] == 1:             # 事务内那次 present 写失败
            raise RuntimeError("mock loc write failure")
        return orig_loc(ctx, npc_id, status, place)

    mod._loc_write = flaky_loc_write
    try:
        res = await _register(engine, "见证人", "npc")
    finally:
        mod._loc_write = orig_loc

    eid = res.get("entity_id", "")
    check("账本写失败 → 登记本身仍成功", res.get("status") == "registered", str(res)[:200])
    check("账本写失败 → 事务回滚：placement 未半写（仍空）",
          _placement(engine, eid).get("scene_id") == "", str(_placement(engine, eid)))
    check("账本写失败 → 回滚补 unknown（不冒充 present）",
          _loc(engine, eid).get("status") == "unknown", str(_loc(engine, eid)))
    check("账本写失败 → 补写发生在回滚之后（_loc_write 共 2 次）",
          calls["n"] == 2, str(calls))


async def case_upgrade_with_scene(tmp: str) -> None:
    """pending 转正（world NPC）→ 当前场景坐标非空；账本只写一次。"""
    engine = _build_engine(tmp)
    place_id = _make_place(engine, "六号房")
    _set_clock_place(engine, "六号房")
    _seed_pending(engine, "守夜人", "npc", refs=2)
    mod, loc_calls = _spy_loc_write(engine)

    set_calls: list[dict] = []
    orig_set = entity_model.set_placement

    def set_spy(state, entity_id, **kw):
        set_calls.append({"entity_id": entity_id, **kw})
        return orig_set(state, entity_id, **kw)

    entity_model.set_placement = set_spy
    try:
        ent = _upgrade(engine, "守夜人")
    finally:
        entity_model.set_placement = orig_set

    npc_id = (ent or {}).get("id", "")
    pl = _placement(engine, npc_id)
    check("转正：pending → 正式实体已创建", ent is not None, str(ent)[:160])
    check("转正有坐标 → placement.scene_id = 当前场景",
          pl.get("scene_id") == place_id,
          f"scene_id={pl.get('scene_id')!r} place={place_id!r}")
    check("转正坐标只经 entity_model.set_placement（唯一写点调用 1 次）",
          len(set_calls) == 1 and set_calls[0].get("scene_id") == place_id,
          str(set_calls))
    # 账本不重复：转正路径 _loc_write 恰好一次（present + 场景名）
    check("转正账本不重复：_loc_write 恰好一次（present + 场景名）",
          len(loc_calls) == 1 and loc_calls[0][1] == "present"
          and loc_calls[0][2] == "六号房", str(loc_calls))
    check("转正 → present + 坐标非空（两张投影同一次写）",
          _loc(engine, npc_id).get("status") == "present"
          and _loc(engine, npc_id).get("last_known_place") == "六号房"
          and bool(pl.get("scene_id")),
          f"{_loc(engine, npc_id)} {pl}")
    check("转正后 pending 条目已移除",
          not any(t.get("kind") == "pending_entity"
                  and t.get("name") == "守夜人"
                  for t in (engine.state.get_data("extraction", "temp", []) or [])),
          str(engine.state.get_data("extraction", "temp", []) or [])[:200])


async def case_upgrade_no_scene(tmp: str) -> None:
    """无当前场景 → 转正不写坐标；账本 unknown（不冒充 present）。"""
    engine = _build_engine(tmp)
    _seed_pending(engine, "摆渡人", "npc", refs=2)
    mod, loc_calls = _spy_loc_write(engine)
    ent = _upgrade(engine, "摆渡人")
    npc_id = (ent or {}).get("id", "")
    check("无场景转正：实体已创建", ent is not None, str(ent)[:160])
    check("无当前场景 → 转正不写坐标",
          _placement(engine, npc_id).get("scene_id") == "",
          str(_placement(engine, npc_id)))
    check("无场景转正：账本写 unknown（一次，不冒充 present）",
          len(loc_calls) == 1 and loc_calls[0][1] == "unknown",
          str(loc_calls))
    check("无场景转正 → npc_location = unknown", 
          _loc(engine, npc_id).get("status") == "unknown", str(_loc(engine, npc_id)))


async def case_upgrade_no_overwrite(tmp: str) -> None:
    """转正入口已有坐标 → 不覆盖（补写入口只补空）。"""
    engine = _build_engine(tmp)
    _make_place(engine, "六号房")
    _set_clock_place(engine, "六号房")
    _seed_pending(engine, "老更夫", "npc", refs=2)

    set_calls: list[dict] = []
    orig_get = entity_model.get_placement
    orig_set = entity_model.set_placement

    def get_spy(state, entity_id):
        # 模拟「该实体已有坐标」：出现事件读到的坐标非空 → 必须不写
        return {"scene_id": "place_999", "coord": "place_999",
                "identity_key": f"place_999#{entity_id}"}

    def set_spy(state, entity_id, **kw):
        set_calls.append({"entity_id": entity_id, **kw})
        return orig_set(state, entity_id, **kw)

    entity_model.get_placement = get_spy
    entity_model.set_placement = set_spy
    try:
        ent = _upgrade(engine, "老更夫")
    finally:
        entity_model.get_placement = orig_get
        entity_model.set_placement = orig_set

    check("已有坐标转正：实体已创建", ent is not None, str(ent)[:160])
    check("已有坐标 → 不覆盖（set_placement 0 次）",
          len(set_calls) == 0, str(set_calls))


async def case_upgrade_non_npc(tmp: str) -> None:
    """非 NPC（item）转正 → 不写坐标、不写位置账本。"""
    engine = _build_engine(tmp)
    _make_place(engine, "六号房")
    _set_clock_place(engine, "六号房")
    _seed_pending(engine, "黄铜钥匙", "item", refs=2)
    mod, loc_calls = _spy_loc_write(engine)
    ent = _upgrade(engine, "黄铜钥匙")
    eid = (ent or {}).get("id", "")
    check("非 NPC 转正：实体已创建", ent is not None, str(ent)[:160])
    check("非 NPC 转正 → 不写场景坐标",
          _placement(engine, eid).get("scene_id") == "",
          str(_placement(engine, eid)))
    check("非 NPC 转正 → 不写位置账本（_loc_write 0 次）",
          len(loc_calls) == 0, str(loc_calls))


async def case_present_always_has_coord(tmp: str) -> None:
    """不变量：任何 NPC 都不出现「present + 空坐标」组合。"""
    engine = _build_engine(tmp)
    p1 = _make_place(engine, "六号房")
    _set_clock_place(engine, "六号房")
    # 有场景登记
    _seed_temp(engine, "甲")
    res_a = await _register(engine, "甲", "npc")
    # 无场景登记（unknown）
    _set_clock_place(engine, "未登记的地方")
    _seed_temp(engine, "乙")
    res_b = await _register(engine, "乙", "npc")
    # 有场景登记 + 同名确认
    _set_clock_place(engine, "六号房")
    _seed_temp(engine, "丙")
    res_c = await _register(engine, "丙", "npc")
    await _register(engine, "丙", "npc")
    # 转正
    _seed_pending(engine, "丁", "npc", refs=2)
    _upgrade(engine, "丁")

    bad: list[str] = []
    present = 0
    unknown = 0
    for e in engine.state.list_entities(only_world=False):
        if e.get("type") != "npc":
            continue
        rec = _loc(engine, e["id"])
        pl = _placement(engine, e["id"])
        status = rec.get("status")
        scene = str(pl.get("scene_id") or "")
        if status == "present":
            present += 1
            if not scene:
                bad.append(f"{e['id']}:present+空坐标")
        elif status == "unknown":
            unknown += 1
            if scene:
                bad.append(f"{e['id']}:unknown+有坐标")
    check("不变量：不存在 present + 空坐标组合", not bad, str(bad))
    check("不变量：present 与 unknown 两类都实际出现（覆盖有效）",
          present >= 3 and unknown >= 1, f"present={present} unknown={unknown}")
    check("不变量：present 对象坐标均为当前场景",
          all(_placement(engine, e["id"]).get("scene_id") == p1
              for e in engine.state.list_entities(only_world=False)
              if e.get("type") == "npc" and _loc(engine, e["id"]).get("status") == "present"),
          str([(e["id"], _placement(engine, e["id"])) for e in
               engine.state.list_entities(only_world=False) if e.get("type") == "npc"]))


async def main() -> int:
    print("统一出现事件测试：")
    with tempfile.TemporaryDirectory(prefix="appearance-",
                                     ignore_cleanup_errors=True) as tmp:
        await case_npc_with_scene(tmp)
        await case_scene_only_npc(tmp)
        await case_no_scene(tmp)
        await case_no_overwrite(tmp)
        await case_confirm_fill(tmp)
        await case_confirm_no_overwrite(tmp)
        await case_confirm_no_scene(tmp)
        await case_other_types(tmp)
        await case_person_alias(tmp)
        await case_person_scene(tmp)
        await case_etype_other_unchanged(tmp)
        await case_placement_failure(tmp)
        await case_loc_write_failure_rolls_back_placement(tmp)
        await case_upgrade_with_scene(tmp)
        await case_upgrade_no_scene(tmp)
        await case_upgrade_no_overwrite(tmp)
        await case_upgrade_non_npc(tmp)
        await case_present_always_has_coord(tmp)

    passed = sum(1 for _, ok, _ in RESULTS if ok)
    total = len(RESULTS)
    print(f"结果：{passed}/{total} 通过")
    return 0 if passed == total else 1


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
