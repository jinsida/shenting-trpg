"""JSON 提取公共 helper
=============================================================
从 LLM 自由文本里抠出第一个**平衡**的 JSON 对象：先剥 ```json 代码围栏，
再从第一个 `{` 起按括号深度扫描（跳过字符串内容与转义），找到 depth==0
的位置即返回该子串。

边界：只做**提取**——不改写、不补全、不猜测内容；找不到平衡
对象返回 None，由调用方决定记日志/计次。

消费方：
  · `coc/attr_gate.py`（`_extract_json_object` 别名，物品分类 JSON 解析）
  · 其他实例的事件 JSON 解析（主通道 + 降级轨）
放在 engine/ 是因为两边都已有合法依赖方向（coc→engine 正向；其他实例对
coc 零 import 是模块级红线，故不能直接复用 coc 内实现）。
"""
from __future__ import annotations

import re


def extract_json_object(text: str) -> str | None:
    """从自由文本里抠出第一个平衡的 JSON 对象（剥代码围栏；不做改写/猜测）。"""
    s = str(text or "")
    s = re.sub(r"^\s*```[a-zA-Z]*\s*", "", s)
    s = re.sub(r"\s*```\s*$", "", s)
    start = s.find("{")
    if start < 0:
        return None
    depth, in_str, esc = 0, False, False
    for i in range(start, len(s)):
        ch = s[i]
        if in_str:
            if esc:
                esc = False
            elif ch == "\\":
                esc = True
            elif ch == '"':
                in_str = False
            continue
        if ch == '"':
            in_str = True
        elif ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
            if depth == 0:
                return s[start:i + 1]
    return None
