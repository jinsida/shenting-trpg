"""观测埋点最小版（单轮一文件 + 静默吞异常）
====================================================================
只记 3 项：round_no / output_len / rewrite_count（不做句长分布/情绪词/对照）。
落盘：logs/observability/{session_id}/round_{N}.json（相对引擎根，TUNABLE 可改）。
性质：旁路落盘，观测失败绝不阻塞游戏轮（全程吞异常）；接入方仅 game_loop 轮末一处。
"""
from __future__ import annotations

import json
import os
import time

import config  # noqa: E402  （运行时读 TUNABLE，测试可临时改 dir 验证失败不阻塞）

_ENGINE_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def record_round(session_id: str, round_no: int, output_len: int, rewrite_count: int,
                 duration_ms: float | None = None, llm_calls: int | None = None,
                 error_flag: bool | None = None, module_switches: dict | None = None) -> None:
    """单轮观测落盘。任何异常静默（观测失败绝不阻塞游戏轮）。
    四项匿名统计字段（每轮耗时/LLM调用数/错误旗标/模块开关快照），
    全部可选参——默认 None 不落新键（旧三键形状不变，CSV 导出零波及）；
    新字段由 game_loop 侧 anonymous_stats 授权门控（false → 不传新参）。"""
    try:
        obs = config.TUNABLE.get("observability", {})
        if not obs.get("enabled", False):
            return
        # session_id 防穿越（与 session_manager._path 同款过滤；引擎生成的 ID 本就合法）
        safe = "".join(c for c in str(session_id) if c.isalnum() or c in "_-")
        if not safe or safe != str(session_id):
            return
        root = os.path.join(_ENGINE_ROOT, obs.get("dir", "logs/observability"))
        d = os.path.join(root, safe)
        os.makedirs(d, exist_ok=True)
        payload = {"session_id": safe, "round": int(round_no),
                   "output_len": int(output_len), "rewrite_count": int(rewrite_count),
                   "saved_at": time.strftime("%Y-%m-%d %H:%M:%S")}
        if duration_ms is not None:
            payload["duration_ms"] = round(float(duration_ms), 1)
        if llm_calls is not None:
            payload["llm_calls"] = int(llm_calls)
        if error_flag is not None:
            payload["error_flag"] = bool(error_flag)
        if module_switches is not None:
            payload["module_switches"] = dict(module_switches)
        final = os.path.join(d, f"round_{int(round_no)}.json")
        tmp = final + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(payload, f, ensure_ascii=False)
        os.replace(tmp, final)
    except Exception:
        pass  # 观测是旁路：任何失败（磁盘/权限/路径非法）都不得影响游戏轮
