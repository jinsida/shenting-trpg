"""
COC 侧 Mock 剧本
==============================================
- 剧本协议：async def script(client, messages) -> 事件流
- 状态回写：client.collected_tool_calls 赋值；文本经 client.emit(text) 产出
  （通用 emitter 留核心 llm_client）
- 多阶段：首跳决定动作（检定/推进时间/纯叙事）→ 工具执行后回填叙事
          → 二跳可能追加 register_entity / advance_time → 终跳收尾
归属：COC 侧（随 coc/ 文件群一起发布）
"""
from __future__ import annotations

import json
import random
import re
from typing import AsyncGenerator

import config  # noqa: E402  # CONTRACT_TRIGGER 过滤（认知契约）


async def mock_stream(client, messages) -> AsyncGenerator[dict, None]:
    # 认知契约：契约触发语不参与罐头判型——messages 末尾带契约交换，
    # 若不过滤，开局轮 user_texts 非空会偏离「开场」罐头分支，Mock 回归语义
    # 随之漂移。过滤后 Mock 对契约无感知（宣告在 Mock 下恒不成立 → 重试 →
    # 程序注入，走兜底路径——确定性，契约组专门验证）。
    user_texts = [m["content"] for m in messages
                  if m["role"] == "user" and m["content"] != config.CONTRACT_TRIGGER]
    last = user_texts[-1] if user_texts else ""
    n_tool_rounds = sum(1 for m in messages if m.get("tool_calls"))

    def has(pat: str) -> bool:
        return re.search(pat, last) is not None

    # ---------- 阶段A：首轮决策 ----------
    if n_tool_rounds == 0:
        if not user_texts:  # 开场（__START__ 不会作为 user 消息进入上下文）
            text = ("雨从清晨起就没有停过。你把行李箱拖进房间时，房东太太在楼下喊了一声："
                    "「二楼的灯泡又坏了，修理工下午才来。」\n\n"
                    "这是你搬到这座小城的第三天。桌上放着昨天没拆完的信件，"
                    "窗外偶尔有汽车碾过积水的声音。你打算今天做点什么？")
            async for ev in client.emit(text):
                yield ev
            return
        # OOC 分支：// 开头的场外发言 → KP 身份场外回应
        #（回应以 // 开头，与守则回应形态一致；不走关键词词表与三句兜底模板）
        _ooc_in = last.strip()
        if _ooc_in.startswith("//") and _ooc_in != "//":
            text = random.choice([
                "// KP：规则上 d100 低于技能值就算成功，具体怎么算，场内遇到我再细说。",
                "// KP：收到，节奏我会看着调。你继续。",
                "// KP：这个问题的答案在场内，剧透就没意思了——你自己去挖。",
            ])
            async for ev in client.emit(text):
                yield ev
            return
        if has(r"调查|搜索|翻找|检查|侦查|看看|寻找"):
            client.collected_tool_calls = [
                {"id": "m1", "name": "coc__check",
                 "arguments": json.dumps({"skill": "侦查", "reason": "玩家仔细调查房间"}, ensure_ascii=False)},
            ]
            yield {"type": "finish_tool_calls"}
            return
        # 属性检定分支：skill 字段技能+属性双查的 Mock 演示入口
        #（幸运/力量两例，覆盖双查两通道；词面窄化防套件输入碰撞）
        if has(r"幸运|运气"):
            client.collected_tool_calls = [
                {"id": "m1", "name": "coc__check",
                 "arguments": json.dumps({"skill": "幸运", "reason": "玩家尝试运气"}, ensure_ascii=False)},
            ]
            yield {"type": "finish_tool_calls"}
            return
        if has(r"力量|掰|撬"):
            client.collected_tool_calls = [
                {"id": "m1", "name": "coc__check",
                 "arguments": json.dumps({"skill": "力量", "reason": "玩家进行力量对抗"}, ensure_ascii=False)},
            ]
            yield {"type": "finish_tool_calls"}
            return
        if has(r"开门|进入|去|前往|上楼|下楼|走进"):
            client.collected_tool_calls = [
                {"id": "m1", "name": "gen__advance_time",
                 "arguments": json.dumps({"action_type": "substantial", "reason": "玩家移动到新地点"}, ensure_ascii=False)},
            ]
            yield {"type": "finish_tool_calls"}
            return
        text = random.choice([
            "你环顾四周，房间里的尘埃在灰蒙蒙的光线里缓缓浮动。没有新的动静，但你觉得有什么东西正等着被注意。",
            "楼下传来模糊的脚步声，随后又归于沉寂。雨还在下。",
            "你把手边的物件归置了一下。时间还早，也许该去看看那个信封里到底写了什么。",
        ])
        async for ev in client.emit(text):
            yield ev
        return

    # ---------- 阶段B：工具执行后的续写 ----------
    called: list[str] = []
    results: list[tuple[str, dict]] = []
    for m in messages:
        if m.get("tool_calls"):
            for tc in m["tool_calls"]:
                called.append(tc["function"]["name"])
        elif m.get("role") == "tool":
            try:
                results.append((called[-1] if called else "?", json.loads(m["content"])))
            except json.JSONDecodeError:
                pass

    if n_tool_rounds == 1 and any(n == "coc__check" for n in called):
        # 检定后叙事，并可能追加实体登记 + 时间推进
        text, extra_calls = _check_narration(results)
        if extra_calls:
            client.collected_tool_calls = extra_calls
            yield {"type": "finish_tool_calls"}
            return
        async for ev in client.emit(text):
            yield ev
        return
    # 终跳收尾
    async for ev in client.emit("你把注意到的东西记在本子上。雨声渐小，这一段时间就这样过去了——接下来去哪里，由你决定。"):
        yield ev


def _check_narration(results: list[tuple[str, dict]]):
    """根据检定结果生成叙事；遵守提取 v2 协议：检定失败=无发现，不登记实体（第三级不提取）。"""
    parts = []
    extra_calls = []
    level = None
    for name, res in results:
        if name == "coc__check":
            level = res.get("success_level", "失败")
            if level.startswith("失败"):
                parts.append("你翻检了半天，指缝里只有陈年的灰。除非漏看了什么，这里能给你的答案有限——也许是方法不对，也许是光线太差。")
            elif level == "大成功":
                parts.append("你几乎立刻注意到不对劲：书架第三层的灰尘有一道新鲜的擦痕，像是最近有人频繁抽动过某个物件，边缘还卡着一小片薄纸。")
            else:
                parts.append("你在抽屉的夹层里摸到一本薄册，封皮已经潮了。字迹尚可辨认——像是某种记账，末尾一栏反复出现同一个缩写。")
    text = "\n\n".join(parts) or "（KP 正在整理思绪……）"
    # v2 提取协议：检定成功才产生"发现"→ 登记实体；失败只消耗时间
    # Mock 态恒登记：不用 random.random()<0.9 —— 测试红必须=真坏，10% 假失败不可接受
    if level and not level.startswith("失败"):
        extra_calls.append({
            "id": "m2", "name": "gen__register_entity",
            "arguments": json.dumps({
                "etype": "item", "name": "潮湿的薄册",
                "brief": "从抽屉夹层找到的记账簿，末尾反复出现同一缩写",
                "importance": "线索", "scope": "world"}, ensure_ascii=False)})
    extra_calls.append({
        "id": "m3", "name": "gen__advance_time",
        "arguments": json.dumps({"action_type": "substantial", "reason": "完成一次调查"}, ensure_ascii=False)})
    return text, extra_calls
