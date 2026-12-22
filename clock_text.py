"""
时间文案单点 helper
==========================================
clock.now 去绝对日期（date_desc → year_note/season）后，全部格式化出口收敛于此——
消灭「同一时间信息多处各拼各的字符串」的散布病根。

- ai_time_line：AI 注入面（IC【当前时间】行 / OOC【当前场景】行内芯），逗号分隔：
  `深秋，第1天 上午，2018年`（无 season/year_note 时自然退化为 `第1天 上午`）。
- ui_time_line：玩家显示面（状态栏 / 存档 meta.time_desc / 接触日志 / 工具返回值），
  间隔点分隔：`深秋 · 第1天 · 上午 · 2018年`（退化：`第1天 · 上午`）。
- extract_year：旧档 date_desc 抠年份，仅 session_manager 旧档转换用（读时转换、不回写）。

纯函数零依赖；season/year_note 为空（AI 未调 gen__note_time_context / 旧档无年份）
时各段自然缺位，三种组合格式由数据形态决定，不做任何硬编码默认值。
"""
from __future__ import annotations

import re

_YEAR_RE = re.compile(r"\d{4}年")


def ai_time_line(now: dict) -> str:
    """AI 注入格式：`深秋，第1天 上午，2018年`；缺省退化 `第1天 上午`。"""
    season = str(now.get("season") or "").strip()
    year = str(now.get("year_note") or "").strip()
    core = f"第{now.get('day', '?')}天 {str(now.get('slot') or '').strip()}".strip()
    parts = ([season] if season else []) + [core] + ([year] if year else [])
    return "，".join(parts)


def ui_time_line(now: dict) -> str:
    """玩家显示格式：`深秋 · 第1天 · 上午 · 2018年`；缺省退化 `第1天 · 上午`。"""
    season = str(now.get("season") or "").strip()
    year = str(now.get("year_note") or "").strip()
    slot = str(now.get("slot") or "").strip()
    parts = ([season] if season else []) + [f"第{now.get('day', '?')}天"] \
        + ([slot] if slot else []) + ([year] if year else [])
    return " · ".join(parts)


def extract_year(date_desc: str) -> str | None:
    """旧档 date_desc 抽取四位年份（如 "1925年10月12日 星期一" → "1925年"）；抠不出 → None。"""
    m = _YEAR_RE.search(str(date_desc or ""))
    return m.group(0) if m else None
