# -*- coding: utf-8 -*-
"""新实体来源 C（经 KP 检验）


覆盖：
  1. 玩家输入单独提及、本轮 KP 叙事未提及 → ``_validate_source`` 返回 pending；
  2. 名字只出现在本轮 KP 输出/叙事（``current_round_text``）→ legal；
  3. 玩家输入 + KP 叙事 → 走 KP 叙事合法（legal）；
  4. 玩家输入与 KP 叙事均未提及 → pending；
  5. 不自动转正：玩家输入单独重复登记仍为 pending、不建正式实体。

运行：``python -X utf8 -B tests/test_register_entity_source_c.py``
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


def _verdict(mod, ctx, name: str) -> tuple[str, str]:
    return mod._validate_source(ctx, name)


def main() -> int:
    print("新实体来源 C（经KP检验）：")
    # 确保测试不会读到外层遗留的 llm 正文；只由本测试显式设置本轮 KP 原文。
    round_scope.clear()
    try:
        state, mod, ctx, ai = _new_env()
        handler = ai.tools["gen__register_entity"]["handler"]

        # 1) 玩家输入单独提及、无 KP 叙事 → pending
        print("\n[1] 玩家输入单独提及、无 KP 叙事 → pending")
        mod._player_input = "我向阿七打听消息"
        round_scope.clear()
        verdict, reason = _verdict(mod, ctx, "阿七")
        check("_validate_source → pending", verdict == "pending",
              f"verdict={verdict!r} reason={reason!r}")
        check("pending 原因指向玩家单独声明/无依据",
              "玩家" in reason or "依据" in reason, reason)

        # 5a) 玩家输入单独重复登记 → 仍 pending、不自动转正（先接在 pending 路径后验证）
        print("\n[2] 不自动转正：玩家输入单独重复登记仍 pending、不建正式实体")
        r1 = handler({"etype": "npc", "name": "阿七", "brief": "玩家提到的人"})
        check("首次登记 status=pending / registered=False",
              r1.get("status") == "pending" and r1.get("registered") is False,
              str(r1))
        r2 = handler({"etype": "npc", "name": "阿七", "brief": "玩家提到的人"})
        check("重复登记仍 status=pending / registered=False",
              r2.get("status") == "pending" and r2.get("registered") is False,
              str(r2))
        check("重复登记后未建正式实体（不自动转正）",
              state.find_entity_by_name("阿七") is None
              and not state.list_entities(),
              str(state.list_entities()))
        pend = [t for t in (state.get_data("extraction", "temp", []) or [])
                if t.get("kind") == "pending_entity" and t.get("name") == "阿七"]
        check("pending 条目仍为 pending 状态",
              bool(pend) and all(t.get("status") == "pending" for t in pend),
              str(pend))

        # 2) KP 输出/叙事单独提及 → legal（KP-only）
        print("\n[3] KP 输出/叙事单独提及 → legal")
        state2, mod2, ctx2, _ai2 = _new_env()
        mod2._player_input = ""
        round_scope.set_text("KP 叙事：林九站在旅店门口，朝你点了点头。")
        verdict, reason = _verdict(mod2, ctx2, "林九")
        check("_validate_source → legal", verdict == "legal",
              f"verdict={verdict!r} reason={reason!r}")
        check("legal 原因指向 KP 叙事", "KP" in reason, reason)

        # 3) 玩家输入 + KP 叙事 → 通过 KP 叙事 legal
        print("\n[4] 玩家输入 + KP 叙事 → 通过 KP 叙事 legal")
        mod2._player_input = "我问林九旅店在哪儿"
        verdict, reason = _verdict(mod2, ctx2, "林九")
        check("_validate_source → legal", verdict == "legal",
              f"verdict={verdict!r} reason={reason!r}")
        check("legal 原因标明经 KP 检验", "KP" in reason, reason)

        # 4) 无提及 → pending
        print("\n[5] 玩家输入与 KP 叙事均未提及 → pending")
        mod2._player_input = "我环顾四周"
        round_scope.set_text("KP 叙事：雨下得很大，走廊空无一人。")
        verdict, reason = _verdict(mod2, ctx2, "赵四")
        check("_validate_source → pending", verdict == "pending",
              f"verdict={verdict!r} reason={reason!r}")

        # KP-only legal 在登记路径也成立（真实 handler 正式登记）
        print("\n[6] KP 叙事提及经登记路径 → 正式登记")
        mod2._player_input = ""
        round_scope.set_text("KP 叙事：林九站在旅店门口。")
        h2 = _ai2.tools["gen__register_entity"]["handler"]
        r3 = h2({"etype": "npc", "name": "林九", "brief": "旅店门口的人"})
        check("登记路径 status=registered / registered=True",
              r3.get("status") == "registered" and r3.get("registered") is True,
              str(r3))
        check("正式实体已创建", state2.find_entity_by_name("林九") is not None)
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
