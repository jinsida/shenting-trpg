# -*- coding: utf-8 -*-
"""register_entity 别名解析


覆盖：
  1. 已有实体的精确 alias 命中 → status=confirmed_existing，无新实体；
  2. alias 命中不重复写 identity（identity 条目数不变）；
  3. 未登记名称 → 原路径 pending（不猜、不新建）；
  4. 非精确（子串）未命中 → 走原路径（pending），不误判为已存在；
  5. 归一化（去空白）后精确 alias 命中 → confirmed_existing。

运行：``python -X utf8 -B tests/test_register_entity_alias_resolution.py``
只用内存 StateStore；不联网、不写日志/存档/__pycache__、不碰端口。
"""
from __future__ import annotations

import sys
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import config  # noqa: E402

# 观测埋点默认写 <tree>/logs/observability；测试只允许临时/内存产物。
try:
    config.TUNABLE.setdefault("observability", {})["enabled"] = False
except Exception:      # noqa: BLE001 - 关不掉也不影响判定（只多落日志）
    pass

from engine import round_scope  # noqa: E402
from engine.state_store import StateStore  # noqa: E402
from coc import entity_model  # noqa: E402
from coc.structured_extraction import StructuredExtraction  # noqa: E402

RESULTS: list[tuple[str, bool, str]] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    RESULTS.append((name, bool(ok), detail))
    print(f"  [{'PASS' if ok else 'FAIL'}] {name}"
          + (f" | {detail}" if detail else ""))


class _FakeAI:
    """只提供 on_register 需要的 register_tool；按名字收集 handler。"""

    def __init__(self) -> None:
        self.tools: dict[str, dict] = {}

    def register_tool(self, **kwargs) -> None:
        self.tools[kwargs["name"]] = kwargs


class _FakeBus:
    def trace(self, *_args, **_kwargs) -> None:
        pass


def _new_env():
    state = StateStore()
    ai = _FakeAI()
    ctx = SimpleNamespace(state=state, ai=ai, bus=_FakeBus())
    mod = StructuredExtraction()
    mod.on_register(ctx)
    return state, mod, ctx, ai


def _identity_rows(state, eid: str) -> list[dict]:
    return [e for e in entity_model.list_entries(state, eid)
            if str((e or {}).get("kind") or "") == "identity"]


def _entities(state) -> list[dict]:
    return list(state.list_entities(only_world=False) or [])


def main() -> int:
    print("register_entity 别名解析：")
    round_scope.clear()
    try:
        state, mod, ctx, ai = _new_env()
        handler = ai.tools["gen__register_entity"]["handler"]

        # 预备：经 KP 叙事合法登记「舞会厅」，再挂 alias「舞会大厅」。
        print("\n[准备] 登记「舞会厅」并挂 alias「舞会大厅」")
        round_scope.set_text("KP 叙事：你们进入了舞会厅。")
        r0 = handler({"etype": "place", "name": "舞会厅", "brief": "城堡里的大厅"})
        eid = r0.get("entity_id") or ""
        check("初始登记 status=registered", r0.get("status") == "registered",
              str(r0))
        check("初始实体已创建", bool(eid)
              and state.find_entity_by_name("舞会厅") is not None, str(r0))
        entity_model.add_entry(state, eid, "alias", "舞会大厅", quote="",
                               source="test", round=0)
        ids_before = [e.get("id") for e in _entities(state)]
        identity_before = len(_identity_rows(state, eid))

        # 1) 精确 alias 命中 → confirmed_existing，不新建、不重复 identity
        print("\n[1] 精确 alias 命中 → confirmed_existing，无新实体")
        mod._player_input = ""
        round_scope.clear()
        r1 = handler({"etype": "place", "name": "舞会大厅", "brief": "别名引用"})
        check("alias 命中 status=confirmed_existing",
              r1.get("status") == "confirmed_existing" and r1.get("registered") is True,
              str(r1))
        check("alias 命中返回同一实体 entity_id",
              r1.get("entity_id") == eid, f"got={r1.get('entity_id')!r} want={eid!r}")
        ids_after = [e.get("id") for e in _entities(state)]
        check("无新实体（实体列表不变）", ids_after == ids_before,
              f"before={ids_before} after={ids_after}")
        identity_after = len(_identity_rows(state, eid))
        check("不重复写 identity（条目数不变）",
              identity_after == identity_before == 1,
              f"before={identity_before} after={identity_after}")

        # 5) 归一化（去空白）后精确 alias → confirmed_existing
        print("\n[2] 归一化后精确 alias 命中 → confirmed_existing")
        r2 = handler({"etype": "place", "name": "舞会 大厅"})
        check("去空白后精确 alias 命中 status=confirmed_existing",
              r2.get("status") == "confirmed_existing"
              and r2.get("entity_id") == eid, str(r2))
        check("仍无新实体 / identity 不重复",
              [e.get("id") for e in _entities(state)] == ids_before
              and len(_identity_rows(state, eid)) == identity_before,
              str(_entities(state)))

        # 3) 未登记 → pending（不猜、不新建）
        print("\n[3] 未登记名称 → pending，不新建")
        state3, mod3, _ctx3, ai3 = _new_env()
        handler3 = ai3.tools["gen__register_entity"]["handler"]
        mod3._player_input = ""
        round_scope.clear()
        r3 = handler3({"etype": "place", "name": "从未出现的地窖"})
        check("未登记 status=pending / registered=False",
              r3.get("status") == "pending" and r3.get("registered") is False,
              str(r3))
        check("未登记未建实体", not _entities(state3), str(_entities(state3)))

        # 4) 非精确（子串）→ 原路径，不误判为 existing
        print("\n[4] 子串提及（非精确）→ 不判 existing，走原路径")
        state4, mod4, _ctx4, ai4 = _new_env()
        handler4 = ai4.tools["gen__register_entity"]["handler"]
        round_scope.set_text("KP 叙事：你们进入了舞会厅。")
        r4a = handler4({"etype": "place", "name": "舞会厅"})
        eid4 = r4a.get("entity_id") or ""
        entity_model.add_entry(state4, eid4, "alias", "舞会大厅", quote="",
                               source="test", round=0)
        mod4._player_input = ""
        round_scope.clear()
        ids_before4 = [e.get("id") for e in _entities(state4)]
        r4 = handler4({"etype": "place", "name": "舞会大厅的门口"})
        check("非精确不返回 confirmed_existing",
              r4.get("status") != "confirmed_existing"
              and r4.get("entity_id") != eid4, str(r4))
        check("非精确按原路径 pending（无 KP 原文/依据）",
              r4.get("status") == "pending", str(r4))
        check("非精确未新建实体",
              [e.get("id") for e in _entities(state4)] == ids_before4,
              str(_entities(state4)))
    finally:
        round_scope.clear()

    passed = sum(1 for _n, ok, _d in RESULTS if ok)
    failed = len(RESULTS) - passed
    print(f"\n合计：{passed}/{len(RESULTS)} 通过，失败 {failed}")
    if failed:
        print("失败项：")
        for name, ok, detail in RESULTS:
            if not ok:
                print(f"  - {name} | {detail}")
    return 0 if not failed else 1


if __name__ == "__main__":
    sys.exit(main())
