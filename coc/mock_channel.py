# -*- coding: utf-8 -*-
"""COC 测试者命令通道（//mock: 测试专用后门）。

//mock: skill=<名> diff=<难度> roll=<点数> —— 强制下一次 coc__check 骰值
（测试专用后门）。TEST_MOCK_CHECK 开关门控：定义留 config.py 全局配置表，
读取点在本通道的装配处 default_services.build_test_channel()（构造期一次）——
关 → channel=None → 核心两薄挂点天然跳过，//mock: 走普通 OOC。

四不边界（程序级成立）：暂存进程内存、不进 history、不进存档、
不暴露 AI；短路轮无 AI 调用 / 模块钩子 / 时间推进 / 行为印记。

duck-type 协议（与 character_setup 四方法同构风格，全 sync）：
  · intercept(session_id, ooc_input, cur_round, state, rules, state_summary)
      —— 轮始拦截：非 //mock: 前缀 / 解析失败 /
         skill 双查不命中 → None（核心走主流程）；命中 → 暂存 + 返回事件序列
         [status, 轻量 round_end, done]（文案与事件形状按此返回）。
  · cares(tool_name) —— 工具名判定（仅 coc__check → True）。
  · pre_execute(session_id, tc, rules) —— coc__check 执行前：pop 暂存 +
         skill 双向包含匹配 → set_forced_roll；不匹配 → 正常随机；一清。
  · post_execute(session_id, tc, rules) —— coc__check 执行后：
         clear_forced_roll 兜底（参数校验失败等异常路径槽位不跨检定残留）。

私有：_parse（纯解析）/ _skill_channel（state/rules 形参化）/ _safe_json
（与 Engine._safe_json 同逻辑，本地实现——duck-type 不回引核心）。

归属：COC 实例层（运行时组件随 coc/ 进 COC ZIP）。
"""
from __future__ import annotations

import json


class MockChannel:
    """//mock: 测试者命令通道（拦截/判定/消费/兜底的聚合落点）。"""

    def __init__(self) -> None:
        # session_id → {skill, skill_type, diff, roll}（进程内存：
        # 不进 history/不进存档/不暴露 AI，进程重启即失——测试后门可接受）。
        self._pending: dict = {}

    # ------------------------------------------------------
    # 入口拦截
    # ------------------------------------------------------
    def intercept(self, session_id, ooc_input, cur_round, state, rules,
                  state_summary):
        """轮始拦截：命中 → 暂存 + 返回事件序列；未命中 / 解析失败 / 双查不命中
        → None（核心落回普通 OOC 主流程，走正常掷骰）。"""
        if not str(ooc_input or "").startswith("//mock:"):
            return None
        _cmd = self._parse(str(ooc_input))
        _channel = self._skill_channel(state, rules, _cmd["skill"]) if _cmd else None
        if _cmd is None or _channel is None:
            # 解析失败 / skill 双查不命中 → 忽略命令：返回 None 落回普通 OOC
            return None
        _cmd["skill_type"] = _channel
        self._pending[session_id] = _cmd
        print(f"[mock_check] session={session_id} 暂存 {_cmd}", flush=True)
        return [
            {"type": "status",
             "text": f"Mock 已暂存：{_cmd['skill']}（{_channel}） "
                     f"diff={_cmd['diff']} roll={_cmd['roll']}，下一次检定生效"},
            # 轻量 round_end + done：前端恢复输入所需事件形状固定，
            # 但不写 history/display、不存档（短路 return 由核心挂点实现）。
            {"type": "round_end", "state": state_summary(cur_round),
             "trace": [], "layers": {}},
            {"type": "done", "round": cur_round},
        ]

    # ------------------------------------------------------
    # 工具名判定
    # ------------------------------------------------------
    def cares(self, tool_name) -> bool:
        """仅 coc__check 参与暂存结算；coc__san_check 不进本分支 = 不消费不清空。"""
        return tool_name == "coc__check"

    # ------------------------------------------------------
    # 消费点
    # ------------------------------------------------------
    def pre_execute(self, session_id, tc, rules):
        """coc__check 执行前：pop 暂存 → skill 匹配（双向包含）→ 强制骰；
        不匹配 → 正常随机；无论匹配与否 → 一清。"""
        _pm = self._pending.pop(session_id, None)
        if not _pm:
            return
        _a_skill = str((self._safe_json(tc["arguments"]) or {}).get("skill", "") or "")
        if _a_skill and (_pm["skill"] in _a_skill or _a_skill in _pm["skill"]):
            rules.set_forced_roll(_pm["roll"])
            print(f"[mock_check] session={session_id} 强制生效 skill={_a_skill!r} "
                  f"roll={_pm['roll']}", flush=True)
        else:
            print(f"[mock_check] session={session_id} skill 不匹配"
                  f"（暂存 {_pm['skill']!r} / 实际 {_a_skill!r}）正常随机", flush=True)

    def post_execute(self, session_id, tc, rules):
        """coc__check 执行后：兜底清槽（参数校验失败等异常路径槽位不跨检定残留）。"""
        rules.clear_forced_roll()

    # ------------------------------------------------------
    # 私有：解析 / 双查 / args 安全解析
    # ------------------------------------------------------
    @staticmethod
    def _parse(text: str):
        """解析 //mock: 命令。任一失败返回 None → 调用方落回普通 OOC。
        语法：//mock: skill=<名字> diff=<难度> roll=<点数>；diff 可选默认常规、
        值域 常规/困难/极难；roll 必填 1-100；未知/重复/空值字段=解析失败。"""
        body = text[len("//mock:"):].strip()
        if not body:
            return None
        fields: dict = {}
        for tok in body.split():
            if "=" not in tok:
                return None
            k, _, v = tok.partition("=")
            k, v = k.strip(), v.strip()
            if not k or not v or k in fields:
                return None
            fields[k] = v
        if "skill" not in fields or "roll" not in fields:
            return None
        if not set(fields) <= {"skill", "diff", "roll"}:   # 未知字段=解析失败（拼写错误不留隐患）
            return None
        diff = fields.get("diff", "常规")
        if diff not in ("常规", "困难", "极难"):
            return None
        try:
            roll = int(fields["roll"])
        except ValueError:
            return None
        if not (1 <= roll <= 100):
            return None
        return {"skill": fields["skill"], "diff": diff, "roll": roll}

    @staticmethod
    def _skill_channel(state, rules, skill: str):
        """技能/属性校验：rule.skills 命中→'技能'；否则 rule.attributes 命中→
        '属性'；都不命中→None（忽略命令）。严格口径：只查角色卡两张表，不走 defaults/兜底
        （与检定取值链不同：那链是消费侧，本函数是命令校验侧）；命中口径=精确优先、双向包含
        次之（与消费侧匹配同源）。"""
        pc = next((e for e in state.list_entities() if e["type"] == "pc"), None)
        if pc is None:
            return None
        rule = pc["data"].get("rule", {}) or {}
        skills = rule.get("skills", {}) or {}
        if skill in skills or any((skill in name) or (name in skill) for name in skills):
            return "技能"
        if rules.resolve_attribute(pc, skill) is not None:
            return "属性"
        return None

    @staticmethod
    def _safe_json(raw) -> dict:
        """与 Engine._safe_json 同逻辑（args 安全解析）；本地实现保持 duck-type 零回引核心。"""
        try:
            return json.loads(raw) if isinstance(raw, str) else dict(raw or {})
        except (json.JSONDecodeError, TypeError):
            return {"raw": str(raw)[:100]}
