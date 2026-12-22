#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""KP 输出侧内部字符剥离（engine 内件，零 coc import）。

程序在输出侧截断内部字符；KP 偶尔复述骰点数值是允许的（硅基风味，真人也会说）。

职责
====
程序在 KP 文本落 history / display / SSE 之前，剥掉「玩家不该看到」的内部字符：

| 类别 | 例 | 处置 |
|---|---|---|
| 骰点结果协议串 | `（骰点结果：聆听 45/60 失败）请继续。` | 整段剥离（含尾「请继续。」） |
| 注入标签 | `【自洽性提示灯】…`、`【暗流风味】…`、`【质感】/【暗流】/【节律】/【底噪】…` | 从标签处截到行末（整行皆标签 → 整行消失） |
| 工具名 | `gen__register_entity`、`trunk__change_hp`、`coc__check`、`note_location` | 整词剥离 |
| 字段名/赋值 | `priority=4`、`etype=place`、`npc_id=npc_1` | 整段剥离 |

**不剥离**：阿拉伯数字（「45」）、中文数字（「二十」）、技能名（「聆听」）、
等级词（「困难成功」）——那是 KP 的硅基风味，允许出现。

开关
====
`config.OUTPUT_INTERNAL_STRIP`，缺省 **0**。本模块**不读 config**（保持纯函数，
便于单测）；调用方（`engine/game_loop.py`）按开关决定是否调用。
0 = 不调用 = 输出逐字节不变。开态且文本无内部字符 → 也逐字返回原文
（不做任何清理），避免"开着开关就顺手改标点"。

