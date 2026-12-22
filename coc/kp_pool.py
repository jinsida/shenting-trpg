"""KP 身份池读取
================================================
性质：纯读取函数，零注入链触碰——接入唯一通道为 ContextAssembler.set_prompt
（触发入口 main.py POST /api/kp/apply，主持人运维端点，零前端 UI）。
池文件：config/kp_pool/{身份名}.txt，第一人称自述（不出现"你是KP"，不做魔术 A-E）。
回退：name 不在池白名单（防路径穿越）或读取失败/空文件 → prompts/kp_general.txt 本体
（与 game_loop L243 注入源同文件）。
"""
from __future__ import annotations

import os

from config import KP_POOL_DIR, PROMPTS_DIR  # noqa: E402

_DEFAULT_PROMPT = "kp_general.txt"


def list_pool() -> list[dict]:
    """池名单：[{"name": 文件名去后缀, "chars": 字数}]，按文件名排序。目录不存在 = 空池。"""
    if not os.path.isdir(KP_POOL_DIR):
        return []
    out = []
    for fn in sorted(os.listdir(KP_POOL_DIR)):
        if not fn.endswith(".txt"):
            continue
        path = os.path.join(KP_POOL_DIR, fn)
        try:
            with open(path, "r", encoding="utf-8") as f:
                chars = len(f.read().strip())
        except OSError:
            continue
        out.append({"name": fn[:-4], "chars": chars})
    return out


def read_pool_text(name: str) -> str | None:
    """读池文件本体；白名单外/读取失败/空文件返回 None（不回退）。"""
    if name in [p["name"] for p in list_pool()]:
        try:
            with open(os.path.join(KP_POOL_DIR, name + ".txt"), "r", encoding="utf-8") as f:
                text = f.read().strip()
            if text:
                return text
        except OSError:
            pass
    return None


def get_kp_prompt(name: str) -> str:
    """取身份文本；白名单外/读取失败/空文件回退默认 kp_general.txt 本体（永不抛出）。
    回退不再静默——print 留痕（部署黑窗口可查），
    端点层经 read_pool_text 同步返回 fallback:true。"""
    text = read_pool_text(name)
    if text is not None:
        return text
    print(f"[kp_pool] 留痕(S-02)：KP 身份 '{name}' 读取失败/空/白名单外，回退默认 kp_general.txt")
    with open(os.path.join(PROMPTS_DIR, _DEFAULT_PROMPT), "r", encoding="utf-8") as f:
        return f.read()
