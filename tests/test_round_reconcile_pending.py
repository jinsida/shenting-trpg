# -*- coding: utf-8 -*-
"""轮末 pending 对账（entity_scan 在 apply_mentions/alias 之后）


覆盖：
  1. 黄袍木面者 pending + 现有实体 alias → status=resolved + entity_id +
     resolved_round；不新建实体；
  2. 未命中 pending 保持 pending（不改 status、不写 entity_id）；
  3. 对账只做精确 name/alias 命中，不自动转正、不新建实体。

运行：``python -X utf8 -B tests/test_round_reconcile_pending.py``
只用内存 StateStore；不联网、不写日志/存档/__pycache__、不碰端口。
"""
from __future__ import annotations

import asyncio
import json
import sys
from pathlib import Path

sys.dont_write_bytecode = True

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import config  # noqa: E402

# 观测埋点默认写 <tree>/logs/observability；测试只允许临时/内存产物。
try:
    config.TUNABLE.setdefault("observability", {})["enabled"] = False
except Exception:      # noqa: BLE001 - 关不掉也不影响判定
    pass

from engine.state_store import StateStore  # noqa: E402
from coc import entity_model  # noqa: E402
from coc import entity_scan  # noqa: E402

RESULTS: list[tuple[str, bool, str]] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    RESULTS.append((name, bool(ok), detail))
    print(f"  [{'PASS' if ok else 'FAIL'}] {name}"
          + (f" | {detail}" if detail else ""))


class _FakeLLM:
    """只实现 entity_scan 判定调用用到的 stream_chat。"""

    def __init__(self, payload: dict) -> None:
        self.payload = payload

    async def stream_chat(self, messages, tools=None, **_kwargs):
        yield {"type": "delta",
               "text": json.dumps(self.payload, ensure_ascii=False)}


def _new_state(round_no: int = 1) -> StateStore:
    state = StateStore()
    state.set_round(round_no)
    state.register_type("clock", 1, "测试用 clock")
    state.register_type("extraction", 1, "测试用 extraction")
    return state


def _pending(temp_id: str, name: str, etype: str = "npc") -> dict:
    return {"id": temp_id, "round": 1, "kind": "pending_entity",
            "name": name, "etype": etype, "brief": "",
            "status": "pending", "refs": 0}


async def _scan(state, payload: dict, *, text: str, round_no: int = 1) -> dict:
    scanner = entity_scan.EntityMentionScanner(llm=_FakeLLM(payload))
    return await scanner.scan_and_apply(state, text, round_no,
                                        player_input="", bus=None)


def _run(coro):
    return asyncio.run(coro)


def main() -> int:
    print("轮末 pending 对账：")

    # ------------------------------------------------------------
    # 1) alias 精确命中 + 未命中并存：只标 resolved，不新建/不转正
    # ------------------------------------------------------------
    print("\n[1] 黄袍木面者 pending + 实体 alias → resolved；未命中保持 pending")
    state = _new_state(round_no=1)
    eid = state.create_entity(
        "npc", {"core": {"name": "木面者"}}, source="test", round_no=1)
    ok = entity_model.add_entry(
        state, eid, "alias", "黄袍木面者", quote="", source="test", round=1)
    check("准备：alias 条目写入", bool(ok), f"eid={eid}")
    state.set_data("extraction", "temp", [
        _pending("temp_1", "黄袍木面者"),
        _pending("temp_2", "未登记的人"),
    ], source="test")
    before_ids = sorted(e["id"] for e in state.list_entities(only_world=False))

    report = _run(_scan(state, {"mentions": []}, text="他站在门口。",
                        round_no=1))

    temp = state.get_data("extraction", "temp", []) or []
    by_id = {e.get("id"): e for e in temp}
    hit = by_id.get("temp_1") or {}
    miss = by_id.get("temp_2") or {}
    check("alias 命中：status=resolved", hit.get("status") == "resolved",
          repr(hit))
    check("alias 命中：entity_id 指向现有实体",
          hit.get("entity_id") == eid, repr(hit))
    check("alias 命中：resolved_round=本轮",
          hit.get("resolved_round") == 1, repr(hit))
    check("未命中：保持 pending 且无 entity_id",
          miss.get("status") == "pending" and not miss.get("entity_id"),
          repr(miss))
    after_ids = sorted(e["id"] for e in state.list_entities(only_world=False))
    check("不新建实体（实体集合不变）", before_ids == after_ids,
          f"before={before_ids} after={after_ids}")
    check("不自动转正（没有以 pending 名新建实体）",
          all((e.get("data") or {}).get("core", {}).get("name")
              != "黄袍木面者" for e in state.list_entities(only_world=False)))
    rec = report.get("pending_reconcile") or {}
    check("报告记录对账结果：resolved 1 / unmatched 1",
          len(rec.get("resolved") or []) == 1
          and len(rec.get("unmatched") or []) == 1,
          repr(rec))
    check("报告 matched_by=alias",
          ((rec.get("resolved") or [{}])[0]).get("matched_by") == "alias",
          repr(rec))

    # ------------------------------------------------------------
    # 2) 精确 name 命中同样 resolved（不新建）
    # ------------------------------------------------------------
    print("\n[2] 精确 name 命中 → resolved")
    state2 = _new_state(round_no=2)
    eid2 = state2.create_entity(
        "item", {"core": {"name": "菜刀"}}, source="test", round_no=2)
    state2.set_data("extraction", "temp", [
        _pending("temp_1", "菜刀", etype="item"),
    ], source="test")
    before2 = sorted(e["id"] for e in state2.list_entities(only_world=False))
    report2 = _run(_scan(state2, {"mentions": []}, text="桌上有一把菜刀。",
                         round_no=2))
    t2 = (state2.get_data("extraction", "temp", []) or [{}])[0]
    check("name 命中：resolved + entity_id",
          t2.get("status") == "resolved" and t2.get("entity_id") == eid2,
          repr(t2))
    check("name 命中：报告 matched_by=name",
          (((report2.get("pending_reconcile") or {}).get("resolved")
            or [{}])[0]).get("matched_by") == "name",
          repr(report2.get("pending_reconcile")))
    after2 = sorted(e["id"] for e in state2.list_entities(only_world=False))
    check("不新建实体", before2 == after2, f"{before2} vs {after2}")

    passed = sum(1 for _n, ok, _d in RESULTS if ok)
    total = len(RESULTS)
    print(f"\n轮末 pending 对账 · {passed}/{total} 通过")
    if passed != total:
        for n, ok, d in RESULTS:
            if not ok:
                print(f"  FAIL: {n} | {d}")
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
