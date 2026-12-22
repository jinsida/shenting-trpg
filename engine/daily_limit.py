# -*- coding: utf-8 -*-
"""每日限流（服务端 · 按客户端 IP）

服务端每日限流，防止单 IP 刷模型调用。

## 口径

- 计数对象：一次 POST = 一次「发言」。只统计会产生模型调用的面（由 main.py
  的 middleware 按前缀筛）。查询、静态资产、实例 CRUD 不计。
- 计数键：客户端 IP（无登录态）。同一 NAT 下多人共享额度——已知取舍。
- 翻转：按**固定 UTC+8（北京）日期**跨天自动清零，不用服务器本地时区
  （UTC 服务器 16:00 = 北京次日 0:00 即翻日），不需要定时任务。
- 超限：返回 (False, used, limit)，由调用方回 429。

## 存储

    saves/_ratelimit.json
    {"date": "YYYY-MM-DD", "counts": {"127.0.0.1": 3}}

- 原子写：tmp + os.replace，并发面由模块内锁兜底。
- 文件损坏 → 视为当天 0 次（不让坏文件把服务锁死）。
"""

from __future__ import annotations

import json
import os
import threading
from datetime import datetime, timedelta, timezone

_LOCK = threading.Lock()
# 跨天锚固定 UTC+8，不随服务器本地时区漂移。
# 存储键格式不变（date 仍是 "%Y-%m-%d" 字符串），旧档可直接读。
_TZ_BJ = timezone(timedelta(hours=8))
STATE_NAME = "_ratelimit.json"
# 限额状态文件是 saves 目录内的内部文件。
# 会话标识清洗（engine/session_manager.py）以 STATE_STEM 为保留名单源，
# 拒绝同名会话，避免删档/写档把限额计数清零或覆盖。文件位置不变。
STATE_STEM = STATE_NAME[:-5] if STATE_NAME.endswith(".json") else STATE_NAME


def _saves_dir() -> str:
    try:
        import config  # 延迟导入：本模块被 main 导入时 config 已就绪
        for attr in ("SAVES_DIR", "SAVES_ROOT", "SAVES_PATH"):
            v = getattr(config, attr, None)
            if v:
                return str(v)
    except Exception:  # noqa: BLE001
        pass
    return os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "saves")


def _state_path() -> str:
    return os.path.join(_saves_dir(), STATE_NAME)


def limit() -> int:
    """每日上限。<=0 表示不限（运维逃生口）。"""
    try:
        import config
        return int(getattr(config, "DAILY_LIMIT", 200))
    except Exception:  # noqa: BLE001
        return 200


def _utcnow() -> datetime:
    """UTC 当前时刻（单测注入点：替换本函数即可固定时钟）。"""
    return datetime.now(timezone.utc)


def _today() -> str:
    """按固定 UTC+8 算「今天」（"%Y-%m-%d"，与旧档同格式）。

    若按服务器本地时区取 `date.today()`，UTC 服务器上会在北京时间 8:00
    才翻日，与「每日」口径差 8 小时。用 UTC 时刻换算到固定 UTC+8 再取日期，
    任何服务器时区下都是北京 0:00 翻日。
    """
    return _utcnow().astimezone(_TZ_BJ).date().isoformat()


def _load() -> dict:
    path = _state_path()
    if not os.path.exists(path):
        return {"date": _today(), "counts": {}}
    try:
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)
        if not isinstance(data, dict):
            raise ValueError("bad shape")
        if data.get("date") != _today():
            return {"date": _today(), "counts": {}}
        if not isinstance(data.get("counts"), dict):
            data["counts"] = {}
        return data
    except Exception:  # noqa: BLE001 - 坏文件不复用
        return {"date": _today(), "counts": {}}


def _save(data: dict) -> None:
    path = _state_path()
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)
    os.replace(tmp, path)


def peek(ip: str) -> tuple[int, int]:
    """只读：返回 (已用, 上限)，不消耗额度。"""
    lim = limit()
    if lim <= 0:
        return 0, 0
    data = _load()
    return int(data["counts"].get(ip or "unknown", 0)), lim


def consume(ip: str) -> tuple[bool, int, int]:
    """消耗一次额度：返回 (是否放行, 已用次数, 上限)。上限 <=0 恒放行且不落盘。"""
    lim = limit()
    key = ip or "unknown"
    if lim <= 0:
        return True, 0, 0
    with _LOCK:
        data = _load()
        used = int(data["counts"].get(key, 0))
        if used >= lim:
            return False, used, lim
        used += 1
        data["counts"][key] = used
        try:
            _save(data)
        except Exception as exc:  # noqa: BLE001 - 落盘失败不拦用户
            print(f"[daily_limit] 留痕：额度落盘失败（放行本次）：{exc}")
        return True, used, lim