数据留痕
========
返回 `(text, report)`；`report["removed"]` 为真时调用方才写 trace、发 replace 事件。
`report["counts"]` 分类计数（协议串/标签/工具名/字段），供泄漏率统计与单测断言
共用同一实现。
"""
from __future__ import annotations

import re

# ============================================================
# ① 骰点结果协议串
# ============================================================
# 引擎注入 AI 的唯一系统事实原文：
#   （骰点结果：聆听 45/60 失败）请继续。
# 半角括号、空白容忍；尾部「请继续。」一并吃掉（它是协议的一部分，不是叙事）。
_DICE_PROTO = re.compile(
    r"[（(]\s*骰点结果\s*[:：][^）)\n]{0,120}[）)]\s*(?:请继续\s*[。.！!]?)?"
)
# 只有「请继续。」被单独打出来时的兜底（剥完协议串之后的残句）
_DICE_TAIL_ONLY = re.compile(r"^[ \t]*请继续\s*[。.！!]?[ \t]*$", re.M)

# ============================================================
# ② 注入标签（程序侧内部字符）
# ============================================================
# · 自洽性提示灯 —— coc/consistency_check.py `_inject`
# · 暗流风味     —— coc/undercurrent.py
# · 骰点结果     —— coc/strict_commit.py 的【骰点结果】段落头
# · 质感/暗流/节律/底噪 —— 注入标签（暗流双动力模块的出口名词；尚未落码，
#   但剥离面先认名字：它们是程序侧内部字符，不是叙事）
# · 隐藏指令/隐藏约束 —— 约束池 kind="hidden" 的自称（base_module 五原语）
TAG_NAMES = (
    "自洽性提示灯",
    "骰点结果",
    "暗流风味",
    "暗流",
    "质感",
    "节律",
    "底噪",
    "隐藏指令",
    "隐藏约束",
)
_TAG = re.compile(r"【(?:%s)[^】\n]{0,24}】" % "|".join(TAG_NAMES))

# ============================================================
# ③ 工具名（带前缀 + 裸名）
# ============================================================
# 带前缀：命名空间 + 名字（coc/ 与 engine/ 内的工具名枚举）
_PREFIXED_TOOL = re.compile(r"(?<![A-Za-z0-9_])(?:gen__|trunk__|coc__)[a-z][a-z0-9_]*")

# 裸名：提示词【工具调用】里省略前缀的写法，以及工具返回/内部名
# （只收「一眼是工具名」的长名；check/skill 这类单词不收，避免吃掉叙事词）
BARE_TOOL_NAMES = (
    "register_entity", "register_content", "register_clue", "acquire_item",
    "advance_time", "note_location", "note_time_context", "note_temp",
    "query_content", "query_foundation", "query_pc_profile", "query_npc_location",
    "update_npc_state", "npc_depart", "use_ammo", "log_imprint", "bond_event",
    "set_slice_mode", "stage_major_event", "reveal_undercurrent", "declare_change",
    "add_possession", "change_hp", "san_check", "offer_dice", "dice_offer",
    "entity_scan", "consistency_check", "strict_commit", "attr_gate",
    "trigger_words", "place_tree", "scene_graph", "location_verifier",
)
_BARE_TOOL = re.compile(
    r"(?<![A-Za-z0-9_])(?:%s)(?![A-Za-z0-9_])"
    % "|".join(sorted((re.escape(n) for n in BARE_TOOL_NAMES),
                      key=len, reverse=True))
)

# ============================================================
# ④ 字段名/赋值（priority=4 / etype=place / npc_id=npc_1）
# ============================================================
_FIELD_ASSIGN = re.compile(
    r"(?<![A-Za-z0-9_])(?:priority|etype|delta|npc_id|place_id|action_type|"
    r"event_type|round_no|entity_id|conflict_id|claim_id|request_id|item_name|"
    r"success_level)\s*=\s*(?:\"[^\"]{0,32}\"|'[^']{0,32}'|[^\s，。；、）)\]】]{1,32})"
)


def _tidy(text: str) -> str:
    """剥完后的收尾：清空括号、去重复标点、压空行。**只在有剥离时调用。**"""
    out = text
    out = re.sub(r"[（(][ \t]*[）)]", "", out)          # 空括号
    out = re.sub(r"【[ \t]*】", "", out)                # 空方括号
    out = re.sub(r"[，、；]{2,}", lambda m: m.group(0)[0], out)   # ，，→，
    out = re.sub(r"，[。！？]", lambda m: m.group(0)[-1], out)     # ，。→。
    out = re.sub(r"。[。]{1,}", "。", out)
    out = re.sub(r"[ \t]{2,}", " ", out)
    out = re.sub(r"[ \t]+([，。、；：！？）】」])", lambda m: m.group(1), out)  # 空格贴标点
    out = re.sub(r"([（【「])[ \t]+", lambda m: m.group(1), out)
    lines = [ln.strip() for ln in out.splitlines()]
    kept: list[str] = []
    for ln in lines:
        if ln == "" and (not kept or kept[-1] == ""):
            continue
        kept.append(ln)
    while kept and kept[-1] == "":
        kept.pop()
    while kept and kept[0] == "":
        kept.pop(0)
    return "\n".join(kept)


def strip_internal(text: str) -> tuple[str, dict]:
    """剥离 KP 文本里的内部字符；返回 ``(新文本, 报告)``。

    纯函数、无副作用、不读开关。文本无内部字符 → 原样返回（不做清理）。
    """
    src = str(text or "")
    report = {
        "removed": False,
        "chars_before": len(src),
        "chars_after": len(src),
        "counts": {"dice_proto": 0, "tags": 0, "tool_names": 0, "fields": 0},
    }
    if not src.strip():
        return src, report
    counts = report["counts"]

    # ① 协议串（逐行：整行只有协议串 → 整行消失，不留空行；
    #    行内有叙事 → 只剥协议串、保留叙事）
    _lines = []
    for _ln in src.splitlines():
        _new, _n = _DICE_PROTO.subn("", _ln)
        counts["dice_proto"] += _n
        _new, _n2 = _DICE_TAIL_ONLY.subn("", _new)
        counts["dice_proto"] += _n2
        if (_n or _n2) and not _new.strip():
            continue
        _lines.append(_new)
    out = "\n".join(_lines)

    # ② 标签（从标签处截到行末；整行皆标签 → 整行消失）
    had_tag = bool(_TAG.search(out))
    if had_tag:
        lines = []
        for ln in out.splitlines():
            m = _TAG.search(ln)
            if m:
                counts["tags"] += 1
                ln = ln[:m.start()].rstrip()
                if not ln:          # 整行都是标签 → 整行消失（不留空行）
                    continue
            lines.append(ln)
        out = "\n".join(lines)

    # ③ 工具名
    out, n = _PREFIXED_TOOL.subn("", out)
    counts["tool_names"] += n
    out, n2 = _BARE_TOOL.subn("", out)
    counts["tool_names"] += n2

    # ④ 字段赋值
    out, n = _FIELD_ASSIGN.subn("", out)
    counts["fields"] += n

    if not any(counts.values()):
        return src, report          # 零命中 → 逐字原样（不清理）

    tidied = _tidy(out)
    report["removed"] = (tidied != src)
    report["chars_after"] = len(tidied)
    if not report["removed"]:
        return src, report          # 剥完又拼回原文（理论上不出现）→ 仍按原样
    return tidied, report


__all__ = ["strip_internal", "TAG_NAMES", "BARE_TOOL_NAMES"]
