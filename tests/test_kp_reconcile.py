# -*- coding: utf-8 -*-
"""kp_reconcile 受伤建模区间 · 提示词断言（2026-12-13）。

本测试只锁**提示词文案**，不碰程序校验、不改默认：

  · SYSTEM_PROMPT 的 HP 段必须是「受伤建模区间」，六要素齐全：
    事件边界 / 排除表 / 严重度 / 证据 / 时序 / 不确定不扣；
  · 排除表必须覆盖约定点名的旧伤、旧疤、疼痛、发热、血腥味、疲惫、
    衣服破、别针刮痕、假设、否定、目标非 PC；
  · 保留现有正例（刀砍、坠落、拿钥匙）并补 R3/R4 型反例：
    「别针翻面的尖」「肩头衣服却好好的」→ 不调用 change_hp；
  · 旧 HP 文案（「HP 规则（唯一判据」）不得残留。

运行：``python -X utf8 -B tests/test_kp_reconcile.py``

边界（不做）：
  · 不判断模型是否真的按提示词执行（那需要真实调用 / 采样）；
  · 不 import engine、不构造 StateStore；只读模块常量；
  · 是纯测试，生产路径不 import 它；删除即退场。
"""
from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from coc import kp_reconcile  # noqa: E402

RESULTS: list[tuple[str, bool, str]] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    RESULTS.append((name, bool(ok), detail))
    print(("  [PASS] " if ok else "  [FAIL] ") + name + ("" if ok else "  " + detail))


def _missing(fragment: str, text: str) -> str:
    return "" if fragment in text else "缺少：%r" % fragment


def test_system_prompt_interval() -> None:
    p = kp_reconcile.SYSTEM_PROMPT
    check("SYSTEM_PROMPT 声明「HP 受伤建模区间」",
          "HP 受伤建模区间" in p, _missing("HP 受伤建模区间", p))
    check("旧 HP 文案已移除（无「HP 规则（唯一判据」）",
          "HP 规则（唯一判据" not in p, "旧文案仍在")
    for label, fragment in (
        ("事件边界", "事件边界"),
        ("本轮新发生", "本轮新发生"),
        ("对 PC", "对 PC"),
        ("外部物理原因", "外部物理原因"),
        ("可见后果", "可见后果"),
        ("排除表", "排除表"),
        ("严重度区间", "严重度区间"),
        ("证据", "证据"),
        ("时序", "时序"),
        ("不确定 → 不扣", "不确定 → 不扣"),
    ):
        check("区间要素：%s" % label, fragment in p, _missing(fragment, p))


def test_exclusion_table() -> None:
    p = kp_reconcile.SYSTEM_PROMPT
    for word in ("旧伤", "旧疤", "疼痛", "发热", "血腥味", "疲惫", "衣服破",
                 "别针", "假设", "否定", "目标不是 PC"):
        check("排除表覆盖：%s" % word, word in p, _missing(word, p))


def test_severity() -> None:
    p = kp_reconcile.SYSTEM_PROMPT
    for word in ("擦伤", "轻伤 -1", "中度 -2", "重伤 -3～-4", "默认 -1"):
        check("严重度：%s" % word, word in p, _missing(word, p))


def test_examples() -> None:
    p = kp_reconcile.USER_TEMPLATE
    for quote in ("别针翻面的尖", "肩头衣服却好好的"):
        check("R3/R4 反例存在：%s" % quote, quote in p, _missing(quote, p))
    check("反例写明「不调用 change_hp」",
          p.count("不调用 change_hp") >= 2,
          "出现次数=%d" % p.count("不调用 change_hp"))
    for keep in ("刀又砍在肩上", "我从二楼摔下", "我把钥匙揣进兜里"):
        check("保留现有正例：%s" % keep, keep in p, _missing(keep, p))
    check("USER_TEMPLATE 引用受伤建模区间",
          "按【受伤建模区间】" in p, _missing("按【受伤建模区间】", p))


def main() -> int:
    print("kp_reconcile 受伤建模区间（提示词断言）：")
    test_system_prompt_interval()
    test_exclusion_table()
    test_severity()
    test_examples()
    passed = sum(1 for _, ok, _ in RESULTS if ok)
    total = len(RESULTS)
    print("结果：%d/%d 通过" % (passed, total))
    return 0 if passed == total else 1


if __name__ == "__main__":
    sys.exit(main())
