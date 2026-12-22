# -*- coding: utf-8 -*-
"""场景路由 · 契约层
=====================================

设计约束：
  · 「AI-程序通信墙」——场景信号与模块声明（modules/*.scenes）
    之间只经本 helper 的固定字段通信，不互相 import 业务实现；
  · 「分工原则」——程序只做"场景 → 模块"的确定性匹配，不读 state、不调 LLM、
    不猜剧情；模糊判断留给 AI（场景由 judge_scene 给出）；
  · 「AI 判断权保留」——无场景 / 低置信时调用方拿到 None 或空列表，引擎不兜底。

依赖方向：本文件**不引入 coc**（保持 engine 对 coc 的零依赖，避免循环）。
scene 取值不在本层枚举；进来的 scene 若没有任何模块声明它，
`modules_for_scene` 自然返回 []。

只定义契约，不接主循环、不消费 tools。
"""
from __future__ import annotations

# on_scene 返回值允许的键（三者都可选，缺省即"本轮不做事"）。
SCENE_RESULT_KEYS = ("inject", "state", "tools")

# 传给模块 on_scene 的 ctx 键（只有这四项；不含引擎 / 总线 / 状态存储 / llm）。
SCENE_CTX_KEYS = ("scene", "confidence", "evidence", "state_slice")

# inject 是"叙事内口吻"：出现系统层词即视为契约违规（宪法·保密纪律：
# 零件泄露可接受、操控泄露零容忍；这里取更严的可判定代理）。
INJECT_FORBIDDEN_WORDS = ("系统", "模块", "隐藏指令", "引擎", "总线", "后台", "提示词")


def modules_for_scene(modules, scene: str) -> list:
    """只返回声明了 `scenes` 且包含 scene 的模块（保持传入顺序）。

    - 不读 state / 不调 LLM / 不改模块；
    - 没有 `scenes` 或 `scenes` 为空的模块一律跳过（空集 = 不参与场景路由）；
    - scene 为 None / 空串 → []（无场景不路由）。
    """
    if not modules or not scene:
        return []
    matched = []
    for m in modules:
        declared = getattr(m, "scenes", None)
        if not declared:
            continue
        try:
            if scene in declared:
                matched.append(m)
        except TypeError:
            # scenes 声明成不可迭代类型 = 模块自身契约错误：跳过，不拖垮整轮路由。
            continue
    return matched


def build_scene_ctx(judged: dict | None, state_slice: dict | None = None) -> dict | None:
    """构造交给 `on_scene(ctx, scene, evidence)` 的 ctx；无场景 → None。

    ctx 只有 SCENE_CTX_KEYS 四项：
      scene / confidence / evidence 来自 judge_scene 结果；
      state_slice 是本轮状态切片（**不是**全量 ctx，更不是 StateStore）。
    状态切片做浅拷贝：调用方后续改原 dict 不影响本轮已发出的 ctx。
    """
    if not isinstance(judged, dict):
        return None
    scene = judged.get("scene")
    if not scene:
        return None
    return {
        "scene": scene,
        "confidence": judged.get("confidence"),
        "evidence": judged.get("evidence", ""),
        "state_slice": dict(state_slice or {}),
    }


def validate_scene_result(result) -> list[str]:
    """校验模块 `on_scene` 返回值是否符合契约；返回问题列表（空 = 通过）。

    契约：
      · 返回值必须是 dict，键只能是 {inject, state, tools}，三者都可选；
      · inject: str，叙事内口吻，不得含系统词；
      · state: dict（本轮状态切片，不是全量 ctx）；
      · tools: list（只定义字段，消费不在本层）。
    """
    if not isinstance(result, dict):
        return [f"result:not_dict:{type(result).__name__}"]
    problems: list[str] = []
    for key in result:
        if key not in SCENE_RESULT_KEYS:
            problems.append(f"unknown_key:{key}")
    if "inject" in result:
        inject = result["inject"]
        if not isinstance(inject, str):
            problems.append("inject:not_str")
        else:
            for word in INJECT_FORBIDDEN_WORDS:
                if word in inject:
                    problems.append(f"inject:forbidden_word:{word}")
    if "state" in result and not isinstance(result["state"], dict):
        problems.append("state:not_dict")
    if "tools" in result and not isinstance(result["tools"], list):
        problems.append("tools:not_list")
    return problems
